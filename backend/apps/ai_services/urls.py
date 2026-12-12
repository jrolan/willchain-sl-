from django.urls import path

from .views import (
    CaseEvidenceOCRDetailAPIView,
    CaseEvidenceOCRProcessAPIView,
    CaseEvidenceOCRRetryAPIView,
    CaseOCRRecordListAPIView,
    OCRHealthCheckAPIView,
)

app_name = 'ai_services'

urlpatterns = [
    path('cases/<int:case_pk>/evidence/<int:evidence_pk>/ocr/', CaseEvidenceOCRDetailAPIView.as_view(), name='evidence-ocr-detail'),
    path('cases/<int:case_pk>/evidence/<int:evidence_pk>/ocr/process/', CaseEvidenceOCRProcessAPIView.as_view(), name='evidence-ocr-process'),
    path('cases/<int:case_pk>/evidence/<int:evidence_pk>/ocr/retry/', CaseEvidenceOCRRetryAPIView.as_view(), name='evidence-ocr-retry'),
    path('cases/<int:case_pk>/ocr/', CaseOCRRecordListAPIView.as_view(), name='case-ocr-list'),
    path('health/', OCRHealthCheckAPIView.as_view(), name='ocr-health'),
]
