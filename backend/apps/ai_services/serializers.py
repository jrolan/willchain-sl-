"""
Serializers for Module 7: AI Services & Document Intelligence.
Ensures zero leakage of Azure credentials, storage paths, or internal tokens.
"""

from rest_framework import serializers

from .models import DeathCertificateOCRRecord, OCRProcessingAttempt


class OCRProcessingAttemptSerializer(serializers.ModelSerializer):
    class Meta:
        model = OCRProcessingAttempt
        fields = (
            'id',
            'attempt_number',
            'status',
            'started_at',
            'completed_at',
            'duration_seconds',
            'error_code',
            'error_message',
            'created_at',
        )
        read_only_fields = fields


class DeathCertificateOCRRecordSerializer(serializers.ModelSerializer):
    """
    Public API serializer for Death Certificate OCR processing records.
    Explicitly excludes Azure API keys, private storage keys, and internal filesystem paths.
    """
    case_id = serializers.IntegerField(source='case.id', read_only=True)
    evidence_id = serializers.IntegerField(source='evidence.id', read_only=True)
    is_high_confidence = serializers.SerializerMethodField()
    is_retryable = serializers.SerializerMethodField()
    advisory_notice = serializers.SerializerMethodField()
    attempts = OCRProcessingAttemptSerializer(many=True, read_only=True)

    class Meta:
        model = DeathCertificateOCRRecord
        fields = (
            'id',
            'case_id',
            'evidence_id',
            'status',
            'document_sha256',
            'attempt_count',
            'max_attempts',
            'extracted_data',
            'confidence_data',
            'field_results',
            'error_code',
            'error_message',
            'provider',
            'model_id',
            'raw_metadata',
            'started_at',
            'completed_at',
            'created_at',
            'updated_at',
            'is_high_confidence',
            'is_retryable',
            'advisory_notice',
            'attempts',
        )
        read_only_fields = fields

    def get_is_high_confidence(self, obj) -> bool:
        if not obj.confidence_data:
            return False
        return bool(obj.confidence_data.get('is_high_confidence', False))

    def get_is_retryable(self, obj) -> bool:
        return obj.is_retryable

    def get_advisory_notice(self, obj) -> str:
        return (
            'OCR document intelligence results are automated machine suggestions provided '
            'solely to assist the assigned legal verifier. They do not constitute legal determinations, '
            'cannot automatically approve a will, and do not replace professional human review.'
        )
