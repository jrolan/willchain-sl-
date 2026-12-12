from types import SimpleNamespace
from unittest.mock import Mock, patch

from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from rest_framework import status as http_status
from rest_framework.exceptions import ValidationError
from rest_framework.test import APITestCase
from web3 import Web3

from apps.accounts.models import User
from apps.integrity.models import AnchorStatus, WillIntegrityRecord
from apps.verification.models import VerificationCase
from apps.wills.models import Will

from . import blockchain, services
from .models import WillWorkflowRegistration, WorkflowStatus


class WillRegistrationAnchorTests(SimpleTestCase):
    @override_settings(
        INTEGRITY_CHAIN_ID=31337,
        INTEGRITY_CONTRACT_ADDRESS='0x0000000000000000000000000000000000000001',
    )
    def test_registration_rejects_an_unconfirmed_integrity_anchor(self):
        integrity = SimpleNamespace(
            anchor_status='QUEUED',
            chain_id=31337,
            contract_address='0x0000000000000000000000000000000000000001',
        )

        with (
            patch('apps.workflow.services.WillIntegrityRecord.objects.filter') as records,
            patch('apps.workflow.services.verify_anchor') as verify_anchor,
        ):
            records.return_value.first.return_value = integrity
            with self.assertRaises(ValidationError):
                services.prepare_will_registration(object())

        verify_anchor.assert_not_called()

    @override_settings(
        INTEGRITY_CHAIN_ID=31337,
        INTEGRITY_CONTRACT_ADDRESS='0x0000000000000000000000000000000000000001',
    )
    def test_registration_rejects_a_commitment_missing_from_the_integrity_registry(self):
        integrity = SimpleNamespace(
            anchor_status='CONFIRMED',
            chain_id=31337,
            contract_address='0x0000000000000000000000000000000000000001',
        )

        with (
            patch('apps.workflow.services.WillIntegrityRecord.objects.filter') as records,
            patch('apps.workflow.services.verify_anchor', return_value=False),
        ):
            records.return_value.first.return_value = integrity
            with self.assertRaises(ValidationError):
                services.prepare_will_registration(object())


class WorkflowApprovalPreparationTests(SimpleTestCase):
    def test_case_approval_uses_solidity_packed_witness_set_hash(self):
        addresses = [
            Web3.to_checksum_address('0x0000000000000000000000000000000000000001'),
            Web3.to_checksum_address('0x0000000000000000000000000000000000000002'),
        ]
        workflow_case = SimpleNamespace(
            status=WorkflowStatus.PREPARED,
            transaction_hash='',
            case_ref='22' * 32,
            witness_set_hash='',
            witness_count=0,
            lawyer_address='',
            save=Mock(),
        )
        lawyer_wallet = SimpleNamespace(
            address=Web3.to_checksum_address('0x0000000000000000000000000000000000000003'),
        )
        witness_wallets = [
            (object(), SimpleNamespace(address=address))
            for address in addresses
        ]
        case = SimpleNamespace(
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            status=VerificationCase.Status.APPROVED,
            will_id=1,
            will=object(),
        )
        typed_data_result = {}

        with (
            patch('apps.workflow.services.is_assigned_lawyer', return_value=True),
            patch('apps.workflow.services._active_registration', return_value=SimpleNamespace(will_ref='11' * 32)),
            patch(
                'apps.workflow.services._case_addresses',
                return_value=(workflow_case, [], lawyer_wallet, witness_wallets, addresses),
            ),
            patch(
                'apps.workflow.services.WitnessWorkflowConfirmation.objects.get_or_create',
                return_value=(SimpleNamespace(witness_address='', save=Mock()), True),
            ),
            patch('apps.workflow.services._ensure_contract_role'),
            patch('apps.workflow.services.action_nonce', return_value=7),
            patch('apps.workflow.services._deadline', return_value=2_000_000_000),
            patch(
                'apps.workflow.services.typed_data',
                side_effect=lambda primary_type, fields, message: typed_data_result.update(
                    {'primary_type': primary_type, 'message': message}
                ) or typed_data_result,
            ),
        ):
            result_case, approval = services.prepare_case_approval(case, object())

        expected_hash = 'e90b7bceb6e7df5418fb78d8ee546e97c83a08bbccc01a0644d599ccd2a7c2e0'
        self.assertEqual(services._witness_set_hash(addresses), expected_hash)
        self.assertEqual(result_case.witness_set_hash, expected_hash)
        self.assertEqual(approval['message']['witnessSetHash'], f'0x{expected_hash}')
        self.assertEqual(approval['message']['witnessCount'], 2)
        self.assertEqual(typed_data_result['primary_type'], 'CaseApproval')


class WorkflowTransactionLifecycleTests(SimpleTestCase):
    @override_settings(WORKFLOW_CHAIN_ID=31337, WORKFLOW_RELAYER_PRIVATE_KEY='0x' + '11' * 32)
    def test_rpc_submission_failure_remains_pending_and_preserves_retry_payload(self):
        relayer = Mock(address='0x0000000000000000000000000000000000000001')
        relayer.sign_transaction.return_value = SimpleNamespace(
            raw_transaction=b'raw-transaction',
            hash=bytes.fromhex('ab' * 32),
        )
        eth = SimpleNamespace(
            get_transaction_count=Mock(return_value=4),
            gas_price=10,
            estimate_gas=Mock(return_value=21000),
            send_raw_transaction=Mock(side_effect=OSError('RPC unavailable')),
        )
        web3 = SimpleNamespace(eth=eth)
        contract = Mock()
        contract_method = Mock()
        contract_method.build_transaction.return_value = {'to': '0x0000000000000000000000000000000000000002'}
        model = SimpleNamespace(
            status=WorkflowStatus.PREPARED,
            transaction_hash='',
            block_number=None,
            confirmations=0,
            encrypted_raw_transaction='',
            last_error_code='',
            submitted_at=None,
            save=Mock(),
        )

        with (
            patch('apps.workflow.blockchain._client', return_value=(web3, contract, relayer)),
            patch('apps.workflow.blockchain.encrypt_transaction', return_value='encrypted-payload'),
            patch('apps.workflow.blockchain.refresh_transaction', return_value=model),
        ):
            result = blockchain.submit_transaction(model, contract_method, 'CaseApproved', {'caseRef': '0x' + '22' * 32})

        self.assertIs(result, model)
        self.assertEqual(model.status, WorkflowStatus.PENDING)
        self.assertEqual(model.last_error_code, 'RPC_SUBMISSION_UNCONFIRMED')
        self.assertEqual(model.encrypted_raw_transaction, 'encrypted-payload')
        self.assertTrue(model.transaction_hash)

    @override_settings(WORKFLOW_CONFIRMATIONS=2)
    def test_matching_confirmed_receipt_marks_transaction_confirmed(self):
        contract_address = Web3.to_checksum_address('0x0000000000000000000000000000000000000002')
        eth = SimpleNamespace(
            get_transaction_receipt=Mock(return_value={
                'status': 1,
                'to': contract_address,
                'blockNumber': 10,
            }),
            block_number=11,
        )
        web3 = SimpleNamespace(eth=eth)
        contract = Mock(address=contract_address)
        event = Mock()
        event.process_receipt.return_value = [{'args': {'caseRef': bytes.fromhex('22' * 32)}}]
        contract.events.CaseApproved.return_value = event
        model = SimpleNamespace(
            transaction_hash='0x' + 'ab' * 32,
            encrypted_raw_transaction='encrypted-payload',
            block_number=None,
            confirmations=0,
            status=WorkflowStatus.PENDING,
            last_error_code='',
            confirmed_at=None,
            save=Mock(),
        )

        with patch('apps.workflow.blockchain._client', return_value=(web3, contract, None)):
            result = blockchain.refresh_transaction(
                model,
                'CaseApproved',
                {'caseRef': bytes.fromhex('22' * 32)},
            )

        self.assertIs(result, model)
        self.assertEqual(model.status, WorkflowStatus.CONFIRMED)
        self.assertEqual(model.confirmations, 2)
        self.assertEqual(model.block_number, 10)
        self.assertEqual(model.encrypted_raw_transaction, '')


class WorkflowSignerRevocationTests(SimpleTestCase):
    @override_settings(
        WORKFLOW_CHAIN_ID=31337,
        WORKFLOW_CONFIRMATIONS=2,
        WORKFLOW_ADMIN_PRIVATE_KEY='0x' + '11' * 32,
    )
    def test_wallet_revocation_requires_a_confirmed_matching_contract_event(self):
        signer_address = Web3.to_checksum_address('0x0000000000000000000000000000000000000003')
        administrator = Mock(address='0x0000000000000000000000000000000000000001')
        administrator.sign_transaction.return_value = SimpleNamespace(raw_transaction=b'raw')
        eth = SimpleNamespace(
            get_transaction_count=Mock(return_value=4),
            gas_price=10,
            estimate_gas=Mock(return_value=21000),
            send_raw_transaction=Mock(return_value=b'tx-hash'),
            wait_for_transaction_receipt=Mock(return_value={'status': 1, 'blockNumber': 10}),
            block_number=11,
        )
        contract = Mock()
        contract.functions.revokedSigners.return_value.call.return_value = False
        contract.functions.setSignerRevoked.return_value.build_transaction.return_value = {}
        contract.events.SignerRevocationUpdated.return_value.process_receipt.return_value = [{
            'args': {'signer': signer_address, 'revoked': True},
        }]

        with patch(
            'apps.workflow.blockchain._client',
            return_value=(SimpleNamespace(eth=eth), contract, administrator),
        ):
            blockchain.revoke_signer(signer_address)

        contract.functions.setSignerRevoked.assert_called_once_with(signer_address, True)


class AdminBlockchainRecordsApiTests(APITestCase):
    def setUp(self):
        admin = User.objects.create_user(
            email='blockchain-admin@example.com',
            first_name='Admin',
            last_name='User',
            password='Strong-password-123!',
            role=User.Role.ADMINISTRATOR,
            account_status=User.AccountStatus.ACTIVE,
        )
        owner = User.objects.create_user(
            email='blockchain-owner@example.com',
            first_name='Will',
            last_name='Owner',
            password='Strong-password-123!',
            role=User.Role.OWNER,
            account_status=User.AccountStatus.ACTIVE,
        )
        will = Will.objects.create(
            owner=owner,
            title='Private will title',
            content={'private_detail': 'Secret will content'},
        )
        WillIntegrityRecord.objects.create(
            will=will,
            record_reference='a' * 64,
            finalized_version=1,
            content_digest='b' * 64,
            commitment='c' * 64,
            encrypted_salt='encrypted salt',
            encrypted_snapshot='encrypted snapshot',
            network='hardhat-local',
            chain_id=31337,
            contract_address='0x0000000000000000000000000000000000000001',
            anchor_status=AnchorStatus.CONFIRMED,
            transaction_hash='0x' + 'd' * 64,
            block_number=1,
            confirmations=1,
        )
        WillWorkflowRegistration.objects.create(
            will=will,
            will_ref='e' * 64,
            integrity_commitment='c' * 64,
            finalized_version=1,
            status=WorkflowStatus.CONFIRMED,
            transaction_hash='0x' + 'f' * 64,
            block_number=2,
            confirmations=1,
        )
        self.admin = admin
        self.owner = owner

    def test_admin_can_view_record_metadata_without_private_will_data(self):
        self.client.force_authenticate(self.admin)

        response = self.client.get(reverse('workflow:admin-blockchain-records'))

        self.assertEqual(response.status_code, http_status.HTTP_200_OK)
        records = response.data['data']['records']
        self.assertEqual(response.data['data']['count'], 2)
        self.assertEqual({record['kind'] for record in records}, {'WILL_INTEGRITY', 'WILL_REGISTRATION'})
        serialized = str(response.data)
        self.assertNotIn('Private will title', serialized)
        self.assertNotIn('Secret will content', serialized)
        self.assertNotIn('encrypted_snapshot', serialized)
        self.assertNotIn('encrypted_raw_transaction', serialized)

    def test_non_admin_cannot_view_blockchain_records(self):
        self.client.force_authenticate(self.owner)

        response = self.client.get(reverse('workflow:admin-blockchain-records'))

        self.assertEqual(response.status_code, http_status.HTTP_403_FORBIDDEN)
