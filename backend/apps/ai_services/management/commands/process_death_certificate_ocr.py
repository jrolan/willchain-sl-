"""
Management command to process queued death certificate OCR jobs.
Follows the established WillChain worker architecture (similar to process_integrity_anchors).
"""

import time

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q
from django.utils import timezone

from apps.ai_services.config import get_ocr_config, validate_ocr_configuration
from apps.ai_services.exceptions import OCRConfigurationError
from apps.ai_services.models import DeathCertificateOCRRecord
from apps.ai_services.providers.factory import get_ocr_provider
from apps.ai_services.services import (
    process_death_certificate_ocr_record,
    recover_stale_ocr_processing,
)


class Command(BaseCommand):
    help = 'Process queued death certificate OCR jobs using Document Intelligence.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--loop',
            action='store_true',
            help='Run continuously in a polling loop.',
        )
        parser.add_argument(
            '--interval',
            type=int,
            default=10,
            help='Polling interval in seconds when running in --loop mode (default: 10).',
        )
        parser.add_argument(
            '--batch-size',
            type=int,
            default=10,
            help='Maximum number of jobs to process per iteration (default: 10).',
        )
        parser.add_argument(
            '--evidence-id',
            type=int,
            help='Process a single specific evidence item ID.',
        )
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Inspect pending jobs without executing processing.',
        )

    def handle(self, *args, **options):
        interval = options['interval']
        batch_size = options['batch_size']
        evidence_id = options.get('evidence_id')
        dry_run = options['dry_run']
        loop = options['loop']

        if loop and interval < 1:
            raise CommandError('--interval must be at least 1 second.')
        if batch_size < 1:
            raise CommandError('--batch-size must be at least 1.')
        try:
            validate_ocr_configuration(get_ocr_config())
        except OCRConfigurationError as exc:
            raise CommandError(
                f'OCR worker configuration is invalid ({exc.error_code}); '
                'check the backend AI_OCR_PROVIDER, AZURE_DOCUMENT_INTELLIGENCE_*, and LOCAL_OCR_* settings.'
            ) from None

        self.stdout.write(self.style.SUCCESS('Starting Death Certificate OCR worker...'))
        provider = None

        while True:
            now = timezone.now()
            if not dry_run:
                recovered = recover_stale_ocr_processing()
                if recovered:
                    self.stdout.write(f'Recovered {recovered} interrupted OCR attempt(s).')
            query = DeathCertificateOCRRecord.objects.select_related('evidence', 'case')

            if evidence_id:
                query = query.filter(evidence_id=evidence_id)
            else:
                query = query.filter(
                    Q(status=DeathCertificateOCRRecord.Status.PENDING)
                    | Q(
                        status=DeathCertificateOCRRecord.Status.FAILED,
                        attempt_count__lt=models_max_attempts(),
                        next_retry_at__lte=now,
                    )
                )

            records = list(query.order_by('created_at')[:batch_size])

            if records:
                self.stdout.write(f"Found {len(records)} pending OCR job(s).")
                if not dry_run and provider is None:
                    config = get_ocr_config()
                    if config.provider != 'disabled':
                        try:
                            provider = get_ocr_provider(config=config)
                        except OCRConfigurationError as exc:
                            raise CommandError(
                                f'OCR provider could not be initialized ({exc.error_code}); '
                                'check the backend OCR provider configuration.'
                            ) from None
                        if config.is_local and not provider.is_configured():
                            raise CommandError(
                                'Local OCR dependencies or configured model files are unavailable; '
                                'check the backend LOCAL_OCR_* settings and optional Python packages.'
                            )
                for record in records:
                    if dry_run:
                        self.stdout.write(
                            f"[DRY RUN] Would process OCRRecord #{record.pk} "
                            f"(evidence #{record.evidence_id}, case #{record.case_id}, status={record.status})"
                        )
                        continue

                    self.stdout.write(
                        f"Processing OCRRecord #{record.pk} "
                        f"(evidence #{record.evidence_id}, case #{record.case_id})..."
                    )
                    try:
                        updated = process_death_certificate_ocr_record(record, provider=provider)
                        if updated.status == DeathCertificateOCRRecord.Status.COMPLETED:
                            self.stdout.write(
                                self.style.SUCCESS(
                                    f"  -> SUCCESS: OCRRecord #{record.pk} completed."
                                )
                            )
                        elif updated.status == DeathCertificateOCRRecord.Status.PROCESSING:
                            self.stdout.write(
                                f"  -> SKIPPED: OCRRecord #{record.pk} is already being processed."
                            )
                        else:
                            self.stdout.write(
                                self.style.WARNING(
                                    f"  -> FAILED: OCRRecord #{record.pk} failed "
                                    f"({updated.error_code})."
                                )
                            )
                    except Exception as exc:
                        self.stdout.write(
                            self.style.ERROR(
                                f"  -> ERROR: OCRRecord #{record.pk} raised "
                                f"{type(exc).__name__}; it will be recovered by a later worker pass."
                            )
                        )
            elif evidence_id:
                self.stdout.write(self.style.WARNING(f"No pending OCR record found for evidence ID {evidence_id}."))

            if not loop:
                break

            time.sleep(interval)


def models_max_attempts():
    """Helper to query F() or standard 3 attempts."""
    from django.db.models import F
    return F('max_attempts')
