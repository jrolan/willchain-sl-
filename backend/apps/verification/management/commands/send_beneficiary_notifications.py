from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Q
from django.utils import timezone

from apps.verification.models import (
    BeneficiaryNotificationOutbox,
    VerificationStatusNotificationOutbox,
    WitnessConfirmationNotificationOutbox,
)
from apps.verification.services import (
    dispatch_beneficiary_notification,
    dispatch_verification_status_notification,
    dispatch_witness_confirmation_notification,
)


class Command(BaseCommand):
    help = 'Send pending beneficiary release and verification status notifications, retrying eligible failures.'

    def handle(self, *args, **options):
        now = timezone.now()
        eligible = BeneficiaryNotificationOutbox.objects.filter(
            Q(
                status__in=[
                    BeneficiaryNotificationOutbox.Status.PENDING,
                    BeneficiaryNotificationOutbox.Status.FAILED,
                ],
                available_at__lte=now,
            )
            | Q(
                status=BeneficiaryNotificationOutbox.Status.PROCESSING,
                updated_at__lt=now - timedelta(minutes=10),
            )
        ).order_by('created_at').values_list('pk', flat=True)[:100]

        attempted = delivered = 0
        for outbox_id in eligible:
            attempted += 1
            if dispatch_beneficiary_notification(outbox_id):
                delivered += 1
        status_updates = VerificationStatusNotificationOutbox.objects.filter(
            Q(
                status__in=[
                    VerificationStatusNotificationOutbox.Status.PENDING,
                    VerificationStatusNotificationOutbox.Status.FAILED,
                ],
                available_at__lte=now,
            )
            | Q(
                status=VerificationStatusNotificationOutbox.Status.PROCESSING,
                updated_at__lt=now - timedelta(minutes=10),
            )
        ).order_by('created_at').values_list('pk', flat=True)[:100]

        for outbox_id in status_updates:
            attempted += 1
            if dispatch_verification_status_notification(outbox_id):
                delivered += 1

        witness_updates = WitnessConfirmationNotificationOutbox.objects.filter(
            Q(
                status__in=[
                    WitnessConfirmationNotificationOutbox.Status.PENDING,
                    WitnessConfirmationNotificationOutbox.Status.FAILED,
                ],
                available_at__lte=now,
            )
            | Q(
                status=WitnessConfirmationNotificationOutbox.Status.PROCESSING,
                updated_at__lt=now - timedelta(minutes=10),
            )
        ).order_by('created_at').values_list('pk', flat=True)[:100]

        for outbox_id in witness_updates:
            attempted += 1
            if dispatch_witness_confirmation_notification(outbox_id):
                delivered += 1
        self.stdout.write(f'Attempted {attempted} notification(s); delivered {delivered}.')