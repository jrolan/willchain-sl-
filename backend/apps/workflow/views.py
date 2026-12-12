from django.conf import settings
from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts.models import User
from apps.accounts.permissions import IsActiveAccount, IsAdministrator, IsOwner
from apps.beneficiaries.models import WillBeneficiary
from apps.integrity.models import DocumentIntegrityRecord, WillIntegrityRecord
from apps.verification.models import CaseWitnessConfirmation, VerificationCase
from apps.verification.permissions import CanViewCase, IsAssignedLawyer
from .blockchain import (
    WorkflowConfigurationError,
    WorkflowUnavailable,
    refresh_case_workflow,
    refresh_release_workflow,
    refresh_will_registration,
    refresh_witness_workflow,
    workflow_client,
)
from .models import (
    BeneficiaryReleaseWorkflow,
    BeneficiaryReleaseRevocation,
    CaseWorkflow,
    WorkflowAdminOperation,
    WillWorkflowRegistration,
    WorkflowStatus,
    WitnessWorkflowConfirmation,
)
from .serializers import (
    BeneficiaryReleasePreparationSerializer,
    WorkflowPauseSerializer,
    WorkflowSignatureSubmissionSerializer,
)
from .services import (
    emergency_revoke_release,
    materialize_confirmed_release,
    prepare_release_revocation,
    prepare_beneficiary_releases,
    prepare_case_approval,
    prepare_will_registration,
    prepare_witness_confirmation,
    submit_beneficiary_release,
    submit_case_approval,
    submit_release_revocation,
    submit_will_registration,
    submit_witness_confirmation,
)


def _transaction_data(record):
    return {
        'status': record.status,
        'transaction_hash': record.transaction_hash or None,
        'block_number': record.block_number,
        'confirmations': record.confirmations,
        'last_error_code': record.last_error_code or None,
        'submitted_at': record.submitted_at,
        'confirmed_at': record.confirmed_at,
    }


def _workflow_error(error):
    return Response(
        {'error': {'code': 'WORKFLOW_CHAIN_UNAVAILABLE', 'message': str(error)}},
        status=status.HTTP_503_SERVICE_UNAVAILABLE,
    )


class WillWorkflowRegistrationAPIView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated, IsActiveAccount, IsOwner]

    def get_will(self):
        from apps.wills.models import Will
        will = get_object_or_404(Will.objects.select_related('owner'), pk=self.kwargs['will_pk'])
        self.check_object_permissions(self.request, will)
        return will

    def get(self, request, *args, **kwargs):
        will = self.get_will()
        try:
            registration, typed_approval = prepare_will_registration(will)
            if registration.transaction_hash:
                refresh_will_registration(registration)
            return Response({
                'data': {
                    **_transaction_data(registration),
                    'will_ref': registration.will_ref,
                    'typed_data': typed_approval if registration.status != WorkflowStatus.CONFIRMED else None,
                },
            })
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)

    def post(self, request, *args, **kwargs):
        will = self.get_will()
        serializer = WorkflowSignatureSubmissionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            registration = submit_will_registration(
                will,
                serializer.validated_data['signature'],
                serializer.validated_data['nonce'],
                serializer.validated_data['deadline'],
                request=request,
            )
            response_status = (
                status.HTTP_200_OK
                if registration.status == WorkflowStatus.CONFIRMED
                else status.HTTP_202_ACCEPTED
            )
            return Response({'data': _transaction_data(registration)}, status=response_status)
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)


class CaseWorkflowApprovalAPIView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated, IsActiveAccount, IsAssignedLawyer]
    queryset = VerificationCase.objects.select_related('will', 'assigned_lawyer')

    def get_case(self):
        case = get_object_or_404(self.get_queryset(), pk=self.kwargs['case_pk'])
        self.check_object_permissions(self.request, case)
        return case

    def get(self, request, *args, **kwargs):
        case = self.get_case()
        try:
            workflow_case, typed_approval = prepare_case_approval(case, request.user)
            if workflow_case.transaction_hash:
                refresh_case_workflow(workflow_case)
            return Response({
                'data': {
                    **_transaction_data(workflow_case),
                    'case_ref': workflow_case.case_ref,
                    'witness_count': workflow_case.witness_count,
                    'typed_data': (
                        typed_approval
                        if workflow_case.status != WorkflowStatus.CONFIRMED
                        else None
                    ),
                },
            })
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)

    def post(self, request, *args, **kwargs):
        case = self.get_case()
        serializer = WorkflowSignatureSubmissionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            workflow_case = submit_case_approval(
                case,
                request.user,
                serializer.validated_data['signature'],
                serializer.validated_data['nonce'],
                serializer.validated_data['deadline'],
                request=request,
            )
            response_status = (
                status.HTTP_200_OK
                if workflow_case.status == WorkflowStatus.CONFIRMED
                else status.HTTP_202_ACCEPTED
            )
            return Response({'data': _transaction_data(workflow_case)}, status=response_status)
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)


class WitnessWorkflowConfirmationAPIView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated, IsActiveAccount]

    def get_confirmation(self):
        confirmation = get_object_or_404(
            CaseWitnessConfirmation.objects.select_related('case__will'),
            pk=self.kwargs['confirmation_pk'],
            witness=self.request.user,
            invitation__accepted_user=self.request.user,
            invitation__status='ACCEPTED',
            invitation__role='WITNESS',
        )
        return confirmation

    def get(self, request, *args, **kwargs):
        confirmation = self.get_confirmation()
        try:
            workflow_confirmation, typed_approval = prepare_witness_confirmation(
                confirmation,
                request.user,
            )
            if workflow_confirmation.transaction_hash:
                refresh_witness_workflow(workflow_confirmation)
            return Response({
                'data': {
                    **_transaction_data(workflow_confirmation),
                    'typed_data': (
                        typed_approval
                        if workflow_confirmation.status != WorkflowStatus.CONFIRMED
                        else None
                    ),
                },
            })
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)

    def post(self, request, *args, **kwargs):
        confirmation = self.get_confirmation()
        serializer = WorkflowSignatureSubmissionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        statement = request.data.get('statement', '')
        if not isinstance(statement, str) or len(statement) > 5000:
            return Response(
                {'error': {'code': 'INVALID_STATEMENT', 'message': 'The witness statement is invalid.'}},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            workflow_confirmation = submit_witness_confirmation(
                confirmation,
                request.user,
                serializer.validated_data['signature'],
                serializer.validated_data['nonce'],
                serializer.validated_data['deadline'],
                statement=statement.strip(),
                request=request,
            )
            response_status = (
                status.HTTP_200_OK
                if workflow_confirmation.status == WorkflowStatus.CONFIRMED
                else status.HTTP_202_ACCEPTED
            )
            return Response({
                'data': _transaction_data(workflow_confirmation),
                'message': (
                    'Witness confirmation recorded on chain.'
                    if workflow_confirmation.status == WorkflowStatus.CONFIRMED
                    else 'Witness confirmation transaction submitted and awaiting confirmation.'
                ),
            }, status=response_status)
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)


class CaseBeneficiaryReleasePreparationAPIView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated, IsActiveAccount, IsAssignedLawyer]
    queryset = VerificationCase.objects.select_related('will', 'assigned_lawyer')
    serializer_class = BeneficiaryReleasePreparationSerializer

    def post(self, request, case_pk, *args, **kwargs):
        case = get_object_or_404(self.get_queryset(), pk=case_pk)
        self.check_object_permissions(request, case)
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            prepared = prepare_beneficiary_releases(
                case,
                serializer.validated_data['beneficiary_ids'],
                request.user,
            )
            return Response({
                'data': {
                    'releases': [
                        {
                            'beneficiary_id': workflow.beneficiary_id,
                            'beneficiary_ref': workflow.beneficiary_ref,
                            **_transaction_data(workflow),
                            'typed_data': typed_approval,
                        }
                        for workflow, typed_approval in prepared
                    ],
                },
            })
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)


class CaseBeneficiaryReleaseSubmissionAPIView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated, IsActiveAccount, IsAssignedLawyer]
    queryset = VerificationCase.objects.select_related('will', 'assigned_lawyer')

    def post(self, request, case_pk, beneficiary_pk, *args, **kwargs):
        case = get_object_or_404(self.get_queryset(), pk=case_pk)
        self.check_object_permissions(request, case)
        beneficiary = get_object_or_404(
            WillBeneficiary.objects.filter(will_id=case.will_id),
            pk=beneficiary_pk,
        )
        serializer = WorkflowSignatureSubmissionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            workflow = submit_beneficiary_release(
                case,
                beneficiary.pk,
                request.user,
                serializer.validated_data['signature'],
                serializer.validated_data['nonce'],
                serializer.validated_data['deadline'],
                request=request,
            )
            response_status = (
                status.HTTP_200_OK
                if workflow.status == WorkflowStatus.CONFIRMED
                else status.HTTP_202_ACCEPTED
            )
            return Response({
                'data': {
                    **_transaction_data(workflow),
                    'beneficiary_id': beneficiary.pk,
                    'release_id': workflow.release_id,
                },
            }, status=response_status)
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)


class CaseBeneficiaryReleaseRevocationAPIView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated, IsActiveAccount, IsAssignedLawyer]
    queryset = VerificationCase.objects.select_related('will', 'assigned_lawyer')

    def get_release_workflow(self):
        case = get_object_or_404(self.get_queryset(), pk=self.kwargs['case_pk'])
        self.check_object_permissions(self.request, case)
        return get_object_or_404(
            BeneficiaryReleaseWorkflow.objects.select_related('case__will', 'beneficiary'),
            case=case,
            beneficiary_id=self.kwargs['beneficiary_pk'],
        )

    def get(self, request, *args, **kwargs):
        release_workflow = self.get_release_workflow()
        try:
            revocation, typed_approval = prepare_release_revocation(release_workflow, request.user)
            return Response({
                'data': {
                    **_transaction_data(revocation),
                    'beneficiary_id': release_workflow.beneficiary_id,
                    'typed_data': typed_approval,
                },
            })
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)

    def post(self, request, *args, **kwargs):
        release_workflow = self.get_release_workflow()
        serializer = WorkflowSignatureSubmissionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            revocation = submit_release_revocation(
                release_workflow,
                request.user,
                serializer.validated_data['signature'],
                serializer.validated_data['nonce'],
                serializer.validated_data['deadline'],
                request=request,
            )
            response_status = (
                status.HTTP_200_OK
                if revocation.status == WorkflowStatus.CONFIRMED
                else status.HTTP_202_ACCEPTED
            )
            return Response({'data': _transaction_data(revocation)}, status=response_status)
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)


class CaseWorkflowStatusAPIView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated, IsActiveAccount, CanViewCase]
    queryset = VerificationCase.objects.select_related('will', 'assigned_lawyer')

    def get(self, request, case_pk, *args, **kwargs):
        case = get_object_or_404(self.get_queryset(), pk=case_pk)
        self.check_object_permissions(request, case)
        try:
            workflow_case = CaseWorkflow.objects.filter(case=case).first()
            if workflow_case and workflow_case.transaction_hash:
                refresh_case_workflow(workflow_case)
            confirmations = []
            if workflow_case:
                for confirmation in case.witness_confirmations.select_related('blockchain_workflow').all():
                    try:
                        transaction = confirmation.blockchain_workflow
                    except WitnessWorkflowConfirmation.DoesNotExist:
                        transaction = None
                    if transaction and transaction.transaction_hash:
                        refresh_witness_workflow(transaction)
                    confirmations.append({
                        'confirmation_id': confirmation.pk,
                        'status': confirmation.status,
                        'blockchain_status': transaction.status if transaction else WorkflowStatus.PREPARED,
                        'transaction_hash': transaction.transaction_hash if transaction else None,
                    })
            releases = []
            for release in BeneficiaryReleaseWorkflow.objects.filter(case=case):
                if release.transaction_hash:
                    onchain = refresh_release_workflow(release)
                    if onchain and not release.release_id:
                        materialize_confirmed_release(release, case.assigned_lawyer)
                releases.append({
                    'workflow_id': release.pk,
                    'beneficiary_id': release.beneficiary_id,
                    'status': release.status,
                    'release_id': release.release_id,
                    'transaction_hash': release.transaction_hash or None,
                    'confirmations': release.confirmations,
                })
            if workflow_case is None:
                return Response({'data': {'status': 'NOT_STARTED', 'witnesses': [], 'releases': []}})
            return Response({
                'data': {
                    **_transaction_data(workflow_case),
                    'case_ref': workflow_case.case_ref,
                    'witness_count': workflow_case.witness_count,
                    'frozen_at': workflow_case.witness_set_frozen_at,
                    'witnesses': confirmations,
                    'releases': releases,
                },
            })
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)


class WorkflowAdminPauseAPIView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated, IsActiveAccount, IsAdministrator]
    serializer_class = WorkflowPauseSerializer

    def get(self, request, *args, **kwargs):
        try:
            _, contract, _ = workflow_client()
            return Response({'data': {'paused': contract.functions.paused().call()}})
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        from .services import set_workflow_paused
        try:
            tx_hash, paused, workflow_status = set_workflow_paused(
                serializer.validated_data['paused'],
                actor=request.user,
                request=request,
            )
            response_status = (
                status.HTTP_200_OK
                if workflow_status == WorkflowStatus.CONFIRMED
                else status.HTTP_202_ACCEPTED
            )
            return Response({
                'data': {'paused': paused, 'transaction_hash': tx_hash},
                'message': (
                    'Workflow pause state confirmed on chain.'
                    if workflow_status == WorkflowStatus.CONFIRMED
                    else 'Workflow pause transaction is awaiting confirmation.'
                ),
            }, status=response_status)
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)


class WorkflowAdminReleaseRevocationAPIView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated, IsActiveAccount, IsAdministrator]

    def post(self, request, release_workflow_pk, *args, **kwargs):
        release_workflow = get_object_or_404(
            BeneficiaryReleaseWorkflow.objects.select_related(
                'case__will',
                'beneficiary',
                'release',
            ),
            pk=release_workflow_pk,
        )
        try:
            transaction_hash, workflow_status = emergency_revoke_release(
                release_workflow,
                request.user,
                request=request,
            )
            response_status = (
                status.HTTP_200_OK
                if workflow_status == WorkflowStatus.CONFIRMED
                else status.HTTP_202_ACCEPTED
            )
            return Response({
                'data': {
                    'status': workflow_status,
                    'transaction_hash': transaction_hash,
                },
                'message': (
                    'Beneficiary release emergency revocation confirmed on chain.'
                    if workflow_status == WorkflowStatus.CONFIRMED
                    else 'Emergency revocation submitted and awaiting confirmation.'
                ),
            }, status=response_status)
        except (WorkflowConfigurationError, WorkflowUnavailable) as error:
            return _workflow_error(error)


class AdminBlockchainRecordsAPIView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated, IsActiveAccount, IsAdministrator]

    def get(self, request, *args, **kwargs):
        records = []
        workflow_chain_id = getattr(settings, 'WORKFLOW_CHAIN_ID', None)
        workflow_contract = getattr(settings, 'WORKFLOW_CONTRACT_ADDRESS', '') or None

        def append_record(
            *,
            record_id,
            kind,
            reference,
            will_id,
            status_value,
            transaction_hash,
            block_number,
            confirmations,
            chain_id,
            contract_address,
            last_error_code,
            created_at,
            confirmed_at,
            network=None,
        ):
            records.append({
                'record_id': f'{kind.lower()}-{record_id}',
                'kind': kind,
                'reference': reference,
                'will_id': will_id,
                'status': status_value,
                'network': network,
                'chain_id': chain_id,
                'contract_address': contract_address or None,
                'transaction_hash': transaction_hash or None,
                'block_number': block_number,
                'confirmations': confirmations,
                'last_error_code': last_error_code or None,
                'created_at': created_at,
                'confirmed_at': confirmed_at,
            })

        for row in WillIntegrityRecord.objects.values(
            'id', 'will_id', 'record_reference', 'anchor_status', 'transaction_hash',
            'block_number', 'confirmations', 'chain_id', 'contract_address',
            'last_error_code', 'created_at', 'confirmed_at', 'network',
        ):
            append_record(
                record_id=row['id'], kind='WILL_INTEGRITY', reference=row['record_reference'],
                will_id=row['will_id'], status_value=row['anchor_status'],
                transaction_hash=row['transaction_hash'], block_number=row['block_number'],
                confirmations=row['confirmations'], chain_id=row['chain_id'],
                contract_address=row['contract_address'], last_error_code=row['last_error_code'],
                created_at=row['created_at'], confirmed_at=row['confirmed_at'], network=row['network'],
            )

        for row in DocumentIntegrityRecord.objects.values(
            'id', 'will_record__will_id', 'record_reference', 'anchor_status', 'transaction_hash',
            'block_number', 'confirmations', 'chain_id', 'contract_address',
            'last_error_code', 'created_at', 'confirmed_at', 'network',
        ):
            append_record(
                record_id=row['id'], kind='DOCUMENT_INTEGRITY', reference=row['record_reference'],
                will_id=row['will_record__will_id'], status_value=row['anchor_status'],
                transaction_hash=row['transaction_hash'], block_number=row['block_number'],
                confirmations=row['confirmations'], chain_id=row['chain_id'],
                contract_address=row['contract_address'], last_error_code=row['last_error_code'],
                created_at=row['created_at'], confirmed_at=row['confirmed_at'], network=row['network'],
            )

        for row in WillWorkflowRegistration.objects.values(
            'id', 'will_id', 'will_ref', 'status', 'transaction_hash', 'block_number',
            'confirmations', 'last_error_code', 'created_at', 'confirmed_at',
        ):
            append_record(
                record_id=row['id'], kind='WILL_REGISTRATION', reference=row['will_ref'],
                will_id=row['will_id'], status_value=row['status'],
                transaction_hash=row['transaction_hash'], block_number=row['block_number'],
                confirmations=row['confirmations'], chain_id=workflow_chain_id,
                contract_address=workflow_contract, last_error_code=row['last_error_code'],
                created_at=row['created_at'], confirmed_at=row['confirmed_at'],
            )

        for row in CaseWorkflow.objects.values(
            'id', 'case__will_id', 'case_ref', 'status', 'transaction_hash', 'block_number',
            'confirmations', 'last_error_code', 'created_at', 'confirmed_at',
        ):
            append_record(
                record_id=row['id'], kind='LAWYER_APPROVAL', reference=row['case_ref'],
                will_id=row['case__will_id'], status_value=row['status'],
                transaction_hash=row['transaction_hash'], block_number=row['block_number'],
                confirmations=row['confirmations'], chain_id=workflow_chain_id,
                contract_address=workflow_contract, last_error_code=row['last_error_code'],
                created_at=row['created_at'], confirmed_at=row['confirmed_at'],
            )

        for row in WitnessWorkflowConfirmation.objects.values(
            'id', 'confirmation_id', 'confirmation__case__will_id', 'status',
            'transaction_hash', 'block_number', 'confirmations', 'last_error_code',
            'created_at', 'confirmed_at',
        ):
            append_record(
                record_id=row['id'], kind='WITNESS_CONFIRMATION',
                reference=f"confirmation-{row['confirmation_id']}",
                will_id=row['confirmation__case__will_id'], status_value=row['status'],
                transaction_hash=row['transaction_hash'], block_number=row['block_number'],
                confirmations=row['confirmations'], chain_id=workflow_chain_id,
                contract_address=workflow_contract, last_error_code=row['last_error_code'],
                created_at=row['created_at'], confirmed_at=row['confirmed_at'],
            )

        for row in BeneficiaryReleaseWorkflow.objects.values(
            'id', 'case__will_id', 'beneficiary_ref', 'status', 'transaction_hash',
            'block_number', 'confirmations', 'last_error_code', 'created_at', 'confirmed_at',
        ):
            append_record(
                record_id=row['id'], kind='BENEFICIARY_RELEASE', reference=row['beneficiary_ref'],
                will_id=row['case__will_id'], status_value=row['status'],
                transaction_hash=row['transaction_hash'], block_number=row['block_number'],
                confirmations=row['confirmations'], chain_id=workflow_chain_id,
                contract_address=workflow_contract, last_error_code=row['last_error_code'],
                created_at=row['created_at'], confirmed_at=row['confirmed_at'],
            )

        for row in BeneficiaryReleaseRevocation.objects.values(
            'id', 'release_workflow__case__will_id', 'release_workflow__beneficiary_ref',
            'status', 'transaction_hash', 'block_number', 'confirmations',
            'last_error_code', 'created_at', 'confirmed_at',
        ):
            append_record(
                record_id=row['id'], kind='RELEASE_REVOCATION',
                reference=row['release_workflow__beneficiary_ref'],
                will_id=row['release_workflow__case__will_id'], status_value=row['status'],
                transaction_hash=row['transaction_hash'], block_number=row['block_number'],
                confirmations=row['confirmations'], chain_id=workflow_chain_id,
                contract_address=workflow_contract, last_error_code=row['last_error_code'],
                created_at=row['created_at'], confirmed_at=row['confirmed_at'],
            )

        for row in WorkflowAdminOperation.objects.values(
            'id', 'status', 'transaction_hash', 'block_number', 'confirmations',
            'last_error_code', 'created_at', 'confirmed_at',
        ):
            append_record(
                record_id=row['id'], kind='WORKFLOW_ADMIN_CONTROL',
                reference=f"admin-operation-{row['id']}", will_id=None,
                status_value=row['status'], transaction_hash=row['transaction_hash'],
                block_number=row['block_number'], confirmations=row['confirmations'],
                chain_id=workflow_chain_id, contract_address=workflow_contract,
                last_error_code=row['last_error_code'], created_at=row['created_at'],
                confirmed_at=row['confirmed_at'],
            )

        records.sort(key=lambda record: record['created_at'], reverse=True)
        return Response({'data': {'count': len(records), 'records': records}})
