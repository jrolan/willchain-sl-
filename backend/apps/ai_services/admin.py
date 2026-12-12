"""
Django admin configuration for Module 7: AI Services.
"""

from django.contrib import admin

from .models import DeathCertificateOCRRecord, OCRProcessingAttempt


class OCRProcessingAttemptInline(admin.TabularInline):
    model = OCRProcessingAttempt
    extra = 0
    readonly_fields = (
        'attempt_number',
        'status',
        'started_at',
        'completed_at',
        'duration_seconds',
        'error_code',
        'error_message',
        'created_at',
    )
    can_delete = False


@admin.register(DeathCertificateOCRRecord)
class DeathCertificateOCRRecordAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'case',
        'evidence',
        'status',
        'document_sha256_short',
        'attempt_count',
        'provider',
        'started_at',
        'completed_at',
    )
    list_filter = ('status', 'provider', 'model_id', 'created_at')
    search_fields = (
        'case__id',
        'evidence__original_filename',
        'document_sha256',
        'error_code',
    )
    readonly_fields = (
        'case',
        'evidence',
        'status',
        'document_sha256',
        'attempt_count',
        'max_attempts',
        'extracted_data',
        'confidence_data',
        'error_code',
        'error_message',
        'provider',
        'model_id',
        'raw_metadata',
        'created_at',
        'updated_at',
        'started_at',
        'completed_at',
        'next_retry_at',
    )
    inlines = [OCRProcessingAttemptInline]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def document_sha256_short(self, obj):
        return f"{obj.document_sha256[:10]}..." if obj.document_sha256 else '-'
    document_sha256_short.short_description = 'SHA-256'


@admin.register(OCRProcessingAttempt)
class OCRProcessingAttemptAdmin(admin.ModelAdmin):
    list_display = (
        'id',
        'record',
        'attempt_number',
        'status',
        'duration_seconds',
        'error_code',
        'created_at',
    )
    list_filter = ('status', 'created_at')
    readonly_fields = (
        'record',
        'attempt_number',
        'status',
        'started_at',
        'completed_at',
        'duration_seconds',
        'error_code',
        'error_message',
        'created_at',
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
