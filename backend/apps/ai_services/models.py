"""
Database models for Module 7: AI Services & Document Intelligence.
Persists death certificate OCR processing jobs, extracted entities, and audit history.
"""

from django.conf import settings
from django.db import models
from django.utils import timezone


class DeathCertificateOCRRecord(models.Model):
    """
    Central database record for AI-powered death certificate document intelligence.
    
    Architectural Safeguards:
    - Non-Authoritative: OCR extracted data is strictly advisory to assist human legal verifiers.
      It NEVER mutates VerificationCase.status and NEVER sets CaseEvidence.sufficiency_flag.
    - Isolation: Has no relationship with or access to confidential Will content.
    - Integrity: Anchored to document_sha256. Tampered files are rejected before OCR submission.
    """

    class Status(models.TextChoices):
        PENDING = 'PENDING', 'Pending'
        PROCESSING = 'PROCESSING', 'Processing'
        COMPLETED = 'COMPLETED', 'Completed'
        FAILED = 'FAILED', 'Failed'

    case = models.ForeignKey(
        'verification.VerificationCase',
        on_delete=models.CASCADE,
        related_name='death_certificate_ocr_records',
        help_text='Associated post-death verification case.',
    )
    evidence = models.OneToOneField(
        'verification.CaseEvidence',
        on_delete=models.CASCADE,
        related_name='ocr_record',
        help_text='The death certificate evidence file analyzed by OCR.',
    )
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    document_sha256 = models.CharField(
        max_length=64,
        db_index=True,
        help_text='SHA-256 hash of the evidence file verified before and during OCR processing.',
    )
    attempt_count = models.PositiveIntegerField(
        default=0,
        help_text='Number of processing attempts executed.',
    )
    max_attempts = models.PositiveIntegerField(
        default=3,
        help_text='Maximum allowed processing attempts before marking as permanent failure.',
    )
    extracted_data = models.JSONField(
        default=dict,
        blank=True,
        help_text='Normalized structured entities extracted from the death certificate.',
    )
    confidence_data = models.JSONField(
        default=dict,
        blank=True,
        help_text='Confidence scores overall and per extracted field.',
    )
    field_results = models.JSONField(
        default=dict,
        blank=True,
        help_text='Per-field value, extraction status, confidence, and source reference.',
    )
    error_code = models.CharField(
        max_length=64,
        blank=True,
        help_text='Machine-readable error classification code.',
    )
    error_message = models.TextField(
        blank=True,
        help_text='Sanitized error description (scrubbed of any credentials or secrets).',
    )
    provider = models.CharField(
        max_length=64,
        default='disabled',
        help_text='Document intelligence provider used for analysis.',
    )
    model_id = models.CharField(
        max_length=128,
        default='prebuilt-layout',
        help_text='Provider model identifier used for analysis.',
    )
    raw_metadata = models.JSONField(
        default=dict,
        blank=True,
        help_text='Non-sensitive metadata such as page count, format, and layout metrics.',
    )
    started_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='Timestamp when the most recent processing attempt began.',
    )
    completed_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='Timestamp when processing succeeded or finally failed.',
    )
    next_retry_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text='Earliest timestamp for automatic retry processing.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-created_at',)
        indexes = [
            models.Index(fields=['status', 'next_retry_at'], name='ocr_status_retry_idx'),
            models.Index(fields=['case', 'status'], name='ocr_case_status_idx'),
        ]

    def __str__(self):
        return f'DeathCertificateOCRRecord #{self.pk} [case #{self.case_id}, status={self.status}]'

    @property
    def is_terminal(self) -> bool:
        return self.status == self.Status.COMPLETED or (
            self.status == self.Status.FAILED and self.attempt_count >= self.max_attempts
        )

    @property
    def is_successful(self) -> bool:
        return self.status == self.Status.COMPLETED

    @property
    def is_retryable(self) -> bool:
        return self.status == self.Status.FAILED and self.attempt_count < self.max_attempts


class OCRProcessingAttempt(models.Model):
    """
    Historical record of each processing execution attempt on a DeathCertificateOCRRecord.
    """
    record = models.ForeignKey(
        DeathCertificateOCRRecord,
        on_delete=models.CASCADE,
        related_name='attempts',
    )
    attempt_number = models.PositiveIntegerField()
    status = models.CharField(max_length=32)
    started_at = models.DateTimeField()
    completed_at = models.DateTimeField(null=True, blank=True)
    duration_seconds = models.FloatField(null=True, blank=True)
    error_code = models.CharField(max_length=64, blank=True)
    error_message = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('record', 'attempt_number')
        constraints = [
            models.UniqueConstraint(
                fields=['record', 'attempt_number'],
                name='unique_ocr_attempt_per_record',
            ),
        ]

    def __str__(self):
        return f'Attempt #{self.attempt_number} for OCRRecord #{self.record_id} ({self.status})'
