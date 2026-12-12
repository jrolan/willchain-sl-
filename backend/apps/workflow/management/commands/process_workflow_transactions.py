import time

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.verification.models import CaseWitnessConfirmation
from apps.workflow.blockchain import (
    WorkflowConfigurationError,
    WorkflowUnavailable,
    refresh_case_workflow,
    refresh_release_workflow,
    refresh_transaction,
    refresh_will_registration,
    refresh_witness_workflow,
)
from apps.workflow.models import (
    BeneficiaryReleaseWorkflow,
    BeneficiaryReleaseRevocation,
    CaseWorkflow,
    WillWorkflowRegistration,
    WorkflowStatus,
    WorkflowAdminOperation,
    WitnessWorkflowConfirmation,
)
from apps.audit.models import AuditEvent
from apps.workflow.services import (
    _audit_workflow,
    _mark_release_revoked,
    _revocation_event,
    materialize_confirmed_release,
)


class Command(BaseCommand):
    help = 'Confirm and retry pending WillWorkflowRegistry transactions.'

    def add_arguments(self, parser):
        parser.add_argument('--loop', action='store_true', help='Continue polling pending workflow transactions.')
        parser.add_argument('--interval', type=int, default=10, help='Polling interval in seconds with --loop.')

    def handle(self, *args, **options):
        interval = options['interval']
        if options['loop'] and interval < 1:
            raise CommandError('--interval must be at least one second.')
        while True:
            self.process_pending()
            if not options['loop']:
                break
            time.sleep(interval)

    def process_pending(self):
        work_items = (
            (WillWorkflowRegistration, refresh_will_registration),
            (CaseWorkflow, refresh_case_workflow),
            (WitnessWorkflowConfirmation, refresh_witness_workflow),
            (BeneficiaryReleaseWorkflow, refresh_release_workflow),
            (BeneficiaryReleaseRevocation, self.refresh_revocation),
            (WorkflowAdminOperation, self.refresh_admin_operation),
        )
        for model, refresh in work_items:
            records = model.objects.filter(
                status=WorkflowStatus.PENDING,
                transaction_hash__gt='',
            ).order_by('submitted_at')
            for record in records:
                try:
                    old_status = record.status
                    result = refresh(record)
                    if (
                        isinstance(result, bool)
                        and result
                        and isinstance(record, BeneficiaryReleaseWorkflow)
                    ):
                        materialize_confirmed_release(record, record.case.assigned_lawyer)
                    if (
                        isinstance(record, WitnessWorkflowConfirmation)
                        and record.status == WorkflowStatus.CONFIRMED
                        and record.confirmation.status == CaseWitnessConfirmation.Status.PENDING
                    ):
                        confirmation = record.confirmation
                        confirmation.status = CaseWitnessConfirmation.Status.CONFIRMED
                        confirmation.responded_at = timezone.now()
                        confirmation.statement = record.statement
                        confirmation.save(update_fields=['status', 'responded_at', 'statement'])
                    if record.status != old_status:
                        event_type = (
                            AuditEvent.EventType.BLOCKCHAIN_RELEASE_REVOKED
                            if isinstance(record, BeneficiaryReleaseRevocation)
                            and record.status == WorkflowStatus.CONFIRMED
                            else AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_PAUSED
                            if isinstance(record, WorkflowAdminOperation)
                            and record.status == WorkflowStatus.CONFIRMED
                            else AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_FAILED
                            if record.status == WorkflowStatus.FAILED
                            else AuditEvent.EventType.BLOCKCHAIN_WORKFLOW_CONFIRMED
                        )
                        _audit_workflow(
                            record,
                            event_type,
                            actor=self._record_actor(record),
                            details={
                                'action': model._meta.model_name.upper(),
                                'record_id': record.pk,
                            },
                        )
                        self.stdout.write(
                            f'{model._meta.model_name} {record.pk}: {record.status} '
                            f'{record.last_error_code}'.rstrip()
                        )
                except (WorkflowConfigurationError, WorkflowUnavailable) as error:
                    self.stderr.write(
                        f'{model._meta.model_name} {record.pk}: {type(error).__name__}'
                    )

    def refresh_revocation(self, revocation):
        release_workflow = revocation.release_workflow
        result = refresh_transaction(
            revocation,
            'BeneficiaryReleaseRevoked',
            _revocation_event(
                release_workflow,
                revocation.actor_address,
                emergency=revocation.emergency,
            ),
        )
        if result.status == WorkflowStatus.CONFIRMED:
            _mark_release_revoked(release_workflow)
        return result

    @staticmethod
    def refresh_admin_operation(operation):
        from web3 import Web3

        return refresh_transaction(
            operation,
            'PauseUpdated',
            {
                'paused': operation.paused,
                'actor': Web3.to_checksum_address(operation.administrator_address),
            },
        )

    @staticmethod
    def _record_actor(record):
        if isinstance(record, WillWorkflowRegistration):
            return record.will.owner
        if isinstance(record, CaseWorkflow):
            return record.case.assigned_lawyer
        if isinstance(record, WitnessWorkflowConfirmation):
            return record.confirmation.witness
        if isinstance(record, BeneficiaryReleaseWorkflow):
            return record.case.assigned_lawyer
        return None
