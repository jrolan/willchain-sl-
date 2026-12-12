import json
import logging
import re
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from eth_account import Account
from eth_account.messages import encode_typed_data
from requests.exceptions import RequestException
from web3 import HTTPProvider, Web3
from web3.exceptions import TransactionNotFound, Web3Exception

from apps.accounts.models import WalletIdentity
from .crypto import WorkflowCryptoError, decrypt_transaction, encrypt_transaction
from .models import WorkflowStatus

logger = logging.getLogger(__name__)

ABI_PATH = Path(__file__).with_name('contract_abi.json')
ERC1271_ABI = [{
    'inputs': [
        {'name': 'hash', 'type': 'bytes32'},
        {'name': 'signature', 'type': 'bytes'},
    ],
    'name': 'isValidSignature',
    'outputs': [{'name': 'magicValue', 'type': 'bytes4'}],
    'stateMutability': 'view',
    'type': 'function',
}]
ERC1271_MAGIC_VALUE = bytes.fromhex('1626ba7e')
ACTION_NONCE_LABELS = {
    'WillFinalization': 'WillFinalization',
    'CaseApproval': 'CaseApproval',
    'WitnessConfirmation': 'WitnessConfirmation',
    'BeneficiaryRelease': 'BeneficiaryRelease',
    'ReleaseRevocation': 'ReleaseRevocation',
}


class WorkflowConfigurationError(Exception):
    pass


class WorkflowUnavailable(Exception):
    pass


def _client(*, signing_key=None, administrator=False):
    rpc_url = getattr(settings, 'WORKFLOW_RPC_URL', '')
    contract_address = getattr(settings, 'WORKFLOW_CONTRACT_ADDRESS', '')
    if not rpc_url or not contract_address:
        raise WorkflowConfigurationError('Workflow provider or contract is not configured.')
    if not Web3.is_address(contract_address):
        raise WorkflowConfigurationError('Workflow contract address is invalid.')

    web3 = Web3(HTTPProvider(
        rpc_url,
        request_kwargs={'timeout': settings.WORKFLOW_RPC_TIMEOUT},
    ))
    try:
        if not web3.is_connected():
            raise WorkflowUnavailable('Workflow provider is unavailable.')
        if web3.eth.chain_id != settings.WORKFLOW_CHAIN_ID:
            raise WorkflowConfigurationError('Workflow provider chain ID does not match configuration.')
        abi = json.loads(ABI_PATH.read_text(encoding='utf-8'))
        contract = web3.eth.contract(
            address=Web3.to_checksum_address(contract_address),
            abi=abi,
        )
        account = None
        if signing_key:
            try:
                account = Account.from_key(signing_key)
            except ValueError as error:
                raise WorkflowConfigurationError('Workflow signing key is invalid.') from error
        if administrator and account:
            contract_administrator = contract.functions.administrator().call()
            if contract_administrator.lower() != account.address.lower():
                raise WorkflowConfigurationError('Workflow administrator key does not match contract authority.')
        return web3, contract, account
    except (RequestException, OSError, Web3Exception) as error:
        raise WorkflowUnavailable('Workflow provider is unavailable.') from error


def workflow_client():
    return _client()


def active_wallet_for(user):
    wallet = WalletIdentity.objects.filter(
        user=user,
        is_active=True,
        chain_id=settings.WORKFLOW_CHAIN_ID,
    ).first()
    if not wallet:
        raise WorkflowConfigurationError('A verified wallet on the configured workflow chain is required.')
    return wallet


def revoke_signer(address):
    admin_key = getattr(settings, 'WORKFLOW_ADMIN_PRIVATE_KEY', '')
    if not admin_key:
        raise WorkflowConfigurationError('Workflow administrator signing is not configured.')
    web3, contract, administrator = _client(signing_key=admin_key, administrator=True)
    signer = Web3.to_checksum_address(address)
    try:
        nonce = web3.eth.get_transaction_count(administrator.address, 'pending')
        method = contract.functions.setSignerRevoked(signer, True)
        transaction = method.build_transaction({
            'from': administrator.address,
            'nonce': nonce,
            'chainId': settings.WORKFLOW_CHAIN_ID,
            'gasPrice': web3.eth.gas_price,
        })
        transaction['gas'] = int(web3.eth.estimate_gas(transaction) * 1.2)
        signed = administrator.sign_transaction(transaction)
        tx_hash = web3.eth.send_raw_transaction(bytes(signed.raw_transaction))
        receipt = web3.eth.wait_for_transaction_receipt(
            tx_hash,
            timeout=settings.WORKFLOW_RPC_TIMEOUT,
        )
    except (RequestException, OSError, Web3Exception, ValueError) as error:
        raise WorkflowUnavailable('The previous wallet signer could not be revoked on chain.') from error
    if receipt['status'] != 1:
        raise WorkflowUnavailable('The previous wallet signer revocation failed on chain.')
    try:
        events = contract.events.SignerRevocationUpdated().process_receipt(receipt)
    except (ValueError, Web3Exception) as error:
        raise WorkflowUnavailable('The previous wallet signer revocation event could not be verified.') from error
    if not any(
        item['args']['signer'].lower() == signer.lower()
        and item['args']['revoked']
        for item in events
    ):
        raise WorkflowUnavailable('The previous wallet signer revocation could not be verified.')
    confirmations = max(0, web3.eth.block_number - receipt['blockNumber'] + 1)
    if confirmations < settings.WORKFLOW_CONFIRMATIONS:
        raise WorkflowUnavailable('The previous wallet signer revocation is awaiting confirmations.')


def typed_data(primary_type, fields, message):
    web3, contract, _ = _client()
    return {
        'types': {
            'EIP712Domain': [
                {'name': 'name', 'type': 'string'},
                {'name': 'version', 'type': 'string'},
                {'name': 'chainId', 'type': 'uint256'},
                {'name': 'verifyingContract', 'type': 'address'},
            ],
            primary_type: fields,
        },
        'primaryType': primary_type,
        'domain': {
            'name': 'WillWorkflowRegistry',
            'version': '1',
            'chainId': web3.eth.chain_id,
            'verifyingContract': contract.address,
        },
        'message': message,
    }


def action_nonce(wallet_address, action):
    if action not in ACTION_NONCE_LABELS:
        raise ValueError('Unknown workflow signature action.')
    _, contract, _ = _client()
    action_hash = Web3.keccak(text=ACTION_NONCE_LABELS[action])
    return contract.functions.nonces(
        Web3.to_checksum_address(wallet_address),
        action_hash,
    ).call()


def verify_typed_signature(wallet, data, signature):
    if not isinstance(signature, str) or not re.fullmatch(r'0x[0-9a-fA-F]+', signature):
        raise ValueError('A hexadecimal wallet signature is required.')
    try:
        signature_bytes = Web3.to_bytes(hexstr=signature)
        signable = encode_typed_data(full_message=data)
    except (TypeError, ValueError) as error:
        raise ValueError('The workflow signature or typed approval is invalid.') from error

    web3, _, _ = _client()
    address = Web3.to_checksum_address(wallet.address)
    try:
        code = web3.eth.get_code(address)
        if wallet.wallet_type == WalletIdentity.WalletType.EOA:
            if code:
                raise ValueError('The registered EOA no longer matches the configured wallet type.')
            try:
                recovered = Account.recover_message(signable, signature=signature)
            except Exception as error:
                raise ValueError('The typed approval signature is invalid.') from error
            if recovered.lower() != wallet.address.lower():
                raise ValueError('The typed approval was not signed by the registered wallet.')
            return
        if wallet.wallet_type != WalletIdentity.WalletType.ERC1271 or not code:
            raise ValueError('The registered contract wallet is unavailable on the configured chain.')
        contract = web3.eth.contract(address=address, abi=ERC1271_ABI)
        digest = Web3.keccak(b'\x19' + signable.version + signable.header + signable.body)
        result = contract.functions.isValidSignature(digest, signature_bytes).call()
        if bytes(result)[:4] != ERC1271_MAGIC_VALUE:
            raise ValueError('The contract wallet rejected the typed approval.')
    except ValueError:
        raise
    except (RequestException, OSError, Web3Exception) as error:
        logger.warning('Workflow wallet signature check failed (%s).', type(error).__name__)
        raise WorkflowUnavailable('Workflow wallet verification is unavailable.') from error
    except Exception as error:
        raise ValueError('The contract wallet rejected the typed approval.') from error


def submit_transaction(model, contract_method, event_name, expected_event):
    relayer_key = getattr(settings, 'WORKFLOW_RELAYER_PRIVATE_KEY', '')
    if not relayer_key:
        raise WorkflowConfigurationError('Workflow relayer signing is not configured.')
    web3, contract, relayer = _client(signing_key=relayer_key)

    try:
        nonce = web3.eth.get_transaction_count(relayer.address, 'pending')
        transaction = contract_method.build_transaction({
            'from': relayer.address,
            'nonce': nonce,
            'chainId': settings.WORKFLOW_CHAIN_ID,
            'gasPrice': web3.eth.gas_price,
        })
        transaction['gas'] = int(web3.eth.estimate_gas(transaction) * 1.2)
        signed = relayer.sign_transaction(transaction)
        raw_transaction = bytes(signed.raw_transaction)
        transaction_hash = Web3.to_hex(signed.hash)
        model.status = WorkflowStatus.PENDING
        model.transaction_hash = transaction_hash
        model.block_number = None
        model.confirmations = 0
        model.encrypted_raw_transaction = encrypt_transaction(raw_transaction)
        model.last_error_code = ''
        model.submitted_at = timezone.now()
        model.save(update_fields=[
            'status',
            'transaction_hash',
            'block_number',
            'confirmations',
            'encrypted_raw_transaction',
            'last_error_code',
            'submitted_at',
            'updated_at',
        ])
        try:
            web3.eth.send_raw_transaction(raw_transaction)
        except (RequestException, OSError, Web3Exception, ValueError):
            model.last_error_code = 'RPC_SUBMISSION_UNCONFIRMED'
            model.save(update_fields=['last_error_code', 'updated_at'])
        return refresh_transaction(model, event_name, expected_event)
    except (RequestException, OSError, Web3Exception) as error:
        raise WorkflowUnavailable('Workflow transaction could not be submitted.') from error


def refresh_transaction(model, event_name, expected_event):
    if not model.transaction_hash:
        return model
    web3, contract, _ = _client()
    try:
        receipt = web3.eth.get_transaction_receipt(model.transaction_hash)
    except TransactionNotFound:
        if model.encrypted_raw_transaction:
            try:
                web3.eth.send_raw_transaction(decrypt_transaction(model.encrypted_raw_transaction))
            except WorkflowCryptoError:
                _set_transaction_status(model, WorkflowStatus.FAILED, 'RAW_TRANSACTION_DECRYPTION_FAILED')
            except (RequestException, OSError, Web3Exception, ValueError):
                model.last_error_code = 'RPC_SUBMISSION_UNCONFIRMED'
                model.save(update_fields=['last_error_code', 'updated_at'])
        return model
    except (RequestException, OSError, Web3Exception) as error:
        raise WorkflowUnavailable('Workflow transaction status is unavailable.') from error

    model.block_number = receipt['blockNumber']
    if receipt['status'] != 1 or not receipt.get('to') or Web3.to_checksum_address(receipt['to']) != contract.address:
        _set_transaction_status(model, WorkflowStatus.FAILED, 'TRANSACTION_REVERTED')
        return model

    try:
        events = getattr(contract.events, event_name)().process_receipt(receipt)
    except (ValueError, Web3Exception) as error:
        logger.warning('Workflow transaction event decode failed (%s).', type(error).__name__)
        _set_transaction_status(model, WorkflowStatus.FAILED, 'EVENT_DECODE_FAILED')
        return model
    matching_event = any(
        all(_event_value_matches(event['args'].get(key), value) for key, value in expected_event.items())
        for event in events
    )
    if not matching_event:
        _set_transaction_status(model, WorkflowStatus.FAILED, 'EXPECTED_EVENT_MISSING')
        return model

    confirmations = max(0, web3.eth.block_number - receipt['blockNumber'] + 1)
    model.confirmations = confirmations
    if confirmations < settings.WORKFLOW_CONFIRMATIONS:
        model.status = WorkflowStatus.PENDING
        model.last_error_code = 'CONFIRMATIONS_PENDING'
    else:
        model.status = WorkflowStatus.CONFIRMED
        model.last_error_code = ''
        model.confirmed_at = timezone.now()
    model.encrypted_raw_transaction = ''
    model.save(update_fields=[
        'status',
        'block_number',
        'confirmations',
        'encrypted_raw_transaction',
        'last_error_code',
        'confirmed_at',
        'updated_at',
    ])
    return model


def _set_transaction_status(model, status, error_code):
    model.status = status
    model.last_error_code = error_code
    model.encrypted_raw_transaction = ''
    model.confirmed_at = None
    model.save(update_fields=[
        'status',
        'last_error_code',
        'encrypted_raw_transaction',
        'confirmed_at',
        'updated_at',
    ])


def _event_value_matches(actual, expected):
    if isinstance(actual, (bytes, bytearray)):
        if isinstance(expected, str) and expected.startswith('0x'):
            return bytes(actual).hex() == expected[2:].lower()
        return bytes(actual) == expected
    if isinstance(actual, str) and isinstance(expected, str):
        return actual.lower() == expected.lower()
    return actual == expected


def event_value(value):
    if isinstance(value, str) and re.fullmatch(r'0x[0-9a-fA-F]{64}', value):
        return bytes.fromhex(value[2:])
    return value


def verify_release_on_chain(release_workflow):
    web3, contract, _ = _client()
    if web3.eth.chain_id != settings.WORKFLOW_CHAIN_ID:
        raise WorkflowConfigurationError('Workflow chain ID does not match configuration.')
    case_ref = bytes.fromhex(release_workflow.case.blockchain_workflow.case_ref)
    beneficiary_ref = bytes.fromhex(release_workflow.beneficiary_ref)
    entry_scope_hash = bytes.fromhex(release_workflow.entry_scope_hash)
    try:
        stored_scope, authorized, revoked = contract.functions.getRelease(
            case_ref,
            beneficiary_ref,
        ).call()
        exact_authorization = contract.functions.isReleaseAuthorized(
            case_ref,
            beneficiary_ref,
            entry_scope_hash,
        ).call()
    except (RequestException, OSError, Web3Exception) as error:
        raise WorkflowUnavailable('Workflow release verification is unavailable.') from error
    if revoked:
        release_workflow.status = WorkflowStatus.REVOKED
        release_workflow.save(update_fields=['status', 'updated_at'])
        if release_workflow.release_id and release_workflow.release.status != 'REVOKED':
            release_workflow.release.status = 'REVOKED'
            release_workflow.release.save(update_fields=['status', 'updated_at'])
        return False
    if (
        not authorized
        or bytes(stored_scope) != entry_scope_hash
        or not exact_authorization
    ):
        if release_workflow.status == WorkflowStatus.CONFIRMED:
            _set_transaction_status(release_workflow, WorkflowStatus.FAILED, 'ONCHAIN_RELEASE_MISMATCH')
        return False
    return refresh_transaction(
        release_workflow,
        'BeneficiaryReleaseAuthorized',
        {
            'willRef': event_value(release_workflow.case.blockchain_workflow.case.will.integrity_record.record_reference),
            'caseRef': event_value(release_workflow.case.blockchain_workflow.case_ref),
            'beneficiaryRef': event_value(release_workflow.beneficiary_ref),
            'entryScopeHash': event_value(release_workflow.entry_scope_hash),
        },
    ).status == WorkflowStatus.CONFIRMED


def refresh_release_workflow(release_workflow):
    return verify_release_on_chain(release_workflow)


def refresh_will_registration(registration):
    status = refresh_transaction(
        registration,
        'WillRegistered',
        {
            'willRef': event_value(registration.will_ref),
            'integrityCommitment': event_value(registration.integrity_commitment),
            'finalizedVersion': registration.finalized_version,
            'owner': Web3.to_checksum_address(registration.owner_address) if registration.owner_address else '',
        },
    )
    web3, contract, _ = _client()
    try:
        commitment, version, owner, registered = contract.functions.getWill(
            bytes.fromhex(registration.will_ref),
        ).call()
    except (RequestException, OSError, Web3Exception) as error:
        raise WorkflowUnavailable('Workflow will registration status is unavailable.') from error
    if registered and (
        bytes(commitment) != bytes.fromhex(registration.integrity_commitment)
        or version != registration.finalized_version
        or (registration.owner_address and owner.lower() != registration.owner_address.lower())
    ):
        _set_transaction_status(status, WorkflowStatus.FAILED, 'ONCHAIN_WILL_MISMATCH')
    elif status.status == WorkflowStatus.CONFIRMED and not registered:
        _set_transaction_status(status, WorkflowStatus.FAILED, 'ONCHAIN_WILL_MISSING')
    return status


def refresh_case_workflow(workflow_case):
    will_ref = workflow_case.case.will.workflow_registration.will_ref
    status = refresh_transaction(
        workflow_case,
        'CaseApproved',
        {
            'willRef': event_value(will_ref),
            'caseRef': event_value(workflow_case.case_ref),
            'lawyer': Web3.to_checksum_address(workflow_case.lawyer_address) if workflow_case.lawyer_address else '',
            'witnessSetHash': event_value(workflow_case.witness_set_hash),
            'witnessCount': workflow_case.witness_count,
        },
    )
    _, contract, _ = _client()
    try:
        onchain = contract.functions.getCase(bytes.fromhex(workflow_case.case_ref)).call()
    except (RequestException, OSError, Web3Exception) as error:
        raise WorkflowUnavailable('Workflow case status is unavailable.') from error
    expected_witnesses = sorted(
        confirmation.blockchain_workflow.witness_address.lower()
        for confirmation in workflow_case.case.witness_confirmations.select_related(
            'blockchain_workflow',
        ).all()
        if hasattr(confirmation, 'blockchain_workflow')
        and confirmation.blockchain_workflow.witness_address
    )
    actual_witnesses = sorted(address.lower() for address in onchain[5])
    if onchain[4] and (
        bytes(onchain[0]) != bytes.fromhex(will_ref)
        or onchain[1].lower() != workflow_case.lawyer_address.lower()
        or onchain[2] != workflow_case.witness_count
        or actual_witnesses != expected_witnesses
    ):
        _set_transaction_status(status, WorkflowStatus.FAILED, 'ONCHAIN_CASE_MISMATCH')
    elif status.status == WorkflowStatus.CONFIRMED and not onchain[4]:
        _set_transaction_status(status, WorkflowStatus.FAILED, 'ONCHAIN_CASE_MISSING')
    return status


def refresh_witness_workflow(workflow_confirmation):
    confirmation = workflow_confirmation.confirmation
    workflow_case = confirmation.case.blockchain_workflow
    will_ref = confirmation.case.will.workflow_registration.will_ref
    status = refresh_transaction(
        workflow_confirmation,
        'WitnessConfirmed',
        {
            'willRef': event_value(will_ref),
            'caseRef': event_value(workflow_case.case_ref),
            'witness': Web3.to_checksum_address(workflow_confirmation.witness_address)
            if workflow_confirmation.witness_address else '',
        },
    )
    if not workflow_confirmation.witness_address:
        return status
    _, contract, _ = _client()
    try:
        confirmed = contract.functions.isWitnessConfirmed(
            bytes.fromhex(workflow_case.case_ref),
            Web3.to_checksum_address(workflow_confirmation.witness_address),
        ).call()
    except (RequestException, OSError, Web3Exception) as error:
        raise WorkflowUnavailable('Workflow witness confirmation status is unavailable.') from error
    if status.status == WorkflowStatus.CONFIRMED and not confirmed:
        _set_transaction_status(status, WorkflowStatus.FAILED, 'ONCHAIN_WITNESS_MISMATCH')
    return status
