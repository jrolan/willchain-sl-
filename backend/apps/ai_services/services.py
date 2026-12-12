"""
Business logic services for Module 7: AI Services & Document Intelligence.
"""

from datetime import timedelta
import hmac
import logging
import time

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.accounts.services import log_audit_event
from apps.audit.models import AuditEvent
from apps.documents.storage import PrivateStorageError, private_document_storage
from apps.verification.models import CaseEvidence, VerificationCase

from .config import get_ocr_config
from .exceptions import (
    DocumentIntegrityError,
    UnsupportedDocumentTypeError,
)
from .models import DeathCertificateOCRRecord, OCRProcessingAttempt
from .providers.base import BaseDocumentIntelligenceProvider
from .providers.factory import get_ocr_provider

logger = logging.getLogger(__name__)


def enqueue_death_certificate_ocr(
    evidence: CaseEvidence,
    actor=None,
    request=None,
) -> DeathCertificateOCRRecord:
    """
    Idempotently creates a PENDING DeathCertificateOCRRecord for an evidence item.
    Enforces that evidence is of type DEATH_CERTIFICATE and case is POST_DEATH_VERIFY.
    
    Architectural Guarantee:
    Does NOT modify VerificationCase.status or CaseEvidence.sufficiency_flag.
    """
    if evidence.evidence_type != CaseEvidence.EvidenceType.DEATH_CERTIFICATE:
        raise UnsupportedDocumentTypeError(
            f"Evidence #{evidence.pk} is of type '{evidence.evidence_type}', not DEATH_CERTIFICATE."
        )

    if evidence.case.case_type != VerificationCase.CaseType.POST_DEATH_VERIFY:
        raise UnsupportedDocumentTypeError(
            'Death certificate OCR is only available for POST_DEATH_VERIFY cases.'
        )

    config = get_ocr_config()
    record, created = DeathCertificateOCRRecord.objects.get_or_create(
        evidence=evidence,
        defaults={
            'case': evidence.case,
            'document_sha256': evidence.checksum_sha256,
            'status': DeathCertificateOCRRecord.Status.PENDING,
            'provider': config.provider,
            'model_id': config.model_id,
        },
    )

    if created:
        log_audit_event(
            AuditEvent.EventType.OCR_PROCESSING_QUEUED,
            request=request,
            actor=actor or evidence.uploaded_by,
            target_user=evidence.case.initiator,
            details={
                'ocr_record_id': record.pk,
                'evidence_id': evidence.pk,
                'case_id': evidence.case_id,
                'checksum_sha256': evidence.checksum_sha256,
            },
        )

    return record


def process_death_certificate_ocr_record(
    record: DeathCertificateOCRRecord,
    provider: BaseDocumentIntelligenceProvider = None,
    request=None,
) -> DeathCertificateOCRRecord:
    """
    Processes a queued DeathCertificateOCRRecord:
    1. Verifies stored file SHA-256 against recorded checksum before invoking OCR.
    2. Invokes configured Document Intelligence provider.
    3. Persists extracted entities, confidence scores, and error details.
    4. Records an OCRProcessingAttempt for the execution.
    5. Logs comprehensive audit events without exposing credentials.
    
    Safe & Non-Authoritative:
    - Never mutates Case status.
    - Never approves evidence or sets sufficiency_flag.
    """
    record = DeathCertificateOCRRecord.objects.select_related('evidence', 'case').get(pk=record.pk)
    if (
        record.evidence.evidence_type != CaseEvidence.EvidenceType.DEATH_CERTIFICATE
        or record.case.case_type != VerificationCase.CaseType.POST_DEATH_VERIFY
        or record.case_id != record.evidence.case_id
    ):
        raise UnsupportedDocumentTypeError(
            'OCR processing is only allowed for death-certificate evidence in its post-death case.'
        )

    claimed = _claim_ocr_record(record.pk, request=request)
    if claimed is None:
        return DeathCertificateOCRRecord.objects.get(pk=record.pk)

    record, attempt = claimed
    started = time.perf_counter()
    analysis_result = None
    error_code = ''
    integrity_failure = False

    try:
        current_checksum = private_document_storage.checksum(record.evidence.storage_key)
        if (
            not hmac.compare_digest(current_checksum, record.document_sha256)
            or not hmac.compare_digest(record.document_sha256, record.evidence.checksum_sha256)
        ):
            raise DocumentIntegrityError()

        selected_provider = provider or get_ocr_provider()
        with private_document_storage.open(record.evidence.storage_key) as file_stream:
            analysis_result = selected_provider.analyze_death_certificate(
                file_stream=file_stream,
                media_type=record.evidence.media_type,
                filename=record.evidence.original_filename,
            )
        if not analysis_result.is_successful:
            error_code = analysis_result.error_code or 'ANALYSIS_FAILED'
    except Exception as exc:
        error_code = getattr(exc, 'error_code', 'PROVIDER_ERROR')
        if isinstance(exc, PrivateStorageError):
            error_code = 'DOCUMENT_READ_FAILED'
        integrity_failure = isinstance(exc, DocumentIntegrityError)
        if not getattr(exc, 'error_code', None):
            logger.error(
                'OCR processing failed for record %s (%s).',
                record.pk,
                type(exc).__name__,
            )

    duration = round(time.perf_counter() - started, 3)
    completed_at = timezone.now()
    with transaction.atomic():
        record = DeathCertificateOCRRecord.objects.select_for_update().select_related(
            'evidence', 'case',
        ).get(pk=record.pk)
        attempt = OCRProcessingAttempt.objects.select_for_update().get(pk=attempt.pk)
        if (
            record.status != DeathCertificateOCRRecord.Status.PROCESSING
            or attempt.attempt_number != record.attempt_count
        ):
            return record

        attempt.completed_at = completed_at
        attempt.duration_seconds = duration

        if analysis_result and analysis_result.is_successful:
            record.status = DeathCertificateOCRRecord.Status.COMPLETED
            record.extracted_data = analysis_result.extracted_data.to_dict()
            record.confidence_data = analysis_result.confidence_data.to_dict()
            record.field_results = analysis_result.field_results or _legacy_field_results(
                record.extracted_data,
                record.confidence_data,
            )
            record.raw_metadata = analysis_result.raw_metadata
            record.provider = analysis_result.provider_name or record.provider
            record.model_id = analysis_result.model_id or record.model_id
            record.error_code = ''
            record.error_message = ''
            record.completed_at = completed_at
            record.next_retry_at = None
            attempt.status = record.status
            attempt.error_code = ''
            attempt.error_message = ''
            log_audit_event(
                AuditEvent.EventType.OCR_PROCESSING_COMPLETED,
                request=request,
                actor=record.evidence.uploaded_by,
                target_user=record.case.initiator,
                details={
                    'ocr_record_id': record.pk,
                    'evidence_id': record.evidence_id,
                    'case_id': record.case_id,
                    'attempt': record.attempt_count,
                    'overall_confidence': analysis_result.confidence_data.overall_confidence,
                    'is_high_confidence': analysis_result.confidence_data.is_high_confidence,
                },
            )
        else:
            error_code = _normalize_error_code(error_code or 'ANALYSIS_FAILED')
            safe_message = _safe_error_message(error_code)
            record.status = DeathCertificateOCRRecord.Status.FAILED
            record.error_code = error_code
            record.error_message = safe_message
            record.completed_at = completed_at
            if record.attempt_count < record.max_attempts and _is_retryable_error(error_code):
                record.next_retry_at = timezone.now() + timedelta(
                    seconds=30 * (2 ** (record.attempt_count - 1)),
                )
            else:
                record.next_retry_at = None
            attempt.status = record.status
            attempt.error_code = error_code
            attempt.error_message = safe_message
            if integrity_failure:
                log_audit_event(
                    AuditEvent.EventType.SECURITY_ALERT,
                    request=request,
                    actor=record.evidence.uploaded_by,
                    target_user=record.case.initiator,
                    details={
                        'alert': 'ocr_document_tamper_detected',
                        'ocr_record_id': record.pk,
                        'evidence_id': record.evidence_id,
                        'error_code': error_code,
                    },
                )
            log_audit_event(
                AuditEvent.EventType.OCR_PROCESSING_FAILED,
                request=request,
                actor=record.evidence.uploaded_by,
                target_user=record.case.initiator,
                details={
                    'ocr_record_id': record.pk,
                    'evidence_id': record.evidence_id,
                    'error_code': error_code,
                    'attempt': record.attempt_count,
                },
            )

        record.save()
        attempt.save(update_fields=[
            'status', 'completed_at', 'duration_seconds', 'error_code', 'error_message',
        ])

    return record


def _claim_ocr_record(record_id, request=None):
    with transaction.atomic():
        record = DeathCertificateOCRRecord.objects.select_for_update().select_related(
            'evidence', 'case',
        ).get(pk=record_id)
        now = timezone.now()
        retry_due = (
            record.status == DeathCertificateOCRRecord.Status.FAILED
            and record.attempt_count < record.max_attempts
            and record.next_retry_at is not None
            and record.next_retry_at <= now
        )
        if record.status != DeathCertificateOCRRecord.Status.PENDING and not retry_due:
            return None

        record.attempt_count += 1
        record.status = DeathCertificateOCRRecord.Status.PROCESSING
        record.started_at = now
        record.completed_at = None
        record.next_retry_at = None
        record.error_code = ''
        record.error_message = ''
        record.save(update_fields=[
            'attempt_count', 'status', 'started_at', 'completed_at', 'next_retry_at',
            'error_code', 'error_message', 'updated_at',
        ])
        attempt = OCRProcessingAttempt.objects.create(
            record=record,
            attempt_number=record.attempt_count,
            status=DeathCertificateOCRRecord.Status.PROCESSING,
            started_at=now,
        )
        log_audit_event(
            AuditEvent.EventType.OCR_PROCESSING_STARTED,
            request=request,
            actor=record.evidence.uploaded_by,
            target_user=record.case.initiator,
            details={
                'ocr_record_id': record.pk,
                'evidence_id': record.evidence_id,
                'case_id': record.case_id,
                'attempt': record.attempt_count,
            },
        )
        return record, attempt


def _normalize_error_code(error_code):
    normalized = str(error_code or 'PROVIDER_ERROR').upper()
    if not normalized.replace('_', '').isalnum():
        return 'PROVIDER_ERROR'
    return normalized[:64]


def _safe_error_message(error_code):
    messages = {
        'CHECKSUM_MISMATCH': 'Stored evidence failed its SHA-256 integrity check.',
        'DOCUMENT_READ_FAILED': 'Stored evidence could not be read from private storage.',
        'OCR_DISABLED': 'OCR processing is disabled until a provider is configured.',
        'UNCONFIGURED_PROVIDER': 'The configured OCR provider is not ready to process documents.',
        'MISSING_ENDPOINT': 'The Azure Document Intelligence endpoint is not configured.',
        'MISSING_API_KEY': 'The Azure Document Intelligence key is not configured.',
        'UNREADABLE_IMAGE': 'The document could not be read. A clearer copy may be required.',
    }
    return messages.get(
        error_code,
        'OCR processing failed. An administrator should review the service configuration.',
    )


def _legacy_field_results(extracted_data, confidence_data):
    scores = confidence_data.get('field_confidences', {})
    low_confidence = set(confidence_data.get('low_confidence_fields', []))
    return {
        field: {
            'value': value,
            'confidence': scores.get(field),
            'status': (
                'unavailable' if value is None
                else 'low_confidence' if field in low_confidence
                else 'extracted' if field in scores
                else 'confidence_unavailable'
            ),
            'source': None,
        }
        for field, value in extracted_data.items()
    }


def _is_retryable_error(error_code):
    if error_code in {
        'CHECKSUM_MISMATCH',
        'DOCUMENT_READ_FAILED',
        'OCR_DISABLED',
        'UNCONFIGURED_PROVIDER',
        'UNTRUSTED_OPERATION_URL',
        'AZURE_AUTHENTICATION_ERROR',
        'AZURE_MODEL_NOT_FOUND',
        'INVALID_DOCUMENT',
        'UNSUPPORTED_DOCUMENT',
        'CORRUPTED_DOCUMENT',
        'IMAGE_TOO_LARGE',
        'DOCUMENT_TOO_LARGE',
        'PDF_PAGE_LIMIT',
        'EMPTY_DOCUMENT',
        'LOCAL_OCR_NOT_CONFIGURED',
        'LOCAL_TESSERACT_NOT_FOUND',
        'LOCAL_TESSERACT_FAILED',
        'LOCAL_PADDLE_INITIALIZATION_FAILED',
    }:
        return False
    return not error_code.startswith(('INVALID_', 'MISSING_', 'INSECURE_'))


def recover_stale_ocr_processing(stale_before=None) -> int:
    """Mark abandoned worker attempts failed so due jobs can be retried safely."""
    now = timezone.now()
    if stale_before is None:
        stale_after_seconds = max(120, get_ocr_config().timeout * 2)
        stale_before = now - timedelta(seconds=stale_after_seconds)

    recovered = 0
    with transaction.atomic():
        records = (
            DeathCertificateOCRRecord.objects.select_for_update(skip_locked=True)
            .select_related('evidence', 'case')
            .filter(
                status=DeathCertificateOCRRecord.Status.PROCESSING,
                started_at__lt=stale_before,
            )
            .order_by('started_at')
        )
        for record in records:
            attempt = OCRProcessingAttempt.objects.select_for_update().filter(
                record=record,
                attempt_number=record.attempt_count,
                status=DeathCertificateOCRRecord.Status.PROCESSING,
            ).first()
            if not attempt:
                continue

            safe_message = 'OCR processing was interrupted before completion.'
            record.status = DeathCertificateOCRRecord.Status.FAILED
            record.error_code = 'WORKER_INTERRUPTED'
            record.error_message = safe_message
            record.completed_at = now
            record.next_retry_at = (
                now if record.attempt_count < record.max_attempts else None
            )
            record.save(update_fields=[
                'status', 'error_code', 'error_message', 'completed_at',
                'next_retry_at', 'updated_at',
            ])
            attempt.status = record.status
            attempt.completed_at = now
            attempt.error_code = record.error_code
            attempt.error_message = safe_message
            attempt.save(update_fields=[
                'status', 'completed_at', 'error_code', 'error_message',
            ])
            log_audit_event(
                AuditEvent.EventType.OCR_PROCESSING_FAILED,
                actor=record.evidence.uploaded_by,
                target_user=record.case.initiator,
                details={
                    'ocr_record_id': record.pk,
                    'evidence_id': record.evidence_id,
                    'error_code': record.error_code,
                    'attempt': record.attempt_count,
                },
            )
            recovered += 1
    return recovered


@transaction.atomic
def retry_death_certificate_ocr(
    record: DeathCertificateOCRRecord,
    actor,
    request=None,
) -> DeathCertificateOCRRecord:
    """
    Re-queues a failed or completed OCR record for re-analysis.
    Accessible to assigned lawyer or administrator only.
    """
    record = DeathCertificateOCRRecord.objects.select_for_update().get(pk=record.pk)
    if record.status == DeathCertificateOCRRecord.Status.PROCESSING:
        raise ValidationError('Cannot retry a record that is currently processing.')
    if record.status == DeathCertificateOCRRecord.Status.PENDING:
        return record

    # Ensure max_attempts allows this retry to execute
    if record.attempt_count >= record.max_attempts:
        record.max_attempts = record.attempt_count + 3

    record.status = DeathCertificateOCRRecord.Status.PENDING
    record.error_code = ''
    record.error_message = ''
    record.extracted_data = {}
    record.confidence_data = {}
    record.field_results = {}
    record.raw_metadata = {}
    record.started_at = None
    record.completed_at = None
    record.next_retry_at = timezone.now()
    record.save(update_fields=[
        'status', 'error_code', 'error_message', 'extracted_data', 'confidence_data',
        'field_results',
        'raw_metadata', 'started_at', 'completed_at', 'next_retry_at', 'max_attempts',
        'updated_at',
    ])

    log_audit_event(
        AuditEvent.EventType.OCR_PROCESSING_RETRY_REQUESTED,
        request=request,
        actor=actor,
        target_user=record.case.initiator,
        details={
            'ocr_record_id': record.pk,
            'evidence_id': record.evidence_id,
            'case_id': record.case_id,
        },
    )
    return record


def get_death_certificate_ocr_for_evidence(evidence: CaseEvidence) -> DeathCertificateOCRRecord:
    """Returns the OCR record attached to an evidence item, or None."""
    try:
        return evidence.ocr_record
    except (DeathCertificateOCRRecord.DoesNotExist, AttributeError):
        return None
