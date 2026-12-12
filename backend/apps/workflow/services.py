import json
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from eth_account import Account
from rest_framework.exceptions import PermissionDenied, ValidationError
from web3 import Web3

from apps.integrity.blockchain import (
    BlockchainConfigurationError as IntegrityBlockchainConfigurationError,
    BlockchainUnavailable as IntegrityBlockchainUnavailable,
    verify_anchor,
)
from apps.integrity.models import AnchorStatus, WillIntegrityRecord
from apps.accounts.models import User, WalletIdentity
from apps.accounts.services import log_audit_event
from apps.audit.models import AuditEvent
from apps.beneficiaries.models import WillBeneficiary
from apps.verification.models import (
    BeneficiaryNotificationOutbox,
    BeneficiaryRelease,
    CaseWitnessConfirmation,
    VerificationCase,
)
from apps.verification.permissions import is_assigned_lawyer
from apps.verification.services import (
    _validate_beneficiary_release_prerequisites,
    _normalized_beneficiary_name,
    _will_entry_name,
    get_beneficiary_will_entries,
)
from .blockchain import (
    WorkflowConfigurationError,
    WorkflowUnavailable,
    _client,
    action_nonce,
    active_wallet_for,
    _event_value_matches,
    event_value,
    refresh_case_workflow,
    refresh_release_workflow,
    refresh_will_registration,
    refresh_witness_workflow,
    refresh_transaction,
    submit_transaction,
    typed_data,
    verify_typed_signature,
)
from .crypto import encrypt_transaction
from .models import (
    BeneficiaryReleaseWorkflow,
    BeneficiaryReleaseRevocation,
    CaseWorkflow,
    WillWorkflowRegistration,
    WorkflowStatus,
    WorkflowAdminOperation,
    WitnessWorkflowConfirmation,
)

SIGNATURE_LIFETIME_SECONDS = 900
MAX_SIGNATURE_LIFETIME_SECONDS = 1800
LAWYER_FIELDS = [
    {'name': 'willRef', 'type': 'bytes32'},
    {'name': 'caseRef', 'type': 'bytes32'},
    {'name': 'witnessSetHash', 'type': 'bytes32'},
    {'name': 'witnessCount', 'type': 'uint256'},
    {'name': 'nonce', 'type': 'uint256'},
    {'name': 'deadline', 'type': 'uint64'},
    {'name': 'lawyer', 'type': 'address'},
]
WITNESS_FIELDS = [
    {'name': 'willRef', 'type': 'bytes32'},
    {'name': 'caseRef', 'type': 'bytes32'},
    {'name': 'nonce', 'type': 'uint256'},
    {'name': 'deadline', 'type': 'uint64'},
    {'name': 'witness', 'type': 'address'},
]
RELEASE_FIELDS = [
    {'name': 'willRef', 'type': 'bytes32'},
    {'name': 'caseRef', 'type': 'bytes32'},
    {'name': 'beneficiaryRef', 'type': 'bytes32'},
    {'name': 'entryScopeHash', 'type': 'bytes32'},
    {'name': 'nonce', 'type': 'uint256'},
    {'name': 'deadline', 'type': 'uint64'},
    {'name': 'lawyer', 'type': 'address'},
]
REVOCATION_FIELDS = [
    {'name': 'willRef', 'type': 'bytes32'},
    {'name': 'caseRef', 'type': 'bytes32'},
    {'name': 'beneficiaryRef', 'type': 'bytes32'},
    {'name': 'nonce', 'type': 'uint256'},
    {'name': 'deadline', 'type': 'uint64'},
    {'name': 'lawyer', 'type': 'address'},
]
FINALIZATION_FIELDS = [
    {'name': 'willRef', 'type': 'bytes32'},
    {'name': 'integrityCommitment', 'type': 'bytes32'},
    {'name': 'finalizedVersion', 'type': 'uint64'},
    {'name': 'nonce', 'type': 'uint256'},
    {'name': 'deadline', 'type': 'uint64'},
    {'name': 'owner', 'type': 'address'},
]


def _deadline():
    return int((timezone.now() + timedelta(seconds=SIGNATURE_LIFETIME_SECONDS)).timestamp())


def _validate_signature_window(nonce, deadline, action):
    if not isinstance(nonce, int) or nonce < 0:
        raise ValidationError({'nonce': 'A non-negative signature nonce is required.'})
    if not isinstance(deadline, int):
        raise ValidationError({'deadline': 'A signature deadline is required.'})
    now = int(timezone.now().timestamp())
    if deadline <= now or deadline > now + MAX_SIGNATURE_LIFETIME_SECONDS:
        raise ValidationError({'deadline': 'The signature is expired or has an excessive lifetime.'})


def _hex32(value):
    return f'0x{value}'


def _bytes32(value):
    return bytes.fromhex(value.removeprefix('0x'))


def _witness_set_hash(addresses):
    normalized_addresses = [Web3.to_checksum_address(address) for address in addresses]
    return Web3.solidity_keccak(['address[]'], [normalized_addresses]).hex().removeprefix('0x')


def _active_registration(will):
    try:
        registration = will.workflow_registration
    except WillWorkflowRegistration.DoesNotExist as error:
        raise ValidationError('The will has no blockchain workflow registration record.') from error
    if registration.transaction_hash:
        refresh_will_registration(registration)
    if registration.status != WorkflowStatus.CONFIRMED:
        raise ValidationError('The finalized will must be confirmed on the workflow chain first.')
    return registration


def prepare_will_registration(will):
    integrity = WillIntegrityRecord.objects.filter(will=will).first()
    if not integrity:
        raise ValidationError('A finalized will integrity commitment is required.')
    if integrity.anchor_status != AnchorStatus.CONFIRMED:
        raise ValidationError('The integrity commitment must be confirmed on the integrity chain first.')
    configured_integrity_address = getattr(settings, 'INTEGRITY_CONTRACT_ADDRESS', '')
    if (
        integrity.chain_id != settings.INTEGRITY_CHAIN_ID
        or not configured_integrity_address
        or integrity.contract_address.lower() != configured_integrity_address.lower()
    ):
        raise ValidationError('The integrity record does not match the configured integrity chain and contract.')
    try:
        anchor_matches = verify_anchor(integrity)
    except IntegrityBlockchainConfigurationError as error:
        raise WorkflowConfigurationError('The integrity registry configuration is invalid.') from error
    except IntegrityBlockchainUnavailable as error:
        raise WorkflowUnavailable('The integrity registry cannot be verified right now.') from error
    if not anchor_matches:
        raise ValidationError('The integrity commitment is not confirmed by the configured integrity registry.')

    registration, _ = WillWorkflowRegistration.objects.get_or_create(
        will=will,
        defaults={
            'will_ref': integrity.record_reference,
            'integrity_commitment': integrity.commitment,
            'finalized_version': integrity.finalized_version,
        },
    )
    if (
        registration.will_ref != integrity.record_reference
        or registration.integrity_commitment != integrity.commitment
        or registration.finalized_version != integrity.finalized_version
    ):
        raise ValidationError('The workflow registration no longer matches the finalized integrity record.')
    owner_wallet = active_wallet_for(will.owner)
    if registration.owner_address and registration.owner_address.lower() != owner_wallet.address.lower():
        raise ValidationError('The active owner wallet differs from the wallet that started registration.')
    if registration.status == WorkflowStatus.PENDING and registration.transaction_hash:
        refresh_will_registration(registration)
    if registration.status == WorkflowStatus.CONFIRMED:
        return registration, None
    if registration.status == WorkflowStatus.PENDING and registration.transaction_hash:
        return registration, None
    nonce = action_nonce(owner_wallet.address, 'WillFinalization')
    deadline = _deadline()
    message = {
        'willRef': _hex32(registration.will_ref),
        'integrityCommitment': _hex32(registration.integrity_commitment),
        'finalizedVersion': registration.finalized_version,
        'nonce': nonce,
        'deadline': deadline,
        'owner': Web3.to_checksum_address(owner_wallet.address),
    }
    return registration, typed_data('WillFinalization', FINALIZATION_FIELDS, message)


@transaction.atomic
def submit_will_registration(will, signature, nonce, deadline, request=None):
    registration, _ = prepare_will_registration(will)
    if registration.status == WorkflowStatus.CONFIRMED:
        return registration
    if registration.status == WorkflowStatus.PENDING and registration.transaction_hash:
        return registration
    owner_wallet = active_wallet_for(will.owner)
    _validate_signature_window(nonce, deadline, 'WillFinalization')
    expected_nonce = action_nonce(owner_wallet.address, 'WillFinalization')
    if nonce != expected_nonce:
        raise ValidationError({'nonce': 'The wallet approval has already been used or is stale.'})
    message = {
        'willRef': _hex32(registration.will_ref),
        'integrityCommitment': _hex32(registration.integrity_commitment),
        'finalizedVersion': registration.finalized_version,
        'nonce': nonce,
        'deadline': deadline,
        'owner': Web3.to_checksum_address(owner_wallet.address),
    }
    data = typed_data('WillFinalization', FINALIZATION_FIELDS, message)
    verify_typed_signature(owner_wallet, data, signature)

    web3, contract, _ = _client()
    transaction = contract.functions.registerFinalizedWill(
        _bytes32(registration.will_ref),
        _bytes32(registration.integrity_commitment),
        registration.finalized_version,
        nonce,
        deadline,
        Web3.to_checksum_address(owner_wallet.address),
        signature,
    )
    registration.owner_address = owner_wallet.address
    registration.save(update_fields=['owner_address', 'updated_at'])
    result = submit_transaction(
        registration,
        transaction,
        'WillRegistered',
        {
            'willRef': event_value(registration.will_ref),
            'integrityCommitment': event_value(registration.integrity_commitment),
            'finalizedVersion': registration.finalized_version,
            'owner': Web3.to_checksum_address(owner_wallet.address),
        },
    )
    _audit_workflow(
        result,
        AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_SUBMITTED
        if result.status == WorkflowStatus.PENDING
        else AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_CONFIRMED,
        request=request,
        actor=will.owner,
        details={'action': 'WILL_REGISTRATION', 'will_ref': registration.will_ref},
    )
    return result


def _frozen_witnesses(case):
    rows = list(
        CaseWitnessConfirmation.objects.filter(case=case)
        .select_related('witness')
        .order_by('witness_id', 'pk')
    )
    try:
        workflow_case = case.blockchain_workflow
    except CaseWorkflow.DoesNotExist as error:
        raise ValidationError('The post-death witness list has not been frozen for this case.') from error
    if not workflow_case.witness_set_frozen_at or not rows:
        raise ValidationError('At least one witness must be frozen at lawyer approval before blockchain approval.')
    return workflow_case, rows


def _case_addresses(case, actor):
    workflow_case, confirmations = _frozen_witnesses(case)
    lawyer_wallet = active_wallet_for(actor)
    witness_wallets = [(confirmation, active_wallet_for(confirmation.witness)) for confirmation in confirmations]
    addresses = sorted(
        [wallet.address for _, wallet in witness_wallets],
        key=lambda address: int(address, 16),
    )
    if len({address.lower() for address in addresses}) != len(addresses):
        raise ValidationError('The frozen witness set contains duplicate verified wallet addresses.')
    return workflow_case, confirmations, lawyer_wallet, witness_wallets, addresses


def _ensure_contract_role(will_ref, wallet, role):
    from requests.exceptions import RequestException
    from web3.exceptions import Web3Exception

    admin_key = getattr(settings, 'WORKFLOW_ADMIN_PRIVATE_KEY', '')
    if not admin_key:
        raise WorkflowConfigurationError('Workflow administrator signing is not configured.')
    web3, contract, administrator = _client(signing_key=admin_key, administrator=True)
    address = Web3.to_checksum_address(wallet.address)
    if contract.functions.workflowSigners(_bytes32(will_ref), address, role).call():
        return
    nonce = web3.eth.get_transaction_count(administrator.address, 'pending')
    method = contract.functions.setWorkflowSigner(_bytes32(will_ref), address, role, True)
    transaction = method.build_transaction({
        'from': administrator.address,
        'nonce': nonce,
        'chainId': settings.WORKFLOW_CHAIN_ID,
        'gasPrice': web3.eth.gas_price,
    })
    transaction['gas'] = int(web3.eth.estimate_gas(transaction) * 1.2)
    signed = administrator.sign_transaction(transaction)
    tx_hash = web3.eth.send_raw_transaction(bytes(signed.raw_transaction))
    try:
        receipt = web3.eth.wait_for_transaction_receipt(
            tx_hash,
            timeout=settings.WORKFLOW_RPC_TIMEOUT,
        )
    except (TimeoutError, RequestException, OSError, Web3Exception) as error:
        raise WorkflowUnavailable('Workflow signer authorization is awaiting confirmation.') from error
    if receipt['status'] != 1:
        raise WorkflowUnavailable('Workflow signer authorization failed on chain.')
    event = contract.events.WorkflowSignerUpdated().process_receipt(receipt)
    if not any(
        item['args']['willRef'] == _bytes32(will_ref)
        and item['args']['signer'].lower() == wallet.address.lower()
        and item['args']['role'] == role
        and item['args']['enabled']
        for item in event
    ):
        raise WorkflowUnavailable('Workflow signer authorization event could not be verified.')
    confirmations = max(0, web3.eth.block_number - receipt['blockNumber'] + 1)
    if confirmations < settings.WORKFLOW_CONFIRMATIONS:
        raise WorkflowUnavailable('Workflow signer authorization is awaiting confirmations.')


def prepare_case_approval(case, actor):
    if (
        case.case_type != VerificationCase.CaseType.POST_DEATH_VERIFY
        or case.status != VerificationCase.Status.APPROVED
        or case.will_id is None
        or not is_assigned_lawyer(case, actor)
    ):
        raise PermissionDenied('Only the assigned lawyer can approve an approved post-death case on chain.')
    will_registration = _active_registration(case.will)
    workflow_case, confirmations, lawyer_wallet, witness_wallets, addresses = _case_addresses(case, actor)
    for _, witness_wallet in witness_wallets:
        _ensure_contract_role(will_registration.will_ref, witness_wallet, 2)
    for confirmation, witness_wallet in witness_wallets:
        workflow_confirmation, _ = WitnessWorkflowConfirmation.objects.get_or_create(
            confirmation=confirmation,
        )
        if workflow_confirmation.witness_address != witness_wallet.address:
            workflow_confirmation.witness_address = witness_wallet.address
            workflow_confirmation.save(update_fields=['witness_address', 'updated_at'])
    _ensure_contract_role(will_registration.will_ref, lawyer_wallet, 1)

    workflow_case.witness_set_hash = _witness_set_hash(addresses)
    workflow_case.witness_count = len(addresses)
    workflow_case.lawyer_address = lawyer_wallet.address
    workflow_case.save(update_fields=[
        'witness_set_hash',
        'witness_count',
        'lawyer_address',
        'updated_at',
    ])
    if workflow_case.transaction_hash:
        refresh_case_workflow(workflow_case)
    if workflow_case.status == WorkflowStatus.CONFIRMED:
        return workflow_case, None
    if workflow_case.status == WorkflowStatus.PENDING and workflow_case.transaction_hash:
        return workflow_case, None

    nonce = action_nonce(lawyer_wallet.address, 'CaseApproval')
    deadline = _deadline()
    message = {
        'willRef': _hex32(will_registration.will_ref),
        'caseRef': _hex32(workflow_case.case_ref),
        'witnessSetHash': _hex32(workflow_case.witness_set_hash),
        'witnessCount': workflow_case.witness_count,
        'nonce': nonce,
        'deadline': deadline,
        'lawyer': Web3.to_checksum_address(lawyer_wallet.address),
    }
    return workflow_case, typed_data('CaseApproval', LAWYER_FIELDS, message)


@transaction.atomic
def submit_case_approval(case, actor, signature, nonce, deadline, request=None):
    workflow_case, _ = prepare_case_approval(case, actor)
    if workflow_case.status == WorkflowStatus.CONFIRMED:
        return workflow_case
    if workflow_case.status == WorkflowStatus.PENDING and workflow_case.transaction_hash:
        return workflow_case
    will_registration = _active_registration(case.will)
    workflow_case, confirmations, lawyer_wallet, witness_wallets, addresses = _case_addresses(case, actor)
    _validate_signature_window(nonce, deadline, 'CaseApproval')
    if nonce != action_nonce(lawyer_wallet.address, 'CaseApproval'):
        raise ValidationError({'nonce': 'The lawyer approval has already been used or is stale.'})
    message = {
        'willRef': _hex32(will_registration.will_ref),
        'caseRef': _hex32(workflow_case.case_ref),
        'witnessSetHash': _hex32(workflow_case.witness_set_hash),
        'witnessCount': workflow_case.witness_count,
        'nonce': nonce,
        'deadline': deadline,
        'lawyer': Web3.to_checksum_address(lawyer_wallet.address),
    }
    data = typed_data('CaseApproval', LAWYER_FIELDS, message)
    verify_typed_signature(lawyer_wallet, data, signature)

    _, contract, _ = _client()
    method = contract.functions.approveCase(
        _bytes32(will_registration.will_ref),
        _bytes32(workflow_case.case_ref),
        [Web3.to_checksum_address(address) for address in addresses],
        nonce,
        deadline,
        Web3.to_checksum_address(lawyer_wallet.address),
        signature,
    )
    workflow_case.lawyer_address = lawyer_wallet.address
    result = submit_transaction(
        workflow_case,
        method,
        'CaseApproved',
        {
            'willRef': event_value(will_registration.will_ref),
            'caseRef': event_value(workflow_case.case_ref),
            'lawyer': Web3.to_checksum_address(lawyer_wallet.address),
            'witnessSetHash': event_value(workflow_case.witness_set_hash),
            'witnessCount': workflow_case.witness_count,
        },
    )
    _audit_workflow(
        result,
        AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_SUBMITTED
        if result.status == WorkflowStatus.PENDING
        else AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_CONFIRMED,
        request=request,
        actor=actor,
        details={'action': 'CASE_APPROVAL', 'case_ref': workflow_case.case_ref},
    )
    return result


def prepare_witness_confirmation(confirmation, actor):
    if confirmation.witness_id != actor.pk or confirmation.case.status != VerificationCase.Status.APPROVED:
        raise PermissionDenied('Only the assigned witness can confirm this approved post-death case.')
    if confirmation.status != CaseWitnessConfirmation.Status.PENDING:
        raise ValidationError('This witness request is no longer pending.')
    workflow_case, rows = _frozen_witnesses(confirmation.case)
    if confirmation.pk not in {row.pk for row in rows}:
        raise ValidationError('This witness is not part of the frozen case witness set.')
    refresh_case_workflow(workflow_case)
    if workflow_case.status != WorkflowStatus.CONFIRMED:
        raise ValidationError('The lawyer’s on-chain case approval must be confirmed first.')
    witness_wallet = active_wallet_for(actor)
    witness_workflow, _ = WitnessWorkflowConfirmation.objects.get_or_create(confirmation=confirmation)
    if witness_workflow.status == WorkflowStatus.PENDING and witness_workflow.transaction_hash:
        refresh_witness_workflow(witness_workflow)
    if witness_workflow.status == WorkflowStatus.CONFIRMED:
        return witness_workflow, None
    if witness_workflow.status == WorkflowStatus.PENDING and witness_workflow.transaction_hash:
        return witness_workflow, None
    nonce = action_nonce(witness_wallet.address, 'WitnessConfirmation')
    deadline = _deadline()
    message = {
        'willRef': _hex32(confirmation.case.will.workflow_registration.will_ref),
        'caseRef': _hex32(workflow_case.case_ref),
        'nonce': nonce,
        'deadline': deadline,
        'witness': Web3.to_checksum_address(witness_wallet.address),
    }
    return witness_workflow, typed_data('WitnessConfirmation', WITNESS_FIELDS, message)


@transaction.atomic
def submit_witness_confirmation(confirmation, actor, signature, nonce, deadline, statement='', request=None):
    workflow_confirmation, _ = prepare_witness_confirmation(confirmation, actor)
    if workflow_confirmation.status == WorkflowStatus.CONFIRMED:
        return workflow_confirmation
    if workflow_confirmation.status == WorkflowStatus.PENDING and workflow_confirmation.transaction_hash:
        return workflow_confirmation
    witness_wallet = active_wallet_for(actor)
    workflow_case = confirmation.case.blockchain_workflow
    will_registration = _active_registration(confirmation.case.will)
    _validate_signature_window(nonce, deadline, 'WitnessConfirmation')
    if nonce != action_nonce(witness_wallet.address, 'WitnessConfirmation'):
        raise ValidationError({'nonce': 'The witness approval has already been used or is stale.'})
    message = {
        'willRef': _hex32(will_registration.will_ref),
        'caseRef': _hex32(workflow_case.case_ref),
        'nonce': nonce,
        'deadline': deadline,
        'witness': Web3.to_checksum_address(witness_wallet.address),
    }
    data = typed_data('WitnessConfirmation', WITNESS_FIELDS, message)
    verify_typed_signature(witness_wallet, data, signature)

    _, contract, _ = _client()
    method = contract.functions.confirmWitness(
        _bytes32(workflow_case.case_ref),
        nonce,
        deadline,
        Web3.to_checksum_address(witness_wallet.address),
        signature,
    )
    workflow_confirmation.witness_address = witness_wallet.address
    workflow_confirmation.statement = statement
    workflow_confirmation.save(update_fields=['witness_address', 'statement', 'updated_at'])
    result = submit_transaction(
        workflow_confirmation,
        method,
        'WitnessConfirmed',
        {
            'willRef': event_value(will_registration.will_ref),
            'caseRef': event_value(workflow_case.case_ref),
            'witness': Web3.to_checksum_address(witness_wallet.address),
        },
    )
    if result.status == WorkflowStatus.CONFIRMED:
        confirmation.status = CaseWitnessConfirmation.Status.CONFIRMED
        confirmation.responded_at = timezone.now()
        confirmation.statement = statement
        confirmation.save(update_fields=['status', 'responded_at', 'statement'])
    _audit_workflow(
        result,
        AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_CONFIRMED
        if result.status == WorkflowStatus.CONFIRMED
        else AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_SUBMITTED,
        request=request,
        actor=actor,
        details={'action': 'WITNESS_CONFIRMATION', 'case_ref': workflow_case.case_ref},
    )
    return result


def _entry_scope_paths(relationship):
    content = relationship.will.content if isinstance(relationship.will.content, dict) else {}
    beneficiary_name = _normalized_beneficiary_name(relationship.full_name)
    beneficiary_entries = content.get('beneficiaries', [])
    gifts = content.get('gifts', [])
    paths = []
    if isinstance(beneficiary_entries, list):
        paths.extend(
            f'beneficiaries:{index}'
            for index, entry in enumerate(beneficiary_entries)
            if _normalized_beneficiary_name(_will_entry_name(entry, 'full_name')) == beneficiary_name
        )
    if isinstance(gifts, list):
        paths.extend(
            f'gifts:{index}'
            for index, gift in enumerate(gifts)
            if isinstance(gift, dict)
            and _normalized_beneficiary_name(_will_entry_name(gift, 'beneficiary_name')) == beneficiary_name
        )
    return paths


def _entry_scope_hash(relationship, salt):
    paths = _entry_scope_paths(relationship)
    return Web3.keccak(text=json.dumps(
        {'paths': paths, 'salt': salt},
        sort_keys=True,
        separators=(',', ':'),
    )).hex().removeprefix('0x')


def _validate_release_business_rules(case, actor, relationship):
    if (
        case.case_type != VerificationCase.CaseType.POST_DEATH_VERIFY
        or case.status != VerificationCase.Status.APPROVED
        or case.assigned_lawyer_id != actor.pk
        or relationship.will_id != case.will_id
        or relationship.status not in (WillBeneficiary.Status.PENDING, WillBeneficiary.Status.ACTIVE)
        or relationship.relationship_type not in {
            WillBeneficiary.RelationshipType.PRIMARY,
            WillBeneficiary.RelationshipType.CONTINGENT,
            WillBeneficiary.RelationshipType.RESIDUAL,
        }
    ):
        raise PermissionDenied('Only the assigned lawyer can authorize an eligible beneficiary for this case.')
    entries = get_beneficiary_will_entries(relationship)
    if not entries['eligible']:
        raise ValidationError({'beneficiary_ids': entries['reason']})
    if (
        relationship.will_entry_review_status != WillBeneficiary.WillEntryReviewStatus.VERIFIED
        or relationship.will_entry_reviewed_case_id != case.pk
        or relationship.will_entry_reviewed_by_id != case.assigned_lawyer_id
        or relationship.will_entry_reviewed_at is None
    ):
        raise ValidationError({'beneficiary_ids': 'Every released beneficiary entry must be verified by the assigned lawyer for this case.'})


def prepare_beneficiary_releases(case, beneficiary_ids, actor):
    workflow_case, confirmations = _frozen_witnesses(case)
    if workflow_case.transaction_hash:
        refresh_case_workflow(workflow_case)
    if workflow_case.status != WorkflowStatus.CONFIRMED:
        raise ValidationError('The blockchain case approval must be confirmed before release authorization.')
    for confirmation in confirmations:
        try:
            if confirmation.blockchain_workflow.transaction_hash:
                refresh_witness_workflow(confirmation.blockchain_workflow)
        except WitnessWorkflowConfirmation.DoesNotExist as error:
            raise ValidationError('The on-chain witness confirmation set is incomplete; release is blocked.') from error
    _validate_beneficiary_release_prerequisites(case, actor)
    if not confirmations or any(
        confirmation.status != CaseWitnessConfirmation.Status.CONFIRMED
        or not hasattr(confirmation, 'blockchain_workflow')
        or confirmation.blockchain_workflow.status != WorkflowStatus.CONFIRMED
        for confirmation in confirmations
    ):
        raise ValidationError('Every witness on the frozen list must confirm on chain before release authorization.')

    will_registration = _active_registration(case.will)
    lawyer_wallet = active_wallet_for(actor)
    if not beneficiary_ids or len(beneficiary_ids) != len(set(beneficiary_ids)):
        raise ValidationError({'beneficiary_ids': 'Provide a non-empty list of unique beneficiary IDs.'})
    relationships = list(
        WillBeneficiary.objects.select_for_update().filter(
            pk__in=beneficiary_ids,
            will_id=case.will_id,
        ).order_by('pk')
    )
    if len(relationships) != len(beneficiary_ids):
        raise ValidationError({'beneficiary_ids': 'One or more beneficiary relationships are unavailable for this case.'})

    prepared = []
    for relationship in relationships:
        _validate_release_business_rules(case, actor, relationship)
        scope_salt = secrets.token_hex(32)
        scope_hash = _entry_scope_hash(relationship, scope_salt)
        release_workflow, created = BeneficiaryReleaseWorkflow.objects.get_or_create(
            case=case,
            beneficiary=relationship,
            defaults={
                'entry_scope_hash': scope_hash,
                'scope_salt': scope_salt,
                'lawyer_address': lawyer_wallet.address,
            },
        )
        if not created and release_workflow.status in {
            WorkflowStatus.PENDING,
            WorkflowStatus.CONFIRMED,
        }:
            if release_workflow.entry_scope_hash != scope_hash:
                scope_salt = release_workflow.scope_salt
                scope_hash = _entry_scope_hash(relationship, scope_salt)
            if release_workflow.entry_scope_hash != scope_hash:
                raise ValidationError('The existing release scope does not match the currently approved entries.')
        if release_workflow.transaction_hash and release_workflow.status == WorkflowStatus.PENDING:
            refresh_release_workflow(release_workflow)
        if release_workflow.status == WorkflowStatus.CONFIRMED:
            materialize_confirmed_release(release_workflow, actor)
            prepared.append((release_workflow, None))
            continue
        if release_workflow.status == WorkflowStatus.PENDING and release_workflow.transaction_hash:
            prepared.append((release_workflow, None))
            continue
        elif not created and release_workflow.status == WorkflowStatus.PREPARED:
            scope_hash = _entry_scope_hash(relationship, release_workflow.scope_salt)
            if release_workflow.entry_scope_hash != scope_hash:
                release_workflow.entry_scope_hash = scope_hash
                release_workflow.save(update_fields=['entry_scope_hash', 'updated_at'])
        if release_workflow.status == WorkflowStatus.CONFIRMED:
            prepared.append((release_workflow, None))
            continue
        if release_workflow.status == WorkflowStatus.REVOKED:
            raise ValidationError('A revoked beneficiary release cannot be re-authorized.')
        nonce = action_nonce(lawyer_wallet.address, 'BeneficiaryRelease')
        deadline = _deadline()
        message = {
            'willRef': _hex32(will_registration.will_ref),
            'caseRef': _hex32(workflow_case.case_ref),
            'beneficiaryRef': _hex32(release_workflow.beneficiary_ref),
            'entryScopeHash': _hex32(release_workflow.entry_scope_hash),
            'nonce': nonce,
            'deadline': deadline,
            'lawyer': Web3.to_checksum_address(lawyer_wallet.address),
        }
        prepared.append((
            release_workflow,
            typed_data('BeneficiaryRelease', RELEASE_FIELDS, message),
        ))
    return prepared


@transaction.atomic
def submit_beneficiary_release(case, beneficiary_id, actor, signature, nonce, deadline, request=None):
    prepared = prepare_beneficiary_releases(case, [beneficiary_id], actor)
    release_workflow, _ = prepared[0]
    if release_workflow.status == WorkflowStatus.CONFIRMED:
        return materialize_confirmed_release(release_workflow, actor, request=request)
    if release_workflow.status == WorkflowStatus.PENDING and release_workflow.transaction_hash:
        return release_workflow
    lawyer_wallet = active_wallet_for(actor)
    _validate_signature_window(nonce, deadline, 'BeneficiaryRelease')
    if nonce != action_nonce(lawyer_wallet.address, 'BeneficiaryRelease'):
        raise ValidationError({'nonce': 'The lawyer approval has already been used or is stale.'})
    workflow_case = case.blockchain_workflow
    will_registration = _active_registration(case.will)
    message = {
        'willRef': _hex32(will_registration.will_ref),
        'caseRef': _hex32(workflow_case.case_ref),
        'beneficiaryRef': _hex32(release_workflow.beneficiary_ref),
        'entryScopeHash': _hex32(release_workflow.entry_scope_hash),
        'nonce': nonce,
        'deadline': deadline,
        'lawyer': Web3.to_checksum_address(lawyer_wallet.address),
    }
    data = typed_data('BeneficiaryRelease', RELEASE_FIELDS, message)
    verify_typed_signature(lawyer_wallet, data, signature)

    _, contract, _ = _client()
    method = contract.functions.authorizeBeneficiaryRelease(
        _bytes32(workflow_case.case_ref),
        _bytes32(release_workflow.beneficiary_ref),
        _bytes32(release_workflow.entry_scope_hash),
        nonce,
        deadline,
        Web3.to_checksum_address(lawyer_wallet.address),
        signature,
    )
    release_workflow.lawyer_address = lawyer_wallet.address
    result = submit_transaction(
        release_workflow,
        method,
        'BeneficiaryReleaseAuthorized',
        {
            'willRef': event_value(will_registration.will_ref),
            'caseRef': event_value(workflow_case.case_ref),
            'beneficiaryRef': event_value(release_workflow.beneficiary_ref),
            'entryScopeHash': event_value(release_workflow.entry_scope_hash),
        },
    )
    _audit_workflow(
        result,
        AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_CONFIRMED
        if result.status == WorkflowStatus.CONFIRMED
        else AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_SUBMITTED,
        request=request,
        actor=actor,
        details={
            'action': 'BENEFICIARY_RELEASE',
            'case_ref': workflow_case.case_ref,
            'beneficiary_ref': release_workflow.beneficiary_ref,
        },
    )
    if result.status == WorkflowStatus.CONFIRMED:
        materialize_confirmed_release(result, actor, request=request)
    return result


def prepare_release_revocation(release_workflow, actor):
    if not is_assigned_lawyer(release_workflow.case, actor):
        raise PermissionDenied('Only the lawyer who authorized this case can revoke its release.')
    if release_workflow.status == WorkflowStatus.REVOKED:
        raise ValidationError('This beneficiary release has already been revoked.')
    if release_workflow.status != WorkflowStatus.CONFIRMED:
        raise ValidationError('Only a confirmed beneficiary release can be revoked.')
    from .blockchain import refresh_release_workflow
    if not refresh_release_workflow(release_workflow):
        if release_workflow.status == WorkflowStatus.REVOKED:
            raise ValidationError('This beneficiary release has already been revoked.')
        raise ValidationError('The beneficiary release is not currently authorized on chain.')
    if release_workflow.status == WorkflowStatus.REVOKED:
        raise ValidationError('This beneficiary release has already been revoked.')
    lawyer_wallet = active_wallet_for(actor)
    if lawyer_wallet.address.lower() != release_workflow.lawyer_address.lower():
        raise PermissionDenied('Only the wallet that authorized this release can revoke it.')
    try:
        revocation = release_workflow.revocation
    except BeneficiaryReleaseRevocation.DoesNotExist:
        revocation = BeneficiaryReleaseRevocation.objects.create(
            release_workflow=release_workflow,
            actor_address=lawyer_wallet.address,
        )
    if revocation.status == WorkflowStatus.PENDING and revocation.transaction_hash:
        refresh_transaction(
            revocation,
            'BeneficiaryReleaseRevoked',
            _revocation_event(release_workflow, lawyer_wallet.address, emergency=False),
        )
    if revocation.status == WorkflowStatus.CONFIRMED:
        return revocation, None
    if revocation.status == WorkflowStatus.PENDING and revocation.transaction_hash:
        return revocation, None
    nonce = action_nonce(lawyer_wallet.address, 'ReleaseRevocation')
    deadline = _deadline()
    workflow_case = release_workflow.case.blockchain_workflow
    will_registration = _active_registration(release_workflow.case.will)
    message = {
        'willRef': _hex32(will_registration.will_ref),
        'caseRef': _hex32(workflow_case.case_ref),
        'beneficiaryRef': _hex32(release_workflow.beneficiary_ref),
        'nonce': nonce,
        'deadline': deadline,
        'lawyer': Web3.to_checksum_address(lawyer_wallet.address),
    }
    return revocation, typed_data('ReleaseRevocation', REVOCATION_FIELDS, message)


@transaction.atomic
def submit_release_revocation(release_workflow, actor, signature, nonce, deadline, request=None):
    revocation, _ = prepare_release_revocation(release_workflow, actor)
    if revocation.status == WorkflowStatus.CONFIRMED:
        _mark_release_revoked(release_workflow)
        return revocation
    if revocation.status == WorkflowStatus.PENDING and revocation.transaction_hash:
        return revocation
    lawyer_wallet = active_wallet_for(actor)
    _validate_signature_window(nonce, deadline, 'ReleaseRevocation')
    if nonce != action_nonce(lawyer_wallet.address, 'ReleaseRevocation'):
        raise ValidationError({'nonce': 'The lawyer revocation approval has already been used or is stale.'})
    workflow_case = release_workflow.case.blockchain_workflow
    will_registration = _active_registration(release_workflow.case.will)
    message = {
        'willRef': _hex32(will_registration.will_ref),
        'caseRef': _hex32(workflow_case.case_ref),
        'beneficiaryRef': _hex32(release_workflow.beneficiary_ref),
        'nonce': nonce,
        'deadline': deadline,
        'lawyer': Web3.to_checksum_address(lawyer_wallet.address),
    }
    data = typed_data('ReleaseRevocation', REVOCATION_FIELDS, message)
    verify_typed_signature(lawyer_wallet, data, signature)
    _, contract, _ = _client()
    method = contract.functions.revokeBeneficiaryRelease(
        _bytes32(workflow_case.case_ref),
        _bytes32(release_workflow.beneficiary_ref),
        nonce,
        deadline,
        Web3.to_checksum_address(lawyer_wallet.address),
        signature,
    )
    revocation.actor_address = lawyer_wallet.address
    result = submit_transaction(
        revocation,
        method,
        'BeneficiaryReleaseRevoked',
        _revocation_event(release_workflow, lawyer_wallet.address, emergency=False),
    )
    if result.status == WorkflowStatus.CONFIRMED:
        _mark_release_revoked(release_workflow)
    _audit_workflow(
        result,
        AuditEvent.EventType.BLOCKCHAIN_RELEASE_REVOKED
        if result.status == WorkflowStatus.CONFIRMED
        else AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_SUBMITTED,
        request=request,
        actor=actor,
        target_user=release_workflow.beneficiary.beneficiary_user,
        details={
            'case_id': release_workflow.case_id,
            'beneficiary_ref': release_workflow.beneficiary_ref,
            'emergency': False,
        },
    )
    return result


def _revocation_event(release_workflow, actor_address, emergency):
    return {
        'willRef': event_value(release_workflow.case.will.workflow_registration.will_ref),
        'caseRef': event_value(release_workflow.case.blockchain_workflow.case_ref),
        'beneficiaryRef': event_value(release_workflow.beneficiary_ref),
        'actor': Web3.to_checksum_address(actor_address),
        'emergency': emergency,
    }


def _mark_release_revoked(release_workflow):
    release_workflow.status = WorkflowStatus.REVOKED
    release_workflow.save(update_fields=['status', 'updated_at'])
    if release_workflow.release_id and release_workflow.release.status != BeneficiaryRelease.Status.REVOKED:
        release_workflow.release.status = BeneficiaryRelease.Status.REVOKED
        release_workflow.release.save(update_fields=['status', 'updated_at'])


@transaction.atomic
def materialize_confirmed_release(release_workflow, actor=None, request=None):
    if release_workflow.status != WorkflowStatus.CONFIRMED:
        raise ValidationError('A blockchain-confirmed release is required before creating beneficiary access.')
    relationship = release_workflow.beneficiary
    case = release_workflow.case
    existing = BeneficiaryRelease.objects.filter(beneficiary=relationship).first()
    if existing and existing.case_id != case.pk:
        raise ValidationError('This beneficiary already has a release under another case.')
    release, created = BeneficiaryRelease.objects.get_or_create(
        beneficiary=relationship,
        defaults={
            'case': case,
            'authorized_by': actor or case.assigned_lawyer,
            'status': BeneficiaryRelease.Status.AUTHORIZED,
        },
    )
    release_workflow.release = release
    release_workflow.save(update_fields=['release', 'updated_at'])
    outbox, _ = BeneficiaryNotificationOutbox.objects.get_or_create(
        release=release,
        defaults={
            'recipient_email': relationship.normalized_email,
            'available_at': timezone.now(),
        },
    )
    if created:
        _audit_workflow(
            release_workflow,
            AuditEvent.EventType.BENEFICIARY_RELEASE_AUTHORIZED,
            request=request,
            actor=actor or case.assigned_lawyer,
            target_user=relationship.beneficiary_user,
            details={
                'case_id': case.pk,
                'release_id': release.pk,
                'relationship_id': relationship.pk,
                'source': 'will_content_blockchain_confirmed',
            },
        )
    if outbox.status == BeneficiaryNotificationOutbox.Status.PENDING:
        from apps.verification.services import dispatch_beneficiary_notification
        transaction.on_commit(lambda: dispatch_beneficiary_notification(outbox.pk))
    return release


def _admin_transaction(method, event_name, event_expected, record=None):
    from requests.exceptions import RequestException
    from web3.exceptions import TimeExhausted, Web3Exception

    admin_key = getattr(settings, 'WORKFLOW_ADMIN_PRIVATE_KEY', '')
    if not admin_key:
        raise WorkflowConfigurationError('Workflow administrator signing is not configured.')
    web3, contract, administrator = _client(signing_key=admin_key, administrator=True)
    nonce = web3.eth.get_transaction_count(administrator.address, 'pending')
    transaction = method.build_transaction({
        'from': administrator.address,
        'nonce': nonce,
        'chainId': settings.WORKFLOW_CHAIN_ID,
        'gasPrice': web3.eth.gas_price,
    })
    transaction['gas'] = int(web3.eth.estimate_gas(transaction) * 1.2)
    signed = administrator.sign_transaction(transaction)
    transaction_hash = Web3.to_hex(signed.hash)
    if record is not None:
        record.status = WorkflowStatus.PENDING
        record.transaction_hash = transaction_hash
        record.block_number = None
        record.confirmations = 0
        record.encrypted_raw_transaction = encrypt_transaction(bytes(signed.raw_transaction))
        record.last_error_code = ''
        record.submitted_at = timezone.now()
        if hasattr(record, 'administrator_address'):
            record.administrator_address = administrator.address
            record.save(update_fields=[
                'status', 'paused', 'transaction_hash', 'block_number', 'confirmations',
                'encrypted_raw_transaction', 'last_error_code', 'submitted_at',
                'administrator_address', 'updated_at',
            ])
        else:
            record.actor_address = administrator.address
            record.emergency = True
            record.save(update_fields=[
                'status', 'transaction_hash', 'block_number', 'confirmations',
                'encrypted_raw_transaction', 'last_error_code', 'submitted_at',
                'actor_address', 'emergency', 'updated_at',
            ])
    try:
        web3.eth.send_raw_transaction(bytes(signed.raw_transaction))
    except (RequestException, OSError, Web3Exception, ValueError):
        if record is None:
            raise WorkflowUnavailable('Workflow administrator transaction submission is uncertain.')
        record.last_error_code = 'RPC_SUBMISSION_UNCONFIRMED'
        record.save(update_fields=['last_error_code', 'updated_at'])
    if record is not None:
        return refresh_transaction(record, event_name, event_expected)
    try:
        receipt = web3.eth.wait_for_transaction_receipt(
            signed.hash,
            timeout=settings.WORKFLOW_RPC_TIMEOUT,
        )
    except (TimeoutError, TimeExhausted, RequestException, OSError, Web3Exception, ValueError) as error:
        raise WorkflowUnavailable('Workflow administrator transaction is awaiting confirmation.') from error
    if receipt['status'] != 1 or not receipt.get('to') or Web3.to_checksum_address(receipt['to']) != contract.address:
        raise WorkflowUnavailable('Workflow administrator transaction failed.')
    try:
        events = getattr(contract.events, event_name)().process_receipt(receipt)
    except (ValueError, Web3Exception) as error:
        raise WorkflowUnavailable('Workflow administrator event could not be verified.') from error
    if not any(
        all(_event_value_matches(item['args'].get(key), value) for key, value in event_expected.items())
        for item in events
    ):
        raise WorkflowUnavailable('Workflow administrator event did not match the requested action.')
    confirmations = max(0, web3.eth.block_number - receipt['blockNumber'] + 1)
    if confirmations < settings.WORKFLOW_CONFIRMATIONS:
        raise WorkflowUnavailable('Workflow administrator transaction is awaiting confirmations.')
    return transaction_hash, administrator.address


def set_workflow_paused(paused, actor, request=None):
    admin_key = getattr(settings, 'WORKFLOW_ADMIN_PRIVATE_KEY', '')
    if not admin_key:
        raise WorkflowConfigurationError('Workflow administrator signing is not configured.')
    try:
        admin_address = Account.from_key(admin_key).address
    except ValueError as error:
        raise WorkflowConfigurationError('Workflow administrator key is invalid.') from error
    _, contract, _ = _client()
    operation, _ = WorkflowAdminOperation.objects.get_or_create(pk=1)
    if operation.status == WorkflowStatus.PENDING and operation.transaction_hash:
        pending_event = {
            'paused': operation.paused,
            'actor': Web3.to_checksum_address(operation.administrator_address),
        }
        result = refresh_transaction(operation, 'PauseUpdated', pending_event)
        if result.status == WorkflowStatus.PENDING:
            return result.transaction_hash, contract.functions.paused().call(), result.status
        if result.status == WorkflowStatus.CONFIRMED and contract.functions.paused().call() == paused:
            _audit_workflow(
                result,
                AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_PAUSED,
                request=request,
                actor=actor,
                details={'paused': paused, 'administrator_address': admin_address},
            )
            return result.transaction_hash, paused, result.status
    if contract.functions.paused().call() == paused:
        return None, paused, WorkflowStatus.CONFIRMED
    expected_event = {
        'paused': paused,
        'actor': Web3.to_checksum_address(admin_address),
    }
    method = contract.functions.setPaused(paused)
    operation.paused = paused
    result = _admin_transaction(
        method,
        'PauseUpdated',
        expected_event,
        record=operation,
    )
    if result.status == WorkflowStatus.CONFIRMED:
        _audit_workflow(
            result,
            AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_PAUSED,
            request=request,
            actor=actor,
            details={'paused': paused, 'administrator_address': admin_address},
        )
    return result.transaction_hash, paused, result.status


def emergency_revoke_release(release_workflow, actor, request=None):
    if release_workflow.status != WorkflowStatus.CONFIRMED or not release_workflow.release_id:
        raise ValidationError('Only a confirmed beneficiary release can be emergency-revoked.')
    workflow_case = release_workflow.case.blockchain_workflow
    _, contract, _ = _client()
    admin_key = getattr(settings, 'WORKFLOW_ADMIN_PRIVATE_KEY', '')
    if not admin_key:
        raise WorkflowConfigurationError('Workflow administrator signing is not configured.')
    try:
        admin_address = Account.from_key(admin_key).address
    except ValueError as error:
        raise WorkflowConfigurationError('Workflow administrator key is invalid.') from error
    method = contract.functions.emergencyRevokeBeneficiaryRelease(
        _bytes32(workflow_case.case_ref),
        _bytes32(release_workflow.beneficiary_ref),
    )
    revocation, _ = BeneficiaryReleaseRevocation.objects.get_or_create(
        release_workflow=release_workflow,
        defaults={'actor_address': admin_address, 'emergency': True},
    )
    if revocation.status == WorkflowStatus.CONFIRMED:
        _mark_release_revoked(release_workflow)
        return revocation.transaction_hash, revocation.status
    expected_event = {
            'willRef': event_value(release_workflow.case.will.workflow_registration.will_ref),
            'caseRef': event_value(workflow_case.case_ref),
            'beneficiaryRef': event_value(release_workflow.beneficiary_ref),
            'actor': Web3.to_checksum_address(admin_address),
            'emergency': True,
    }
    if revocation.status == WorkflowStatus.PENDING and revocation.transaction_hash:
        result = refresh_transaction(revocation, 'BeneficiaryReleaseRevoked', expected_event)
    else:
        revocation.actor_address = admin_address
        revocation.emergency = True
        result = _admin_transaction(
            method,
            'BeneficiaryReleaseRevoked',
            expected_event,
            record=revocation,
        )
    if result.status == WorkflowStatus.PENDING:
        return result.transaction_hash, result.status
    if result.status != WorkflowStatus.CONFIRMED:
        raise WorkflowUnavailable('Emergency release revocation did not confirm on chain.')
    revocation.status = WorkflowStatus.CONFIRMED
    revocation.actor_address = admin_address
    revocation.emergency = True
    revocation.save(update_fields=[
        'status',
        'actor_address',
        'emergency',
        'updated_at',
    ])
    _mark_release_revoked(release_workflow)
    release = release_workflow.release
    _audit_workflow(
        revocation,
        AuditEvent.EventType.BLOCKCHAIN_RELEASE_REVOKED,
        request=request,
        actor=actor,
        target_user=release.beneficiary.beneficiary_user,
        details={
            'case_id': release.case_id,
            'release_id': release.pk,
            'beneficiary_ref': release_workflow.beneficiary_ref,
            'administrator_address': admin_address,
            'emergency': True,
        },
    )
    return revocation.transaction_hash, revocation.status


def _audit_workflow(record, event_type, *, request=None, actor=None, target_user=None, details=None):
    return log_audit_event(
        event_type,
        request=request,
        actor=actor,
        target_user=target_user,
        details={
            **(details or {}),
            'transaction_hash': getattr(record, 'transaction_hash', ''),
            'workflow_status': getattr(record, 'status', ''),
        },
    )
