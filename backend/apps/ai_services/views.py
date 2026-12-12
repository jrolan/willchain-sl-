"""
Views for Module 7: AI Services & Document Intelligence.
"""

from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.generics import GenericAPIView
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.accounts.permissions import IsActiveAccount, IsAdministrator
from apps.verification.models import CaseEvidence, VerificationCase

from .models import DeathCertificateOCRRecord
from .permissions import CanManageOCR, CanViewOCRAnalysis
from .providers.factory import get_ocr_provider
from .serializers import DeathCertificateOCRRecordSerializer
from .services import (
    enqueue_death_certificate_ocr,
    retry_death_certificate_ocr,
)


class CaseEvidenceOCRDetailAPIView(GenericAPIView):
    """
    Retrieves the OCR analysis and extraction result for a specific death certificate evidence item.
    """
    permission_classes = [IsAuthenticated, IsActiveAccount, CanViewOCRAnalysis]
    serializer_class = DeathCertificateOCRRecordSerializer

    def get(self, request, case_pk, evidence_pk, *args, **kwargs):
        evidence = (
            CaseEvidence.objects.select_related('case')
            .filter(pk=evidence_pk, case_id=case_pk)
            .first()
        )
        if not evidence:
            raise NotFound('Evidence not found for this case.')

        self.check_object_permissions(request, evidence)

        if evidence.evidence_type != CaseEvidence.EvidenceType.DEATH_CERTIFICATE:
            raise ValidationError({'evidence_type': 'OCR analysis is only available for death certificates.'})

        ocr_record = (
            DeathCertificateOCRRecord.objects.select_related('case', 'evidence')
            .prefetch_related('attempts')
            .filter(evidence=evidence)
            .first()
        )
        if not ocr_record:
            raise NotFound('OCR analysis has not been initiated for this evidence item.')

        serializer = self.get_serializer(ocr_record)
        return Response(serializer.data, status=status.HTTP_200_OK)


class CaseEvidenceOCRProcessAPIView(GenericAPIView):
    """
    Ensures a durable OCR job exists for an evidence item.
    Available only to the assigned lawyer or administrator.
    """
    permission_classes = [IsAuthenticated, IsActiveAccount, CanManageOCR]
    serializer_class = DeathCertificateOCRRecordSerializer

    def post(self, request, case_pk, evidence_pk, *args, **kwargs):
        evidence = (
            CaseEvidence.objects.select_related('case')
            .filter(pk=evidence_pk, case_id=case_pk)
            .first()
        )
        if not evidence:
            raise NotFound('Evidence not found for this case.')

        self.check_object_permissions(request, evidence)

        if evidence.evidence_type != CaseEvidence.EvidenceType.DEATH_CERTIFICATE:
            raise ValidationError({'evidence_type': 'OCR processing is only available for death certificates.'})

        ocr_record = enqueue_death_certificate_ocr(evidence, actor=request.user, request=request)
        serializer = self.get_serializer(ocr_record)
        response_status = (
            status.HTTP_202_ACCEPTED
            if ocr_record.status == DeathCertificateOCRRecord.Status.PENDING
            else status.HTTP_200_OK
        )
        return Response(serializer.data, status=response_status)


class CaseEvidenceOCRRetryAPIView(GenericAPIView):
    """
    Queues a retry for an existing OCR record.
    Available to the assigned lawyer or administrator.
    """
    permission_classes = [IsAuthenticated, IsActiveAccount, CanManageOCR]
    serializer_class = DeathCertificateOCRRecordSerializer

    def post(self, request, case_pk, evidence_pk, *args, **kwargs):
        evidence = (
            CaseEvidence.objects.select_related('case')
            .filter(pk=evidence_pk, case_id=case_pk)
            .first()
        )
        if not evidence:
            raise NotFound('Evidence not found for this case.')

        self.check_object_permissions(request, evidence)

        ocr_record = DeathCertificateOCRRecord.objects.filter(evidence=evidence).first()
        if not ocr_record:
            raise NotFound('No OCR record found to retry.')

        retried_record = retry_death_certificate_ocr(ocr_record, actor=request.user, request=request)
        serializer = self.get_serializer(retried_record)
        return Response(serializer.data, status=status.HTTP_202_ACCEPTED)


class CaseOCRRecordListAPIView(GenericAPIView):
    """
    Lists all OCR records associated with a verification case.
    """
    permission_classes = [IsAuthenticated, IsActiveAccount, CanViewOCRAnalysis]
    serializer_class = DeathCertificateOCRRecordSerializer

    def get(self, request, case_pk, *args, **kwargs):
        case = VerificationCase.objects.filter(pk=case_pk).first()
        if not case:
            raise NotFound('Verification case not found.')

        self.check_object_permissions(request, case)

        records = (
            DeathCertificateOCRRecord.objects.select_related('case', 'evidence')
            .prefetch_related('attempts')
            .filter(case=case)
            .order_by('-created_at')
        )
        serializer = self.get_serializer(records, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)


class OCRHealthCheckAPIView(GenericAPIView):
    """
    Returns operational health status for the configured OCR service.
    Masks credentials and does not expose private resource paths.
    """
    permission_classes = [IsAuthenticated, IsActiveAccount, IsAdministrator]

    def get(self, request, *args, **kwargs):
        from .config import get_ocr_config
        from .exceptions import OCRConfigurationError

        config = get_ocr_config()
        if not config.is_enabled:
            return Response(
                {'status': 'disabled', 'provider': 'disabled'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        try:
            provider = get_ocr_provider(config=config)
        except OCRConfigurationError as exc:
            return Response(
                {
                    'status': 'misconfigured',
                    'provider': config.provider,
                    'error_code': exc.error_code,
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        health_info = provider.check_health()
        response_status = (
            status.HTTP_200_OK
            if health_info.get('status') == 'healthy'
            else status.HTTP_503_SERVICE_UNAVAILABLE
        )
        return Response(health_info, status=response_status)
