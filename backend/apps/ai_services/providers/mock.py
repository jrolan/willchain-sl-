"""
Mock Document Intelligence provider for local development and automated testing.
Provides deterministic responses, failure simulation, and low-confidence scenarios.
"""

from typing import BinaryIO, Dict, List, Optional

from ..config import OCRConfig
from ..exceptions import OCRProcessingError, OCRTimeoutError
from .base import (
    BaseDocumentIntelligenceProvider,
    ConfidenceScoreData,
    ExtractedDeathCertificateData,
    OCRAnalysisResult,
)


class MockDocumentIntelligenceProvider(BaseDocumentIntelligenceProvider):
    """
    Mock provider simulating Azure Document Intelligence without making network calls.
    Used during unit tests and in environments without live Azure credentials.
    """

    def __init__(
        self,
        config: Optional[OCRConfig] = None,
        simulate_failure: bool = False,
        simulate_timeout: bool = False,
        simulate_low_confidence: bool = False,
    ):
        self.config = config
        self.simulate_failure = simulate_failure
        self.simulate_timeout = simulate_timeout
        self.simulate_low_confidence = simulate_low_confidence

    def is_configured(self) -> bool:
        return True

    def check_health(self) -> dict:
        return {
            'status': 'healthy',
            'provider': 'mock',
            'message': 'Mock OCR provider active and operational.',
        }

    def analyze_death_certificate(
        self,
        file_stream: BinaryIO,
        media_type: str,
        filename: str = '',
    ) -> OCRAnalysisResult:
        """
        Returns mock death certificate data based on flags or filename triggers.
        """
        # Read stream to simulate real consumption
        try:
            file_stream.seek(0)
            content = file_stream.read()
            if not content:
                raise OCRProcessingError('Empty document file provided.', error_code='EMPTY_DOCUMENT')
        except OCRProcessingError:
            raise
        except Exception as exc:
            raise OCRProcessingError(f"Error reading file stream: {exc}", error_code='FILE_READ_ERROR')

        # Trigger-based simulations
        fn_lower = filename.lower()
        if self.simulate_timeout or 'timeout' in fn_lower:
            raise OCRTimeoutError('Simulated Azure connection timeout.', error_code='AZURE_TIMEOUT')

        if self.simulate_failure or 'fail' in fn_lower or 'corrupt' in fn_lower:
            return OCRAnalysisResult(
                is_successful=False,
                error_code='UNREADABLE_IMAGE',
                error_message='Document image is blurry or corrupted and cannot be resolved.',
                provider_name='mock',
                model_id='mock-death-cert-v1',
            )

        threshold = 0.7 if not self.config else self.config.confidence_threshold

        if self.simulate_low_confidence or 'low_conf' in fn_lower or 'blurry' in fn_lower:
            field_confidences = {
                'deceased_name': 0.45,
                'date_of_death': 0.52,
                'place_of_death': 0.40,
                'death_certificate_number': 0.60,
                'issuing_authority': 0.55,
            }
            overall_conf = 0.50
            low_fields = [k for k, v in field_confidences.items() if v < threshold]
            confidence_data = ConfidenceScoreData(
                overall_confidence=overall_conf,
                field_confidences=field_confidences,
                confidence_threshold=threshold,
                low_confidence_fields=low_fields,
                is_high_confidence=False,
            )
            extracted = ExtractedDeathCertificateData(
                deceased_name='J... D... [Unclear]',
                date_of_death='2026-??-??',
                place_of_death='Freetown [Unclear]',
                death_certificate_number='DC-????',
                issuing_authority='NCRA Western Area',
            )
            return OCRAnalysisResult(
                is_successful=True,
                extracted_data=extracted,
                confidence_data=confidence_data,
                raw_metadata={'page_count': 1, 'is_simulated': True, 'scenario': 'low_confidence'},
                provider_name='mock',
                model_id='mock-death-cert-v1',
            )

        # Standard successful high-confidence extraction
        field_confidences = {
            'deceased_name': 0.98,
            'date_of_death': 0.97,
            'place_of_death': 0.94,
            'age_at_death': 0.95,
            'death_certificate_number': 0.99,
            'registration_number': 0.96,
            'registration_date': 0.95,
            'issuing_authority': 0.98,
            'certifying_official': 0.92,
            'gender': 0.99,
        }
        overall_conf = 0.96
        confidence_data = ConfidenceScoreData(
            overall_confidence=overall_conf,
            field_confidences=field_confidences,
            confidence_threshold=threshold,
            low_confidence_fields=[],
            is_high_confidence=True,
        )

        extracted = ExtractedDeathCertificateData(
            deceased_name='Mohamed Alie Mansaray',
            date_of_death='2026-04-18',
            place_of_death='Connaught Hospital, Freetown, Sierra Leone',
            age_at_death='68',
            death_certificate_number='DC-SL-2026-004819',
            certificate_reference_number='DC-SL-2026-004819',
            registration_number='REG-WA-2026-8812',
            registration_date='2026-04-20',
            issuing_authority='National Civil Registration Authority (NCRA) - Western Area Office',
            certifying_official='Dr. I. Kamara, Medical Officer',
            gender='Male',
        )

        return OCRAnalysisResult(
            is_successful=True,
            extracted_data=extracted,
            confidence_data=confidence_data,
            raw_metadata={'page_count': 1, 'is_simulated': True, 'scenario': 'standard'},
            provider_name='mock',
            model_id='mock-death-cert-v1',
        )
