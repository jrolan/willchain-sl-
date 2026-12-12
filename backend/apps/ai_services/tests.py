"""
Comprehensive tests for Module 7: AI Services & Document Intelligence.
Covers:
1. Configuration validation
2. OCR service initialization & providers
3. Processing state transitions & document integrity
4. Permission enforcement & credential protection
5. Backward compatibility with Module 5 verification workflows
"""

from datetime import timedelta
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from types import SimpleNamespace

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command, CommandError
from django.test import TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from pypdf import PdfReader, PdfWriter
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken
from azure.core.exceptions import HttpResponseError

from apps.accounts.models import Invitation, User
from apps.audit.models import AuditEvent
from apps.beneficiaries.models import WillBeneficiary
from apps.documents.storage import private_document_storage
from apps.verification.models import CaseEvidence, VerificationCase
from apps.verification.services import create_case, upload_evidence
from apps.wills.models import Will

from .config import OCRConfig, get_ocr_config, validate_ocr_configuration
from .management.commands.capture_local_ocr_layout import _sanitize_line
from .exceptions import (
    DocumentIntegrityError,
    OCRConfigurationError,
    OCRProcessingError,
    OCRProviderError,
    OCRTimeoutError,
    UnsupportedDocumentTypeError,
)
from .models import DeathCertificateOCRRecord, OCRProcessingAttempt
from .providers.azure import (
    AzureDocumentIntelligenceProvider,
    EndpointOriginPolicy,
)
from .providers.base import (
    ConfidenceScoreData,
    ExtractedDeathCertificateData,
    OCRAnalysisResult,
)
from .providers.factory import get_ocr_provider
from .providers.mock import MockDocumentIntelligenceProvider
from .providers.local import LocalDocumentIntelligenceProvider, _OCRLine
from .serializers import DeathCertificateOCRRecordSerializer
from .services import (
    enqueue_death_certificate_ocr,
    process_death_certificate_ocr_record,
    recover_stale_ocr_processing,
    retry_death_certificate_ocr,
)


def valid_pdf_content():
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


PDF_BYTES = valid_pdf_content()


class BaseOCRTestCase(APITestCase):
    """Base test case providing users, temporary private storage, and helper models."""

    def setUp(self):
        self.temp_storage = tempfile.TemporaryDirectory()
        self.storage_override = override_settings(
            PRIVATE_DOCUMENT_ROOT=Path(self.temp_storage.name),
            AI_OCR_PROVIDER='mock',
        )
        self.storage_override.enable()
        self.addCleanup(self.storage_override.disable)
        self.addCleanup(self.temp_storage.cleanup)

        # Users
        self.owner = User.objects.create_user(
            email='testator@example.com',
            password='Strong-Password-123!',
            first_name='Testator',
            last_name='User',
            role=User.Role.OWNER,
            account_status=User.AccountStatus.ACTIVE,
            email_verified=True,
        )
        self.claimant = User.objects.create_user(
            email='claimant@example.com',
            password='Strong-Password-123!',
            first_name='Claimant',
            last_name='User',
            role=User.Role.BENEFICIARY,
            account_status=User.AccountStatus.ACTIVE,
            email_verified=True,
        )
        self.lawyer = User.objects.create_user(
            email='lawyer@example.com',
            password='Strong-Password-123!',
            first_name='Assigned',
            last_name='Lawyer',
            role=User.Role.LAWYER_VERIFIER,
            account_status=User.AccountStatus.ACTIVE,
            email_verified=True,
        )
        self.other_user = User.objects.create_user(
            email='stranger@example.com',
            password='Strong-Password-123!',
            first_name='Other',
            last_name='User',
            role=User.Role.MEMBER,
            account_status=User.AccountStatus.ACTIVE,
            email_verified=True,
        )
        self.admin = User.objects.create_user(
            email='admin@example.com',
            password='Strong-Password-123!',
            first_name='Admin',
            last_name='User',
            role=User.Role.ADMINISTRATOR,
            account_status=User.AccountStatus.ACTIVE,
            email_verified=True,
        )

        # Will
        self.will = Will.objects.create(
            owner=self.owner,
            status=Will.Status.FINALIZED,
            finalized_at=timezone.now(),
        )

        # Beneficiary relationship on finalized will
        self.beneficiary_rel = WillBeneficiary.objects.create(
            will=self.will,
            beneficiary_user=self.claimant,
            normalized_email=self.claimant.email,
            status=WillBeneficiary.Status.ACTIVE,
        )

        # Invitation for Lawyer
        self.invitation = Invitation.objects.create(
            inviter=self.owner,
            accepted_user=self.lawyer,
            will=self.will,
            email=self.lawyer.email,
            role=Invitation.RoleChoices.LAWYER_VERIFIER,
            status=Invitation.Status.ACCEPTED,
            expires_at=timezone.now() + timedelta(days=7),
            accepted_at=timezone.now(),
        )

        # Post-death verification case
        self.case = create_case(
            case_type=VerificationCase.CaseType.POST_DEATH_VERIFY,
            submission_type=VerificationCase.SubmissionType.BENEFICIARY_CLAIM,
            initiator=self.claimant,
            will=self.will,
        )
        self.case.assigned_lawyer = self.lawyer
        self.case.assigned_at = timezone.now()
        self.case.status = VerificationCase.Status.OPEN
        self.case.save()

    def auth_headers(self, user):
        token = str(RefreshToken.for_user(user).access_token)
        return {'HTTP_AUTHORIZATION': f'Bearer {token}'}

    def upload_death_certificate_evidence(self, filename='death_certificate.pdf', content=PDF_BYTES):
        upload = SimpleUploadedFile(filename, content, content_type='application/pdf')
        return upload_evidence(
            case=self.case,
            actor=self.claimant,
            upload_file=upload,
            evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE,
            description='Official death entry record',
        )


# ==============================================================================
# SECTION 1: CONFIGURATION VALIDATION TESTS
# ==============================================================================

class ConfigurationValidationTests(unittest.TestCase):
    def test_valid_azure_config_passes_validation(self):
        config = OCRConfig(
            provider='azure',
            endpoint='https://sl-wills-di.cognitiveservices.azure.com/',
            api_key='1234567890abcdef1234567890abcdef',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        validated = validate_ocr_configuration(config)
        self.assertEqual(validated.provider, 'azure')
        self.assertTrue(validated.is_azure)

    def test_missing_endpoint_raises_configuration_error(self):
        config = OCRConfig(
            provider='azure',
            endpoint='',
            api_key='1234567890abcdef1234567890abcdef',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        with self.assertRaises(OCRConfigurationError) as ctx:
            validate_ocr_configuration(config)
        self.assertEqual(ctx.exception.error_code, 'MISSING_ENDPOINT')

    def test_insecure_http_endpoint_raises_configuration_error(self):
        config = OCRConfig(
            provider='azure',
            endpoint='http://insecure-endpoint.cognitiveservices.azure.com/',
            api_key='1234567890abcdef1234567890abcdef',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        with self.assertRaises(OCRConfigurationError) as ctx:
            validate_ocr_configuration(config)
        self.assertEqual(ctx.exception.error_code, 'INSECURE_ENDPOINT')

    def test_missing_api_key_raises_configuration_error(self):
        config = OCRConfig(
            provider='azure',
            endpoint='https://valid.cognitiveservices.azure.com/',
            api_key='',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        with self.assertRaises(OCRConfigurationError) as ctx:
            validate_ocr_configuration(config)
        self.assertEqual(ctx.exception.error_code, 'MISSING_API_KEY')

    def test_short_or_whitespace_api_key_raises_configuration_error(self):
        config = OCRConfig(
            provider='azure',
            endpoint='https://valid.cognitiveservices.azure.com/',
            api_key='abc 123',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        with self.assertRaises(OCRConfigurationError):
            validate_ocr_configuration(config)

    def test_invalid_model_id_raises_configuration_error(self):
        config = OCRConfig(
            provider='azure',
            endpoint='https://valid.cognitiveservices.azure.com/',
            api_key='1234567890abcdef1234567890abcdef',
            model_id='invalid model with spaces!',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        with self.assertRaises(OCRConfigurationError) as ctx:
            validate_ocr_configuration(config)
        self.assertEqual(ctx.exception.error_code, 'INVALID_MODEL_ID')

    def test_unsupported_azure_model_raises_configuration_error(self):
        config = OCRConfig(
            provider='azure',
            endpoint='https://valid.cognitiveservices.azure.com/',
            api_key='1234567890abcdef1234567890abcdef',
            model_id='prebuilt-document',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        with self.assertRaises(OCRConfigurationError) as ctx:
            validate_ocr_configuration(config)
        self.assertEqual(ctx.exception.error_code, 'UNSUPPORTED_MODEL_ID')

    def test_invalid_confidence_threshold_raises_configuration_error(self):
        config = OCRConfig(
            provider='mock',
            endpoint='',
            api_key='',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=1.5,
        )
        with self.assertRaises(OCRConfigurationError) as ctx:
            validate_ocr_configuration(config)
        self.assertEqual(ctx.exception.error_code, 'INVALID_CONFIDENCE_THRESHOLD')

    def test_mock_provider_validates_without_azure_credentials(self):
        config = OCRConfig(
            provider='mock',
            endpoint='',
            api_key='',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        validated = validate_ocr_configuration(config)
        self.assertTrue(validated.is_mock)

    def test_masked_key_does_not_reveal_secret(self):
        config = OCRConfig(
            provider='azure',
            endpoint='https://valid.azure.com',
            api_key='SecretKey123456789Extra',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        masked = config.masked_key()
        self.assertNotIn('SecretKey', masked)
        self.assertEqual(masked, '****')

    @override_settings(AI_OCR_PROVIDER='disabled')
    def test_ocr_is_disabled_by_default_until_explicitly_configured(self):
        self.assertEqual(get_ocr_config().provider, 'disabled')


# ==============================================================================
# SECTION 2: OCR SERVICE INITIALIZATION TESTS
# ==============================================================================

class OCRServiceInitializationTests(BaseOCRTestCase):
    def test_get_ocr_provider_returns_azure_provider_when_configured(self):
        config = OCRConfig(
            provider='azure',
            endpoint='https://sl-wills.cognitiveservices.azure.com/',
            api_key='1234567890abcdef1234567890abcdef',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        provider = get_ocr_provider(config=config)
        self.assertIsInstance(provider, AzureDocumentIntelligenceProvider)
        self.assertTrue(provider.is_configured())

    def test_get_ocr_provider_returns_mock_provider_when_mock(self):
        config = OCRConfig(
            provider='mock',
            endpoint='',
            api_key='',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        provider = get_ocr_provider(config=config)
        self.assertIsInstance(provider, MockDocumentIntelligenceProvider)
        self.assertTrue(provider.is_configured())

    def test_get_ocr_provider_returns_local_provider_when_selected(self):
        config = OCRConfig(
            provider='local',
            endpoint='',
            api_key='',
            model_id='',
            api_version='',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        self.assertIsInstance(get_ocr_provider(config=config), LocalDocumentIntelligenceProvider)

    def test_get_ocr_provider_raises_on_unknown_provider(self):
        config = OCRConfig(
            provider='tesseract_unknown',
            endpoint='',
            api_key='',
            model_id='',
            api_version='',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        with self.assertRaises(OCRConfigurationError):
            get_ocr_provider(config=config)

    def test_get_ocr_provider_raises_on_disabled_provider(self):
        config = OCRConfig(
            provider='disabled',
            endpoint='',
            api_key='',
            model_id='',
            api_version='',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        with self.assertRaises(OCRConfigurationError) as ctx:
            get_ocr_provider(config=config)
        self.assertEqual(ctx.exception.error_code, 'OCR_DISABLED')

    def test_provider_health_check_returns_clean_status_without_leaking_key(self):
        provider = MockDocumentIntelligenceProvider()
        health = provider.check_health()
        self.assertEqual(health['status'], 'healthy')
        self.assertEqual(health['provider'], 'mock')
        self.assertNotIn('api_key', health)

    def test_azure_operation_url_must_match_configured_origin(self):
        config = OCRConfig(
            provider='azure',
            endpoint='https://sl-wills.cognitiveservices.azure.com/',
            api_key='1234567890abcdef1234567890abcdef',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        policy = EndpointOriginPolicy(config.endpoint)
        request = SimpleNamespace(
            http_request=SimpleNamespace(url='https://attacker.example/operation/1'),
        )
        with self.assertRaises(OCRProviderError) as ctx:
            policy.on_request(request)
        self.assertEqual(ctx.exception.error_code, 'UNTRUSTED_OPERATION_URL')


class AzureSDKProviderTests(unittest.TestCase):
    def setUp(self):
        self.config = OCRConfig(
            provider='azure',
            endpoint='https://willchain.cognitiveservices.azure.com/',
            api_key='1234567890abcdef1234567890abcdef',
            model_id='prebuilt-layout',
            api_version='2024-11-30',
            timeout=17,
            max_retries=2,
            confidence_threshold=0.7,
        )

    def _provider_for_result(self, result):
        client = MagicMock()
        client.begin_analyze_document.return_value.result.return_value = result
        factory = MagicMock(return_value=client)
        provider = AzureDocumentIntelligenceProvider(
            config=self.config,
            client_factory=factory,
        )
        return provider, client, factory

    @staticmethod
    def _http_error(status_code, message='provider error'):
        response = SimpleNamespace(
            status_code=status_code,
            reason='mock response',
            text=lambda: '',
        )
        return HttpResponseError(message=message, response=response)

    def test_sdk_submits_pdf_jpeg_and_png_and_polls_result(self):
        result = SimpleNamespace(
            pages=[SimpleNamespace(page_number=1, lines=[], words=[])],
            tables=[],
            key_value_pairs=[],
        )
        provider, client, factory = self._provider_for_result(result)

        for media_type in ('application/pdf', 'image/jpeg', 'image/png'):
            stream = io.BytesIO(b'%PDF or image test bytes')
            analysis = provider.analyze_death_certificate(stream, media_type, 'evidence')
            self.assertTrue(analysis.is_successful)
            client.begin_analyze_document.assert_called_with(
                model_id='prebuilt-layout',
                body=stream,
                content_type=media_type,
                logging_enable=False,
            )
            client.begin_analyze_document.return_value.result.assert_called_with(timeout=17)

        self.assertEqual(factory.call_count, 3)
        self.assertEqual(client.close.call_count, 3)

    def test_sdk_extracts_fields_confidence_and_source_references(self):
        lines = [
            SimpleNamespace(content='Full Name: Grace Hopper', confidence=0.99, spans=[]),
            SimpleNamespace(content='Date of Birth: 1906-12-09', confidence=0.95, spans=[]),
            SimpleNamespace(content='Date of Death: 1992-01-01', confidence=0.96, spans=[]),
            SimpleNamespace(content='Certificate Number: SL-1234', confidence=0.98, spans=[]),
            SimpleNamespace(content='Place of Death: Arlington', confidence=0.93, spans=[]),
            SimpleNamespace(content='Issuing Authority: Registrar General', confidence=0.92, spans=[]),
            SimpleNamespace(content='Sex: Female', confidence=0.91, spans=[]),
            SimpleNamespace(content='Cause of Death: synthetic test value', confidence=0.99, spans=[]),
        ]
        result = SimpleNamespace(
            pages=[SimpleNamespace(page_number=1, lines=lines, words=[])],
            tables=[],
            key_value_pairs=[],
        )
        provider, _, _ = self._provider_for_result(result)

        analysis = provider.analyze_death_certificate(
            io.BytesIO(b'fake pdf bytes'),
            'application/pdf',
        )

        self.assertEqual(analysis.extracted_data.deceased_name, 'Grace Hopper')
        self.assertEqual(analysis.extracted_data.date_of_birth, '1906-12-09')
        self.assertEqual(analysis.extracted_data.date_of_death, '1992-01-01')
        self.assertEqual(analysis.extracted_data.certificate_reference_number, 'SL-1234')
        self.assertEqual(analysis.extracted_data.death_certificate_number, 'SL-1234')
        self.assertEqual(analysis.extracted_data.place_of_death, 'Arlington')
        self.assertEqual(analysis.extracted_data.issuing_authority, 'Registrar General')
        self.assertIsNone(analysis.extracted_data.cause_of_death)
        self.assertEqual(analysis.field_results['date_of_birth']['confidence'], 0.95)
        self.assertEqual(analysis.field_results['date_of_birth']['status'], 'extracted')
        self.assertEqual(analysis.field_results['date_of_birth']['source']['page_number'], 1)

    def test_missing_fields_are_null_and_low_confidence_is_marked(self):
        lines = [
            SimpleNamespace(content='Deceased Name: Jane Doe', confidence=0.42, spans=[]),
        ]
        result = SimpleNamespace(
            pages=[SimpleNamespace(page_number=1, lines=lines, words=[])],
            tables=[],
            key_value_pairs=[],
        )
        provider, _, _ = self._provider_for_result(result)

        analysis = provider.analyze_death_certificate(
            io.BytesIO(b'fake png bytes'),
            'image/png',
        )

        self.assertEqual(analysis.field_results['deceased_name']['status'], 'low_confidence')
        self.assertEqual(analysis.field_results['date_of_birth']['value'], None)
        self.assertEqual(analysis.field_results['date_of_birth']['status'], 'unavailable')
        self.assertIsNone(analysis.extracted_data.date_of_death)

    def test_corrupted_document_is_sanitized_as_permanent_failure(self):
        provider, client, _ = self._provider_for_result(SimpleNamespace())
        client.begin_analyze_document.side_effect = self._http_error(
            400,
            'sensitive provider body',
        )

        with self.assertRaises(OCRProviderError) as ctx:
            provider.analyze_death_certificate(io.BytesIO(b'bad'), 'application/pdf')

        self.assertEqual(ctx.exception.error_code, 'INVALID_DOCUMENT')
        self.assertNotIn('sensitive provider body', str(ctx.exception))

    def test_azure_authentication_error_is_not_retried_or_exposed(self):
        provider, client, _ = self._provider_for_result(SimpleNamespace())
        client.begin_analyze_document.side_effect = self._http_error(401, 'secret API key')

        with self.assertRaises(OCRProviderError) as ctx:
            provider.analyze_death_certificate(io.BytesIO(b'file'), 'image/jpeg')

        self.assertEqual(ctx.exception.error_code, 'AZURE_AUTHENTICATION_ERROR')
        self.assertNotIn('secret API key', str(ctx.exception))

    def test_timeout_and_service_outage_are_classified_for_worker_retry(self):
        provider, client, _ = self._provider_for_result(SimpleNamespace())
        client.begin_analyze_document.return_value.result.side_effect = TimeoutError()
        with self.assertRaises(OCRTimeoutError):
            provider.analyze_death_certificate(io.BytesIO(b'file'), 'image/jpeg')

        client.begin_analyze_document.side_effect = self._http_error(503)
        with self.assertRaises(OCRProviderError) as ctx:
            provider.analyze_death_certificate(io.BytesIO(b'file'), 'image/png')
        self.assertEqual(ctx.exception.error_code, 'AZURE_SERVICE_UNAVAILABLE')

    def test_endpoint_policy_rejects_untrusted_polling_origin(self):
        policy = EndpointOriginPolicy(self.config.endpoint)
        request = SimpleNamespace(
            http_request=SimpleNamespace(url='https://attacker.example/operation/1'),
        )

        with self.assertRaises(OCRProviderError) as ctx:
            policy.on_request(request)
        self.assertEqual(ctx.exception.error_code, 'UNTRUSTED_OPERATION_URL')

    def test_only_allowed_media_types_and_ten_megabyte_limit(self):
        provider, client, _ = self._provider_for_result(SimpleNamespace())
        with self.assertRaises(UnsupportedDocumentTypeError):
            provider.analyze_death_certificate(io.BytesIO(b'file'), 'text/plain')
        client.begin_analyze_document.assert_not_called()

        too_large = io.BytesIO(b'x' * 10_000_001)
        with self.assertRaises(UnsupportedDocumentTypeError):
            provider.analyze_death_certificate(too_large, 'application/pdf')
        client.begin_analyze_document.assert_not_called()


class LocalOCRProviderTests(unittest.TestCase):
    def setUp(self):
        missing = [
            name for name in ('cv2', 'numpy', 'paddleocr', 'pypdfium2', 'pytesseract')
            if importlib.util.find_spec(name) is None
        ]
        if missing:
            self.skipTest(f'Optional local OCR packages are not installed: {", ".join(missing)}')
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        root = Path(self.temp_dir.name)
        detection_dir = root / 'detection'
        recognition_dir = root / 'recognition'
        detection_dir.mkdir()
        recognition_dir.mkdir()
        for model_dir in (detection_dir, recognition_dir):
            (model_dir / 'inference.json').write_text('{}', encoding='utf-8')
            (model_dir / 'inference.pdiparams').write_bytes(b'model')
        tesseract = root / 'tesseract.exe'
        tesseract.write_bytes(b'placeholder')
        self.config = OCRConfig(
            provider='local',
            endpoint='',
            api_key='',
            model_id='',
            api_version='',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
            local_detection_model_dir=str(detection_dir),
            local_recognition_model_dir=str(recognition_dir),
            local_tesseract_cmd=str(tesseract),
        )
        self.provider = LocalDocumentIntelligenceProvider(self.config)

    def test_local_configuration_requires_model_dirs_and_tesseract(self):
        config = OCRConfig(
            provider='local',
            endpoint='',
            api_key='',
            model_id='',
            api_version='',
            timeout=30,
            max_retries=3,
            confidence_threshold=0.7,
        )
        with self.assertRaises(OCRConfigurationError) as ctx:
            validate_ocr_configuration(config)
        self.assertEqual(ctx.exception.error_code, 'MISSING_LOCAL_DETECTION_MODEL')
        self.assertTrue(validate_ocr_configuration(self.config).is_local)
        self.assertTrue(self.provider.is_configured())

    def test_paddle_engine_uses_local_models_and_cpu_and_is_cached(self):
        engine = object()
        configured_before_init = []

        def initialize(**kwargs):
            configured_before_init.append(os.environ.get('PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT'))
            return engine

        constructor = MagicMock(side_effect=initialize)
        with patch.dict(os.environ, {'PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT': '1'}):
            with patch.dict('sys.modules', {'paddleocr': SimpleNamespace(PaddleOCR=constructor)}):
                self.assertIs(self.provider._get_paddle_engine(), engine)
                self.assertIs(self.provider._get_paddle_engine(), engine)
        kwargs = constructor.call_args.kwargs
        self.assertEqual(configured_before_init, ['0'])
        self.assertEqual(kwargs['device'], 'cpu')
        self.assertEqual(kwargs['cpu_threads'], 2)
        self.assertEqual(kwargs['text_detection_model_dir'], self.config.local_detection_model_dir)
        self.assertEqual(kwargs['text_recognition_model_dir'], self.config.local_recognition_model_dir)
        self.assertEqual(constructor.call_count, 1)

    def test_preloaded_unsupported_paddlex_runtime_fails_explicitly(self):
        flags = SimpleNamespace(ENABLE_MKLDNN_BYDEFAULT=True)
        constructor = MagicMock()
        with patch.dict(
            'sys.modules',
            {
                'paddlex.utils.flags': flags,
                'paddleocr': SimpleNamespace(PaddleOCR=constructor),
            },
        ):
            with self.assertRaises(OCRConfigurationError) as ctx:
                self.provider._get_paddle_engine()
        self.assertEqual(ctx.exception.error_code, 'LOCAL_PADDLE_RUNTIME_ALREADY_INITIALIZED')
        constructor.assert_not_called()

    def test_layout_diagnostic_removes_cause_text_but_keeps_adjacent_age(self):
        line = _OCRLine(
            page_number=1,
            text='At the age of 48 Cause of death Natural Causes',
            confidence=0.93,
            box=(5, 5, 400, 20),
            page_width=500,
            page_height=100,
        )
        sanitized = _sanitize_line(self.provider, line)
        self.assertEqual(sanitized.text, 'At the age of 48')
        self.assertNotIn('cause', sanitized.text.casefold())

        cause_only_line = _OCRLine(
            page_number=1,
            text='Natural Causes',
            confidence=0.93,
            box=(5, 25, 100, 40),
            page_width=500,
            page_height=100,
        )
        self.assertIsNone(_sanitize_line(self.provider, cause_only_line))

    def test_configured_label_synonyms_extend_the_layout_independent_parser(self):
        config = OCRConfig(
            **{
                **self.config.__dict__,
                'local_field_label_synonyms': {
                    'date_of_death': ['date deceased'],
                },
            },
        )
        provider = LocalDocumentIntelligenceProvider(config)
        line = SimpleNamespace(
            page_number=1, text='Date deceased: 09 April 2025', confidence=0.93,
            box=(5, 5, 180, 20), page_width=200, page_height=100,
        )
        candidate = provider._extract_fields([line])['date_of_death']
        self.assertEqual(candidate.value, '09 April 2025')
        self.assertEqual(candidate.validation_status, 'valid')

    def test_alternate_certificate_labels_and_date_formats_are_recognized(self):
        labels_and_values = (
            ('Deceased person: Brima Synthetic Conteh', 'deceased_name', 'Brima Synthetic Conteh'),
            ('Date deceased: 25-11-2026', 'date_of_death', '25 November 2026'),
            ('Passed on: 7 November, 2026', 'date_of_death', '07 November 2026'),
            ('Registry reference: C-442208', 'certificate_reference_number', 'C-442208'),
            ('Usual city at demise: Makeni', 'place_of_death', 'Makeni'),
            ('Issue authority: Synthetic Registry Office', 'issuing_authority', 'Synthetic Registry Office'),
            ('Completed age: 59', 'age_at_death', '59'),
            ('Entry recorded: 18th November 2026', 'entry_date', '18 November 2026'),
            ('Certificate issued: 19 November 2026', 'issue_date', '19 November 2026'),
            ('Certificate issued: 19November 2026', 'issue_date', '19 November 2026'),
            ('Reported sex: FEMALE', 'gender', 'FEMALE'),
            ('Registry reference: SERIAL 771903', 'certificate_reference_number', '771903'),
            ('Registry reference: SERIAL771903', 'certificate_reference_number', '771903'),
        )
        for line_text, field_name, expected_value in labels_and_values:
            with self.subTest(line_text=line_text):
                line = _OCRLine(
                    page_number=1,
                    text=line_text,
                    confidence=0.98,
                    box=(10, 10, 600, 32),
                    page_width=800,
                    page_height=1000,
                )
                candidate = self.provider._extract_fields([line])[field_name]
                self.assertEqual(candidate.value, expected_value)
                self.assertEqual(candidate.validation_status, 'valid')

        self.assertEqual(
            self.provider._parse_date('7 November, 2026').strftime('%Y-%m-%d'),
            '2026-11-07',
        )
        self.assertEqual(
            self.provider._parse_entry_date('18th November 2026').strftime('%Y-%m-%d'),
            '2026-11-18',
        )
        self.assertEqual(
            self.provider._parse_date('19November 2026').strftime('%Y-%m-%d'),
            '2026-11-19',
        )

    def test_issuing_authority_stops_at_adjacent_field_labels(self):
        cases = (
            ('Issued at: Kenema', None, None),
            ('Issued on: 28 Nov 2026', 'issue_date', '28 November 2026'),
            ('Issue date: 28 Nov 2026', 'issue_date', '28 November 2026'),
            ('Date issued: 28 Nov 2026', 'issue_date', '28 November 2026'),
            ('Place of death: Kenema', 'place_of_death', 'Kenema'),
            ('Reference number: C-442208', 'certificate_reference_number', 'C-442208'),
        )
        authority = 'Office of Vital Records - Kenema Civil Registry'

        for next_text, expected_field, expected_value in cases:
            with self.subTest(next_text=next_text):
                lines = [
                    _OCRLine(
                        1, f'Issuing authority: {authority}', 0.99,
                        (10, 10, 600, 30), 800, 1000,
                    ),
                    _OCRLine(
                        1, next_text, 0.99,
                        (10, 40, 600, 60), 800, 1000,
                    ),
                ]
                candidates = self.provider._extract_fields(lines)

                self.assertEqual(candidates['issuing_authority'].value, authority)
                self.assertNotIn(next_text.split(':', 1)[0], candidates['issuing_authority'].value)
                if expected_field is not None:
                    self.assertEqual(candidates[expected_field].value, expected_value)

    def test_multiline_authority_stops_at_boundary_with_reordered_fields(self):
        authority = 'Office of Vital Records Kenema Civil Registry'
        lines = [
            _OCRLine(
                1,
                'Issue date: 28 Nov 2026 | Issuing authority: Office of Vital Records',
                0.99,
                (10, 10, 700, 30),
                800,
                1000,
            ),
            _OCRLine(1, 'Kenema Civil Registry', 0.99, (10, 40, 420, 60), 800, 1000),
            _OCRLine(1, 'Issued at: Kenema', 0.99, (10, 70, 260, 90), 800, 1000),
        ]

        candidates = self.provider._extract_fields(lines)

        self.assertEqual(candidates['issuing_authority'].value, authority)
        self.assertNotIn('Issued at', candidates['issuing_authority'].recognized_text)
        self.assertEqual(candidates['issue_date'].value, '28 November 2026')

    def test_inline_geographic_components_keep_raw_ocr_and_city_candidate_separate(self):
        lines = [
            _OCRLine(1, 'Place of death', 0.99, (10, 10, 200, 30), 800, 1000),
            _OCRLine(1, 'Country: Sierra Leone', 0.98, (10, 40, 350, 60), 800, 1000),
            _OCRLine(1, 'Province: Eastern Province', 0.98, (10, 70, 350, 90), 800, 1000),
            _OCRLine(1, 'District: Kenema', 0.98, (10, 100, 350, 120), 800, 1000),
            _OCRLine(1, 'City: Kenema', 0.98, (10, 130, 350, 150), 800, 1000),
        ]

        candidates = self.provider._extract_fields(lines)
        components = self.provider._extract_place_of_death_components(lines)

        self.assertEqual(candidates['place_of_death'].value, 'Kenema')
        self.assertEqual(candidates['place_of_death'].recognized_text, 'City: Kenema')
        self.assertFalse(candidates['place_of_death'].needs_review)
        self.assertEqual(components['country_state']['value'], 'Sierra Leone')
        self.assertEqual(components['region']['value'], 'Eastern Province')
        self.assertEqual(components['district']['value'], 'Kenema')
        self.assertEqual(components['city']['value'], 'Kenema')
        self.assertEqual(
            components['region']['recognized_text'],
            'Province: Eastern Province',
        )

    def test_entry_number_prefers_same_row_over_farther_same_column_value(self):
        lines = [
            _OCRLine(
                page_number=1,
                text='Entry number:',
                confidence=0.99,
                box=(10, 10, 110, 20),
                page_width=1000,
                page_height=500,
            ),
            _OCRLine(
                page_number=1,
                text='E-42',
                confidence=0.99,
                box=(390, 10, 450, 20),
                page_width=1000,
                page_height=500,
            ),
            _OCRLine(
                page_number=1,
                text='123',
                confidence=0.99,
                box=(10, 110, 40, 120),
                page_width=1000,
                page_height=500,
            ),
        ]

        candidate = self.provider._extract_fields(lines)['entry_number']

        self.assertEqual(candidate.value, 'E-42')
        self.assertEqual(candidate.identification_method, 'right_of_label')

    def test_rightward_name_label_wins_over_neighboring_leftward_label(self):
        lines = [
            _OCRLine(
                page_number=1,
                text='Name',
                confidence=0.99,
                box=(10, 10, 110, 20),
                page_width=1000,
                page_height=500,
            ),
            _OCRLine(
                page_number=1,
                text='POPCAAN',
                confidence=0.99,
                box=(200, 10, 280, 20),
                page_width=1000,
                page_height=500,
            ),
            _OCRLine(
                page_number=1,
                text='Patronymic',
                confidence=0.99,
                box=(350, 10, 470, 20),
                page_width=1000,
                page_height=500,
            ),
            _OCRLine(
                page_number=1,
                text='DEVON',
                confidence=0.99,
                box=(550, 10, 620, 20),
                page_width=1000,
                page_height=500,
            ),
        ]

        candidates = self.provider._extract_fields(lines)

        self.assertEqual(candidates['deceased_first_name'].value, 'POPCAAN')
        self.assertEqual(candidates['deceased_middle_name'].value, 'DEVON')

    def test_wide_same_row_surname_value_is_associated_before_footer_label(self):
        lines = [
            _OCRLine(
                page_number=1,
                text='Surname',
                confidence=0.99,
                box=(176, 526, 288, 556),
                page_width=1400,
                page_height=2100,
            ),
            _OCRLine(
                page_number=1,
                text='KING',
                confidence=0.99,
                box=(769, 523, 838, 549),
                page_width=1400,
                page_height=2100,
            ),
            _OCRLine(
                page_number=1,
                text='(initials and surname)',
                confidence=0.99,
                box=(1021, 1799, 1254, 1823),
                page_width=1400,
                page_height=2100,
            ),
        ]

        candidate = self.provider._extract_fields(lines)['deceased_last_name']

        self.assertEqual(candidate.value, 'KING')
        self.assertEqual(candidate.validation_status, 'valid')

    def test_death_date_value_is_not_claimed_by_a_nearby_name_label(self):
        lines = [
            _OCRLine(
                page_number=1,
                text='Patronymic',
                confidence=0.99,
                box=(600, 10, 740, 20),
                page_width=1400,
                page_height=500,
            ),
            _OCRLine(
                page_number=1,
                text='Died on',
                confidence=0.99,
                box=(10, 50, 100, 60),
                page_width=1400,
                page_height=500,
            ),
            _OCRLine(
                page_number=1,
                text='02 November 2026',
                confidence=0.99,
                box=(500, 50, 650, 60),
                page_width=1400,
                page_height=500,
            ),
        ]

        candidates = self.provider._extract_fields(lines)

        self.assertEqual(candidates['date_of_death'].value, '02 November 2026')
        self.assertEqual(candidates['date_of_death'].validation_status, 'valid')

    def test_valid_surname_candidate_beats_invalid_inline_footer_match(self):
        lines = [
            _OCRLine(
                page_number=1,
                text='Surname',
                confidence=0.99,
                box=(10, 10, 110, 20),
                page_width=1000,
                page_height=500,
            ),
            _OCRLine(
                page_number=1,
                text='KING',
                confidence=0.99,
                box=(300, 10, 370, 20),
                page_width=1000,
                page_height=500,
            ),
            _OCRLine(
                page_number=1,
                text='(initials and surname)',
                confidence=0.99,
                box=(10, 110, 250, 120),
                page_width=1000,
                page_height=500,
            ),
        ]

        candidate = self.provider._extract_fields(lines)['deceased_last_name']

        self.assertEqual(candidate.value, 'KING')
        self.assertEqual(candidate.validation_status, 'valid')

    def test_date_words_are_not_accepted_as_entry_numbers(self):
        for value in ('day of', 'November', 'year'):
            with self.subTest(value=value):
                status, reason = self.provider._validate_field_value(
                    'entry_number',
                    value,
                )
                self.assertEqual(status, 'invalid')
                self.assertEqual(
                    reason,
                    (
                        'document_caption_not_identifier'
                        if value == 'November'
                        else 'document_caption_not_value'
                    ),
                )

        with self.assertRaises(OCRConfigurationError) as ctx:
            LocalDocumentIntelligenceProvider(
                OCRConfig(
                    **{
                        **self.config.__dict__,
                        'local_field_label_synonyms': {'unknown_field': ['custom label']},
                    },
                ),
            )
        self.assertEqual(ctx.exception.error_code, 'INVALID_LOCAL_FIELD_LABEL_SYNONYMS')

    def test_caption_text_and_parenthetical_labels_are_not_field_values(self):
        for value in ('(signature)', 'surname)', 'city, village)', 'day of'):
            with self.subTest(value=value):
                status, reason = self.provider._validate_field_value(
                    'deceased_first_name',
                    value,
                )
                self.assertEqual(status, 'invalid')
                self.assertEqual(reason, 'document_caption_not_value')

        cases = (
            ('Name', '(signature)', 'deceased_first_name'),
            ('Name', 'day of', 'deceased_first_name'),
            ('Place of death', 'city, village)', 'place_of_death'),
            ('Surname)', None, 'deceased_last_name'),
        )
        for label, caption, field_name in cases:
            with self.subTest(label=label, caption=caption):
                lines = [
                    _OCRLine(
                        page_number=1,
                        text=label,
                        confidence=0.99,
                        box=(10, 10, 150, 20),
                        page_width=1000,
                        page_height=500,
                    ),
                ]
                if caption is not None:
                    lines.append(_OCRLine(
                        page_number=1,
                        text=caption,
                        confidence=0.99,
                        box=(200, 10, 350, 20),
                        page_width=1000,
                        page_height=500,
                    ))
                self.assertNotIn(field_name, self.provider._extract_fields(lines))

    def test_inline_sentence_values_join_same_row_boxes_and_split_entry_date_rows(self):
        source_rows = (
            ('whereof a relevant entry No.', (10, 10, 260, 20)),
            ('875', (300, 10, 340, 20)),
            ('was made on the', (400, 10, 550, 20)),
            ('04', (600, 10, 620, 20)),
            ('day of', (10, 30, 70, 40)),
            ('November', (100, 30, 180, 40)),
            ('month', (190, 30, 240, 40)),
            ('2026', (250, 30, 290, 40)),
            ('year', (300, 30, 340, 40)),
            ('Died on', (10, 50, 80, 60)),
            ('02', (100, 50, 120, 60)),
            ('November', (130, 50, 210, 60)),
            ('2026', (220, 50, 260, 60)),
            ('at the age of', (10, 70, 130, 80)),
            ('48', (150, 70, 170, 80)),
        )
        lines = [
            _OCRLine(
                page_number=1,
                text=text,
                confidence=0.99,
                box=box,
                page_width=1000,
                page_height=500,
            )
            for text, box in source_rows
        ]

        candidates = self.provider._extract_fields(lines)

        self.assertEqual(candidates['entry_number'].value, '875')
        self.assertEqual(candidates['entry_number'].identification_method, 'inline_row_value')
        self.assertEqual(
            candidates['entry_date'].value,
            '04 November 2026',
        )
        self.assertEqual(candidates['entry_date'].identification_method, 'inline_row_value')
        self.assertEqual(
            candidates['entry_date'].recognized_text,
            'the 04 day of November month 2026 year',
        )
        self.assertEqual(
            self.provider._validate_field_value(
                'entry_date',
                'the 04 day of November month 2026 year',
            )[0],
            'valid',
        )
        self.assertEqual(
            self.provider._validate_field_value(
                'entry_date',
                'the entry date was made on 04 November 2026',
            )[0],
            'invalid',
        )
        self.assertEqual(candidates['date_of_death'].value, '02 November 2026')
        self.assertEqual(candidates['age_at_death'].value, '48')

    def test_paddle_result_retains_confidence_and_box(self):
        import numpy as np

        engine = MagicMock()
        engine.predict.return_value = [
            SimpleNamespace(json={
                'res': {
                    'rec_texts': ['Date of death: 2025-03-04'],
                    'rec_scores': [0.91],
                    'rec_polys': [[[10, 5], [90, 5], [90, 20], [10, 20]]],
                },
            }),
        ]
        self.provider._paddle_engine = engine

        lines = self.provider._run_paddle(np.zeros((100, 100, 3), dtype=np.uint8), 2)

        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0].text, 'Date of death: 2025-03-04')
        self.assertEqual(lines[0].confidence, 0.91)
        self.assertEqual(lines[0].box, (10, 5, 90, 20))
        self.assertEqual(lines[0].page_number, 2)

    def test_tesseract_timeout_is_sanitized(self):
        import numpy as np

        with patch(
            'pytesseract.image_to_data',
            side_effect=RuntimeError('Tesseract process timeout'),
        ):
            with self.assertRaises(OCRTimeoutError) as ctx:
                self.provider._run_tesseract(
                    np.zeros((50, 50, 3), dtype=np.uint8),
                    (5, 5, 30, 30),
                )
        self.assertEqual(ctx.exception.error_code, 'LOCAL_TESSERACT_TIMEOUT')
        self.assertNotIn('sensitive', str(ctx.exception))

    def test_extraction_preserves_provenance_and_marks_conflicts_and_uncertainty(self):
        lines = [
            SimpleNamespace(
                page_number=1, text='Full Name: Jane Doe', confidence=0.60,
                box=(5, 5, 95, 20), page_width=100, page_height=100,
            ),
            SimpleNamespace(
                page_number=1, text='Date of birth: 01/02/1980', confidence=0.95,
                box=(5, 25, 95, 40), page_width=100, page_height=100,
            ),
            SimpleNamespace(
                page_number=1, text='Date of death: 03/04/2025', confidence=0.90,
                box=(5, 45, 95, 60), page_width=100, page_height=100,
            ),
            SimpleNamespace(
                page_number=1, text='Certificate number: DC-1234', confidence=0.80,
                box=(5, 65, 95, 80), page_width=100, page_height=100,
            ),
        ]
        self.provider._load_pages = MagicMock(return_value=[object()])
        self.provider._preprocess_image = MagicMock(side_effect=lambda image: image)
        self.provider._run_paddle = MagicMock(return_value=lines)
        secondary_lines = [
            SimpleNamespace(
                page_number=1, text='Full Name: Jane Doe', confidence=0.9,
                box=(5, 5, 95, 20), page_width=100, page_height=100,
            ),
            SimpleNamespace(
                page_number=1, text='Date of birth: 01/02/1980', confidence=0.9,
                box=(5, 25, 95, 40), page_width=100, page_height=100,
            ),
            SimpleNamespace(
                page_number=1, text='Date of death: 04/03/2025', confidence=0.9,
                box=(5, 45, 95, 60), page_width=100, page_height=100,
            ),
            SimpleNamespace(
                page_number=1, text='Certificate number: DC-1234', confidence=0.9,
                box=(5, 65, 95, 80), page_width=100, page_height=100,
            ),
        ]
        self.provider._run_tesseract_page = MagicMock(return_value=secondary_lines)

        result = self.provider.analyze_death_certificate(
            io.BytesIO(b'\x89PNG\r\n\x1a\ncontent'),
            'image/png',
            'synthetic.png',
        )

        self.assertTrue(result.is_successful)
        self.assertEqual(result.extracted_data.deceased_name, 'Jane Doe')
        self.assertEqual(result.extracted_data.date_of_death, '03 April 2025')
        self.assertIsNone(result.extracted_data.cause_of_death)
        self.assertIsNone(result.extracted_data.raw_summary)
        self.assertEqual(result.field_results['date_of_death']['status'], 'needs_review')
        self.assertEqual(
            result.field_results['date_of_death']['secondary']['value'],
            '04 March 2025',
        )
        self.assertEqual(result.field_results['deceased_name']['status'], 'low_confidence')
        self.assertEqual(result.field_results['date_of_birth']['status'], 'extracted')
        self.assertEqual(result.field_results['registration_date']['status'], 'unavailable')
        self.assertEqual(result.field_results['date_of_birth']['source']['page_number'], 1)
        self.assertIn('bounding_box', result.field_results['date_of_birth']['source'])
        self.assertIn('deceased_name', result.confidence_data.low_confidence_fields)
        self.assertEqual(result.raw_metadata['page_count'], 1)

    def test_split_names_and_entry_number_remain_distinct(self):
        lines = [
            SimpleNamespace(
                page_number=1, text='First Name: Amina', confidence=0.92,
                box=(5, 5, 95, 20), page_width=100, page_height=100,
            ),
            SimpleNamespace(
                page_number=1, text='Middle Name: K.', confidence=0.88,
                box=(5, 25, 95, 40), page_width=100, page_height=100,
            ),
            SimpleNamespace(
                page_number=1, text='Surname: Kamara', confidence=0.94,
                box=(5, 45, 95, 60), page_width=100, page_height=100,
            ),
            SimpleNamespace(
                page_number=1, text='Entry Number: E-1204', confidence=0.91,
                box=(5, 65, 95, 80), page_width=100, page_height=100,
            ),
        ]
        self.provider._load_pages = MagicMock(return_value=[object()])
        self.provider._preprocess_image = MagicMock(side_effect=lambda image: image)
        self.provider._run_paddle = MagicMock(return_value=lines)
        self.provider._run_tesseract_page = MagicMock(return_value=lines)

        result = self.provider.analyze_death_certificate(
            io.BytesIO(b'\xff\xd8\xffcontent'),
            'image/jpeg',
        )

        self.assertEqual(result.extracted_data.deceased_name, 'Amina K. Kamara')
        self.assertEqual(result.extracted_data.entry_number, 'E-1204')
        self.assertIsNone(result.extracted_data.registration_number)
        self.assertEqual(
            len(result.field_results['deceased_name']['source']['components']),
            3,
        )

    def test_layout_independent_association_preserves_schema_and_provenance(self):
        layout_variants = (
            [
                ('Full name: Ada Lovelace', (5, 5, 205, 20)),
                ('Date of death: 09 April 2025', (5, 30, 230, 45)),
                ('Age at death: 36', (5, 55, 110, 70)),
                ('Entry number: E-42', (5, 80, 145, 95)),
            ],
            [
                ('Name of deceased', (20, 5, 150, 20)),
                ('Ada Lovelace', (20, 25, 180, 40)),
                ('Death date', (280, 5, 370, 20)),
                ('09 April 2025', (280, 25, 400, 40)),
                ('Age at time of death', (20, 60, 180, 75)),
                ('36', (20, 80, 45, 95)),
                ('Entry no', (280, 60, 350, 75)),
                ('E-42', (280, 80, 330, 95)),
            ],
        )
        observed_fields = []
        for layout in layout_variants:
            lines = [
                SimpleNamespace(
                    page_number=1,
                    text=text,
                    confidence=0.93,
                    box=box,
                    page_width=500,
                    page_height=150,
                )
                for text, box in layout
            ]
            self.provider._load_pages = MagicMock(return_value=[object()])
            self.provider._preprocess_image = MagicMock(side_effect=lambda image: image)
            self.provider._run_paddle = MagicMock(return_value=lines)
            self.provider._run_tesseract_page = MagicMock(return_value=lines)

            result = self.provider.analyze_death_certificate(
                io.BytesIO(b'\x89PNG\r\n\x1a\nsynthetic'),
                'image/png',
            )
            observed_fields.append({
                'deceased_name': result.extracted_data.deceased_name,
                'date_of_death': result.extracted_data.date_of_death,
                'age_at_death': result.extracted_data.age_at_death,
                'entry_number': result.extracted_data.entry_number,
            })
            for field_name in observed_fields[-1]:
                source = result.field_results[field_name]['source']
                self.assertEqual(source['page_number'], 1)
                self.assertIn('bounding_box', source)
                self.assertIn('label_bounding_box', source)
                self.assertIn('identification_method', result.field_results[field_name])
                self.assertEqual(result.field_results[field_name]['validation_status'], 'valid')

        self.assertEqual(observed_fields[0], observed_fields[1])
        self.assertEqual(
            observed_fields[0],
            {
                'deceased_name': 'Ada Lovelace',
                'date_of_death': '09 April 2025',
                'age_at_death': '36',
                'entry_number': 'E-42',
            },
        )

    def test_sample_like_mixed_labels_and_multiline_values_extract_consistently(self):
        source_rows = [
            ('Surname KING', (50, 10, 250, 25)),
            ('name POPCAAN patronymic DEVON', (50, 30, 550, 45)),
            ('Date of birth 14 March 1978 Sex MALE', (50, 50, 550, 65)),
            ('died on 02 November 2026', (50, 70, 360, 85)),
            ('at the age of 48 Cause of death Natural Causes (ICD-10: I21.9)', (50, 90, 900, 105)),
            ('whereof a relevant entry No. 875 was made on the 04', (50, 110, 800, 125)),
            ('day of November month 2026 year', (250, 130, 650, 145)),
            ('Place of death Sierra Leone', (50, 150, 500, 165)),
            ('state,', (100, 170, 160, 185)),
            ('Western Area', (300, 190, 500, 205)),
            ('region,', (100, 210, 160, 225)),
            ('Freetown', (300, 230, 500, 245)),
            ('district,', (100, 250, 160, 265)),
            ('city of Freetown', (300, 270, 500, 285)),
            ('city, village', (100, 290, 200, 305)),
            ('Place of state registration Department of Civil Registry Office of Freetown', (50, 320, 900, 335)),
            ('name of civil', (100, 340, 250, 355)),
            ('City Department of Justice', (300, 360, 600, 375)),
            ('State body that issued the certificate Department of Civil Registry Office of Freetown', (50, 390, 950, 405)),
            ('name of civil', (100, 410, 250, 425)),
            ('Freetown City Department of Justice', (300, 430, 650, 445)),
            ('Issue date 05 November 2026', (50, 460, 450, 475)),
            ('Series X-XX No. 849201', (300, 490, 650, 505)),
        ]
        lines = [
            SimpleNamespace(
                page_number=1,
                text=text,
                confidence=0.93,
                box=box,
                page_width=1000,
                page_height=1000,
            )
            for text, box in source_rows
        ]
        self.provider._load_pages = MagicMock(return_value=[object()])
        self.provider._preprocess_image = MagicMock(side_effect=lambda image: image)
        self.provider._run_paddle = MagicMock(return_value=lines)
        self.provider._run_tesseract_page = MagicMock(return_value=lines)
        result = self.provider.analyze_death_certificate(
            io.BytesIO(b'\x89PNG\r\n\x1a\nsynthetic'),
            'image/png',
        )

        self.assertEqual(result.extracted_data.deceased_name, 'POPCAAN DEVON KING')
        self.assertEqual(result.extracted_data.date_of_birth, '14 March 1978')
        self.assertEqual(result.extracted_data.date_of_death, '02 November 2026')
        self.assertEqual(result.extracted_data.deceased_first_name, 'POPCAAN')
        self.assertEqual(result.extracted_data.deceased_middle_name, 'DEVON')
        self.assertEqual(result.extracted_data.gender, 'MALE')
        self.assertEqual(result.extracted_data.age_at_death, '48')
        self.assertEqual(result.extracted_data.entry_number, '875')
        self.assertEqual(result.extracted_data.entry_date, '04 November 2026')
        self.assertEqual(result.extracted_data.place_of_death, 'Freetown')
        self.assertEqual(
            result.extracted_data.place_of_death_components,
            {
                'country_state': 'Sierra Leone',
                'region': 'Western Area',
                'district': 'Freetown',
                'city': 'Freetown',
            },
        )
        self.assertEqual(result.extracted_data.issue_date, '05 November 2026')
        self.assertEqual(result.extracted_data.certificate_reference_number, '849201')
        self.assertNotIn('Natural Causes', str(result.field_results))

    def test_replay_saved_paddle_layout_fixture(self):
        fixture_path = os.environ.get('LOCAL_OCR_PADDLE_LAYOUT_FIXTURE')
        fixture_paths = (
            [Path(fixture_path)]
            if fixture_path
            else [
                path
                for path in sorted(
                    (Path(__file__).parent / 'tests' / 'fixtures' / 'local_ocr').glob('*.json'),
                )
                if isinstance(
                    json.loads(path.read_text(encoding='utf-8')).get('page_number'),
                    int,
                )
            ]
        )
        if not fixture_paths:
            self.skipTest('No captured Paddle layout fixtures are available.')

        expected_page_one = {
            'age_at_death': '48',
            'date_of_birth': '14 March 1978',
            'date_of_death': '02 November 2026',
            'deceased_name': 'POPCAAN DEVON KING',
            'deceased_first_name': 'POPCAAN',
            'deceased_middle_name': 'DEVON',
            'deceased_last_name': 'KING',
            'entry_number': '875',
            'entry_date': '04 November 2026',
            'gender': 'MALE',
            'place_of_death': 'Freetown',
            'issue_date': '05 November 2026',
            'issuing_authority': (
                'Department of Civil Registry Office of Freetown City Department of Justice'
            ),
            'certificate_reference_number': '849201',
        }
        specimen_lines = {}
        for path in fixture_paths:
            fixture = json.loads(path.read_text(encoding='utf-8'))
            page_number = fixture.get('page_number')
            self.assertIsInstance(page_number, int)
            self.assertNotIn('cause', json.dumps(fixture).casefold())
            lines = [
                _OCRLine(
                    page_number=page_number,
                    text=item['text'],
                    confidence=item.get('confidence'),
                    box=tuple(item['box']),
                    page_width=fixture['page_width'],
                    page_height=fixture['page_height'],
                )
                for item in fixture['lines']
            ]
            specimen_name = fixture.get('synthetic_specimen', path.name)
            specimen_lines.setdefault(specimen_name, {})[page_number] = lines
            label_matches = [
                {
                    'line_index': index,
                    'field': field_name,
                    'label': label,
                    'start': start,
                    'end': end,
                }
                for index, line in enumerate(lines)
                for field_name, label, start, end in self.provider._find_label_matches(line.text)
                if field_name is not None
            ]
            candidates = self.provider._extract_fields(lines)
            name_parts = [
                candidates.get(field_name)
                for field_name in (
                    'deceased_first_name',
                    'deceased_middle_name',
                    'deceased_last_name',
                )
            ]
            combined_name = None
            if all(
                candidate is not None
                and candidate.validation_status == 'valid'
                and not candidate.needs_review
                for candidate in name_parts
            ):
                combined_name = ' '.join(candidate.value for candidate in name_parts)

            machine_readable_zone = self.provider._extract_machine_readable_zone(lines)
            mrz_candidates = machine_readable_zone.pop('candidates')
            fields = {}
            for field_name in (
                'deceased_name',
                'deceased_first_name',
                'deceased_middle_name',
                'deceased_last_name',
                'date_of_birth',
                'date_of_death',
                'gender',
                'age_at_death',
                'entry_number',
                'entry_date',
                'place_of_death',
                'issue_date',
                'issuing_authority',
                'certificate_reference_number',
            ):
                candidate = candidates.get(field_name)
                if candidate is None:
                    fields[field_name] = {
                        'value': combined_name if field_name == 'deceased_name' else None,
                        'status': (
                            'derived_from_name_components'
                            if field_name == 'deceased_name' and combined_name
                            else 'unavailable'
                        ),
                        'recognized_text': None,
                        'identification_method': None,
                        'matched_label': None,
                    }
                    continue
                status = (
                    'needs_review'
                    if candidate.needs_review or candidate.validation_status != 'valid'
                    else 'extracted'
                )
                fields[field_name] = {
                    'value': candidate.value if status == 'extracted' else None,
                    'candidate': candidate.value,
                    'status': status,
                    'recognized_text': candidate.recognized_text,
                    'identification_method': candidate.identification_method,
                    'matched_label': candidate.matched_label or None,
                    'validation_reason': candidate.validation_reason,
                    'alternatives': list(candidate.alternatives),
                }

            print(json.dumps({
                'synthetic_specimen': fixture.get('synthetic_specimen', path.name),
                'page_number': page_number,
                'label_matches': label_matches,
                'fields': fields,
                'machine_readable_zone': {
                    **machine_readable_zone,
                    'candidates': {
                        field_name: self.provider._serialize_candidate(
                            candidate,
                            'paddleocr_mrz',
                        )
                        for field_name, candidate in mrz_candidates.items()
                    },
                },
            }, ensure_ascii=False, sort_keys=True))

            if any('<' in line.text for line in lines):
                self.assertEqual(machine_readable_zone['status'], 'supplementary_parsed')
                self.assertEqual(
                    machine_readable_zone['check_digit_validation'],
                    'not_defined_by_specimen',
                )
                if page_number == 2:
                    self.assertEqual(
                        mrz_candidates['certificate_reference_number'].value,
                        '849201',
                    )
                    self.assertEqual(
                        mrz_candidates['date_of_birth'].value,
                        '1978-03-14',
                    )
                    self.assertEqual(
                        mrz_candidates['date_of_death'].value,
                        '2026-11-02',
                    )
                    self.assertEqual(mrz_candidates['gender'].value, 'male')
            if path.name == 'specimen_a_page1.json':
                for field_name, expected_value in expected_page_one.items():
                    self.assertEqual(fields[field_name]['value'], expected_value)
                self.assertEqual(
                    fields['entry_date']['recognized_text'],
                    'the 04 day of November month 2026 year',
                )
                self.assertEqual(
                    fields['place_of_death']['recognized_text'],
                    'city of Freetown',
                )
                self.assertEqual(
                    candidates['issuing_authority'].label_line.text,
                    'State body that issued the certificate',
                )
                self.assertEqual(
                    candidates['certificate_reference_number'].matched_label,
                    'Series',
                )
                for field_name, field_result in fields.items():
                    if field_result['status'] != 'extracted':
                        continue
                    value = field_result['value'].casefold()
                    self.assertNotIn('day of', value, field_name)
                    self.assertNotIn('month', value, field_name)
                    self.assertNotIn('year', value, field_name)

        if not fixture_path:
            for specimen_name, page_lines in specimen_lines.items():
                self.provider._load_pages = MagicMock(
                    return_value=[object() for _ in sorted(page_lines)],
                )
                self.provider._preprocess_image = MagicMock(side_effect=lambda image: image)
                self.provider._run_paddle = MagicMock(
                    side_effect=lambda image, page_number: page_lines[page_number],
                )
                self.provider._run_tesseract_page = MagicMock(return_value=[])
                analysis = self.provider.analyze_death_certificate(
                    io.BytesIO(b'%PDF-1.4 synthetic'),
                    'application/pdf',
                    specimen_name,
                )
                self.assertEqual(
                    analysis.extracted_data.certificate_reference_number,
                    '849201',
                    specimen_name,
                )
                self.assertEqual(
                    analysis.extracted_data.death_certificate_number,
                    '849201',
                    specimen_name,
                )
                self.assertEqual(
                    analysis.extracted_data.place_of_death_components,
                    {
                        'country_state': 'Sierra Leone',
                        'region': 'Western Area',
                        'district': 'Freetown',
                        'city': 'Freetown',
                    },
                    specimen_name,
                )
                reference_result = analysis.field_results['certificate_reference_number']
                self.assertEqual(reference_result['matched_label'], 'Series')
                self.assertEqual(reference_result['source']['engine'], 'paddleocr')
                self.assertIn('bounding_box', reference_result['source'])
                self.assertIn('label_bounding_box', reference_result['source'])
                self.assertIn('identification_method', reference_result)
                if '(1).pdf' in specimen_name:
                    self.assertEqual(
                        analysis.field_results['certificate_reference_number']['source'][
                            'page_number'
                        ],
                        2,
                    )

    def test_invalid_ambiguous_values_and_cause_of_death_are_not_extracted(self):
        cases = [
            (
                'Age: of',
                'age_at_death',
                'needs_review',
            ),
            (
                'Entry number: !!!',
                'entry_number',
                'needs_review',
            ),
            (
                'Date of death: Tomorrow',
                'date_of_death',
                'needs_review',
            ),
        ]
        lines = [
            SimpleNamespace(
                page_number=1,
                text=text,
                confidence=0.99,
                box=(5, index * 25 + 5, 180, index * 25 + 20),
                page_width=300,
                page_height=120,
            )
            for index, (text, _, _) in enumerate(cases)
        ]
        self.provider._load_pages = MagicMock(return_value=[object()])
        self.provider._preprocess_image = MagicMock(side_effect=lambda image: image)
        self.provider._run_paddle = MagicMock(return_value=lines)
        self.provider._run_tesseract_page = MagicMock(return_value=lines)
        result = self.provider.analyze_death_certificate(
            io.BytesIO(b'\x89PNG\r\n\x1a\nsynthetic'),
            'image/png',
        )

        for _, field_name, expected_status in cases:
            self.assertIsNone(getattr(result.extracted_data, field_name))
            self.assertEqual(result.field_results[field_name]['status'], expected_status)
            self.assertIsNone(result.field_results[field_name]['value'])

        age_with_cause = SimpleNamespace(
            page_number=1,
            text='At the age of 48 Cause of death: Natural causes',
            confidence=0.97,
            box=(5, 5, 290, 20),
            page_width=300,
            page_height=120,
        )
        self.provider._run_paddle = MagicMock(return_value=[age_with_cause])
        self.provider._run_tesseract_page = MagicMock(return_value=[age_with_cause])
        result = self.provider.analyze_death_certificate(
            io.BytesIO(b'\x89PNG\r\n\x1a\nsynthetic'),
            'image/png',
        )
        self.assertEqual(result.extracted_data.age_at_death, '48')
        self.assertIsNone(result.extracted_data.cause_of_death)
        self.assertNotIn('Natural causes', str(result.field_results))

    def test_close_spatial_candidates_are_marked_for_human_review(self):
        lines = [
            SimpleNamespace(
                page_number=1, text='Date of death', confidence=0.95,
                box=(100, 50, 190, 65), page_width=300, page_height=150,
            ),
            SimpleNamespace(
                page_number=1, text='04 March 2025', confidence=0.98,
                box=(45, 50, 95, 65), page_width=300, page_height=150,
            ),
            SimpleNamespace(
                page_number=1, text='05 March 2025', confidence=0.98,
                box=(195, 50, 245, 65), page_width=300, page_height=150,
            ),
        ]
        candidates = self.provider._extract_fields(lines)
        self.assertTrue(candidates['date_of_death'].needs_review)
        self.assertEqual(
            set(candidates['date_of_death'].alternatives),
            {'04 March 2025', '05 March 2025'},
        )

    def test_custom_machine_readable_zone_is_supplementary(self):
        lines = [
            SimpleNamespace(
                page_number=2,
                text='DCSLEDOE<<ALICE<MARIE<<<<<<<<<<<<<<<<<<<<',
                confidence=0.94,
                box=(5, 5, 290, 20),
                page_width=400,
                page_height=200,
            ),
            SimpleNamespace(
                page_number=2,
                text='DC123456<7SLE9001019F2501013<<<<<<<<<<<<04',
                confidence=0.92,
                box=(5, 25, 290, 40),
                page_width=400,
                page_height=200,
            ),
        ]
        result = self.provider._extract_machine_readable_zone(lines)
        candidates = result.pop('candidates')
        self.assertTrue(result['detected'])
        self.assertEqual(result['status'], 'supplementary_parsed')
        self.assertEqual(result['pages'], [2])
        self.assertEqual(result['format'], 'custom_verification_zone_unverified')
        self.assertEqual(result['check_digit_validation'], 'not_defined_by_specimen')
        self.assertEqual(candidates['deceased_name'].value, 'ALICE MARIE DOE')
        self.assertEqual(candidates['certificate_reference_number'].value, '123456')
        self.assertEqual(candidates['gender'].value, 'female')
        self.assertEqual(candidates['date_of_birth'].value, '1990-01-01')
        self.assertEqual(candidates['date_of_death'].value, '2025-01-01')

    def test_reference_number_synonyms_and_distinct_layouts(self):
        cases = (
            (
                'Certificate No. ZX-4081',
                (600, 40, 900, 60),
                'Certificate No',
                'ZX-4081',
            ),
            (
                'Serial Number',
                (80, 110, 220, 130),
                'Serial Number',
                '76A-901',
            ),
            (
                'Reference No: DOC-57204',
                (450, 210, 760, 230),
                'Reference No',
                'DOC-57204',
            ),
            (
                'Series X-XX No. 315820',
                (100, 320, 420, 340),
                'Series',
                '315820',
            ),
        )
        for label_text, label_box, expected_label, expected_value in cases:
            with self.subTest(label=label_text):
                lines = [
                    SimpleNamespace(
                        page_number=1,
                        text=label_text,
                        confidence=0.98,
                        box=label_box,
                        page_width=1200,
                        page_height=800,
                    ),
                ]
                if label_text == 'Serial Number':
                    lines.append(SimpleNamespace(
                        page_number=1,
                        text=expected_value,
                        confidence=0.97,
                        box=(85, 137, 210, 157),
                        page_width=1200,
                        page_height=800,
                    ))
                candidate = self.provider._extract_fields(lines)[
                    'certificate_reference_number'
                ]
                self.assertEqual(candidate.value, expected_value)
                self.assertEqual(candidate.matched_label, expected_label)

    def test_custom_machine_readable_zone_rejects_malformed_fields(self):
        lines = [
            SimpleNamespace(
                page_number=2,
                text='DCSLEDOE<<ALICE<MARIE<<<<<<<<<<<<<<<<<<<<',
                confidence=0.94,
                box=(5, 5, 290, 20),
                page_width=400,
                page_height=200,
            ),
            SimpleNamespace(
                page_number=2,
                text='DC123456<7SLE7813329Q2611028<<<<<<<<<<<<04',
                confidence=0.92,
                box=(5, 25, 290, 40),
                page_width=400,
                page_height=200,
            ),
        ]
        result = self.provider._extract_machine_readable_zone(lines)
        candidates = result['candidates']
        self.assertEqual(candidates['certificate_reference_number'].value, '123456')
        self.assertNotIn('date_of_birth', candidates)
        self.assertNotIn('gender', candidates)
        self.assertEqual(candidates['date_of_death'].value, '2026-11-02')

    def test_mrz_disagreement_flags_visual_result_without_overriding_it(self):
        lines = [
            SimpleNamespace(
                page_number=1, text='Certificate No: 999999', confidence=0.97,
                box=(20, 20, 250, 40), page_width=500, page_height=300,
            ),
            SimpleNamespace(
                page_number=2,
                text='DCSLEDOE<<ALICE<MARIE<<<<<<<<<<<<<<<<<<<<',
                confidence=0.94,
                box=(5, 5, 290, 20),
                page_width=400,
                page_height=200,
            ),
            SimpleNamespace(
                page_number=2,
                text='DC123456<7SLE9001019F2501013<<<<<<<<<<<<04',
                confidence=0.92,
                box=(5, 25, 290, 40),
                page_width=400,
                page_height=200,
            ),
        ]
        self.provider._load_pages = MagicMock(return_value=[object(), object()])
        self.provider._preprocess_image = MagicMock(side_effect=lambda image: image)
        self.provider._run_paddle = MagicMock(
            side_effect=lambda image, page_number: [
                line for line in lines if line.page_number == page_number
            ],
        )
        self.provider._run_tesseract_page = MagicMock(return_value=[])
        result = self.provider.analyze_death_certificate(
            io.BytesIO(b'%PDF-1.4 synthetic'),
            'application/pdf',
        )
        reference_result = result.field_results['certificate_reference_number']
        self.assertEqual(result.extracted_data.certificate_reference_number, '999999')
        self.assertEqual(reference_result['status'], 'needs_review')
        self.assertEqual(reference_result['supplementary']['value'], '123456')

    def test_supported_formats_are_routed_to_existing_page_loader(self):
        cases = (
            (b'%PDF-1.4 test', 'application/pdf'),
            (b'\xff\xd8\xfftest', 'image/jpeg'),
            (b'\x89PNG\r\n\x1a\ntest', 'image/png'),
        )
        for content, media_type in cases:
            with self.subTest(media_type=media_type):
                self.provider._load_pages = MagicMock(return_value=[object()])
                self.provider._preprocess_image = MagicMock(side_effect=lambda image: image)
                self.provider._run_paddle = MagicMock(return_value=[])
                self.provider._run_tesseract_page = MagicMock(return_value=[])
                result = self.provider.analyze_death_certificate(io.BytesIO(content), media_type)
                self.assertTrue(result.is_successful)

    def test_corrupted_image_is_rejected_without_exposing_document_data(self):
        with self.assertRaises(UnsupportedDocumentTypeError) as ctx:
            self.provider.analyze_death_certificate(
                io.BytesIO(b'not an image'),
                'image/jpeg',
                'private-name.jpg',
            )
        self.assertEqual(ctx.exception.error_code, 'CORRUPTED_DOCUMENT')
        self.assertNotIn('private-name', str(ctx.exception))

    def test_pdf_page_is_rendered_within_pixel_limit(self):
        pages = self.provider._load_pages(PDF_BYTES, 'application/pdf')
        self.assertEqual(len(pages), 1)
        self.assertLessEqual(pages[0].shape[0] * pages[0].shape[1], self.config.local_max_pixels)

    def test_jpeg_and_png_are_decoded_without_modifying_the_source_bytes(self):
        for image_format, media_type in (('JPEG', 'image/jpeg'), ('PNG', 'image/png')):
            with self.subTest(media_type=media_type):
                original = io.BytesIO()
                Image.new('RGB', (64, 48), color='white').save(original, format=image_format)
                content = original.getvalue()
                pages = self.provider._load_pages(content, media_type)
                self.assertEqual(len(pages), 1)
                self.assertEqual(pages[0].shape[:2], (48, 64))
                self.assertEqual(content, original.getvalue())


@unittest.skipUnless(
    os.environ.get('RUN_LOCAL_OCR_WORKER_INTEGRATION') == '1',
    'Set RUN_LOCAL_OCR_WORKER_INTEGRATION=1 with synthetic PDF paths to run real local OCR.',
)
class LocalOCRWorkerIntegrationTests(BaseOCRTestCase):
    def test_worker_processes_only_isolated_synthetic_specimens(self):
        specimen_paths = [
            Path(path.strip().strip('"'))
            for path in os.environ.get('LOCAL_OCR_SYNTHETIC_SPECIMEN_PATHS', '').split(os.pathsep)
            if path.strip()
        ]
        if not specimen_paths or any(not path.is_file() for path in specimen_paths):
            self.skipTest('Provide one or more existing synthetic certificate PDF paths.')

        source_hashes = {}
        evidence_records = []
        for path in specimen_paths:
            content = path.read_bytes()
            specimen_text = '\n'.join(
                page.extract_text() or ''
                for page in PdfReader(io.BytesIO(content)).pages
            ).upper()
            self.assertIn('SPECIMEN FOR OCR VERIFICATION ONLY', specimen_text)
            source_hashes[path] = hashlib.sha256(content).hexdigest()
            upload = SimpleUploadedFile(path.name, content, content_type='application/pdf')
            evidence = upload_evidence(
                case=self.case,
                actor=self.claimant,
                upload_file=upload,
                evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE,
                description='Synthetic OCR integration specimen',
            )
            evidence_records.append(evidence)

        self.assertEqual(
            DeathCertificateOCRRecord.objects.filter(
                evidence__in=evidence_records,
                status=DeathCertificateOCRRecord.Status.PENDING,
            ).count(),
            len(evidence_records),
        )
        real_factory = get_ocr_provider
        providers = []

        def capture_provider(*args, **kwargs):
            provider = real_factory(*args, **kwargs)
            provider._integration_rendered_pages = []
            provider._integration_memory_samples = []
            original_load_pages = provider._load_pages
            original_analyze = provider.analyze_death_certificate

            def capture_rendered_pages(content, media_type):
                pages = original_load_pages(content, media_type)
                provider._integration_rendered_pages.append([
                    {
                        'width': int(page.shape[1]),
                        'height': int(page.shape[0]),
                        'pixels': int(page.shape[1] * page.shape[0]),
                    }
                    for page in pages
                ])
                return pages

            try:
                import psutil

                process = psutil.Process()
            except ImportError:
                process = None

            def capture_analysis(*analysis_args, **analysis_kwargs):
                before = process.memory_info() if process is not None else None
                result = original_analyze(*analysis_args, **analysis_kwargs)
                after = process.memory_info() if process is not None else None
                provider._integration_memory_samples.append({
                    'rss_bytes_before': before.rss if before else None,
                    'rss_bytes_after': after.rss if after else None,
                    'peak_working_set_bytes_after': (
                        getattr(after, 'peak_wset', None) if after else None
                    ),
                })
                return result

            provider._load_pages = capture_rendered_pages
            provider.analyze_death_certificate = capture_analysis
            providers.append(provider)
            return provider

        with override_settings(AI_OCR_PROVIDER='local'):
            with patch(
                'apps.ai_services.management.commands.process_death_certificate_ocr.get_ocr_provider',
                side_effect=capture_provider,
            ) as provider_factory:
                call_command(
                    'process_death_certificate_ocr',
                    batch_size=len(evidence_records),
                )

        self.assertEqual(provider_factory.call_count, 1)
        self.assertEqual(len(providers), 1)
        self.assertIsNotNone(providers[0]._paddle_engine)
        self.assertEqual(os.environ.get('PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT'), '0')

        diagnostic_field_names = (
            'deceased_name',
            'deceased_first_name',
            'deceased_middle_name',
            'deceased_last_name',
            'date_of_birth',
            'date_of_death',
            'gender',
            'age_at_death',
            'entry_number',
            'entry_date',
            'place_of_death',
            'place_of_death_components',
            'issue_date',
            'issuing_authority',
            'certificate_reference_number',
        )
        diagnostic_keys = (
            'value',
            'recognized_text',
            'status',
            'validation_status',
            'validation_reason',
            'identification_method',
            'matched_label',
            'association_confidence',
            'confidence',
            'candidate_values',
            'source',
            'components',
        )

        def safe_diagnostic_value(value):
            if isinstance(value, str) and 'cause' in value.casefold():
                return '[redacted]'
            if isinstance(value, dict):
                return {
                    key: safe_diagnostic_value(item)
                    for key, item in value.items()
                }
            if isinstance(value, (list, tuple)):
                return [safe_diagnostic_value(item) for item in value]
            return value

        def summarize_diagnostic(result):
            if not isinstance(result, dict):
                return None
            return {
                key: safe_diagnostic_value(result[key])
                for key in diagnostic_keys
                if key in result
            }

        expected_fields = {
            'deceased_name': 'POPCAAN DEVON KING',
            'deceased_first_name': 'POPCAAN',
            'deceased_middle_name': 'DEVON',
            'deceased_last_name': 'KING',
            'date_of_birth': '14 March 1978',
            'date_of_death': '02 November 2026',
            'gender': 'MALE',
            'age_at_death': '48',
            'entry_number': '875',
            'entry_date': '04 November 2026',
            'place_of_death': 'Freetown',
            'issue_date': '05 November 2026',
            'issuing_authority': (
                'Department of Civil Registry Office of Freetown City Department of Justice'
            ),
            'certificate_reference_number': '849201',
        }
        field_quality = {}
        attempts_before_second_pass = {}
        for document_index, (path, evidence) in enumerate(zip(specimen_paths, evidence_records)):
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), source_hashes[path])
            self.assertEqual(
                private_document_storage.checksum(evidence.storage_key),
                evidence.checksum_sha256,
            )
            record = DeathCertificateOCRRecord.objects.get(evidence=evidence)
            self.assertEqual(record.status, DeathCertificateOCRRecord.Status.COMPLETED)
            self.assertEqual(record.attempt_count, 1)
            self.assertEqual(record.provider, 'local')
            attempt = OCRProcessingAttempt.objects.get(record=record)
            self.assertEqual(attempt.attempt_number, 1)
            self.assertEqual(attempt.status, DeathCertificateOCRRecord.Status.COMPLETED)
            self.assertIsNotNone(attempt.completed_at)
            self.assertIsNotNone(attempt.duration_seconds)
            self.assertIsNone(record.extracted_data.get('cause_of_death'))
            self.assertIsNone(record.extracted_data.get('raw_summary'))
            self.assertIn('timings_seconds', record.raw_metadata)
            self.assertEqual(
                record.extracted_data.get('place_of_death_components'),
                {
                    'country_state': 'Sierra Leone',
                    'region': 'Western Area',
                    'district': 'Freetown',
                    'city': 'Freetown',
                },
            )
            for field_name, expected_value in expected_fields.items():
                observed = record.extracted_data.get(field_name)
                field_result = record.field_results.get(field_name, {})
                if observed is None:
                    classification = 'missing'
                elif observed != expected_value:
                    classification = 'incorrect'
                elif field_result.get('status') == 'needs_review':
                    classification = 'uncertain'
                else:
                    classification = 'correct'
                field_quality.setdefault(path.name, {})[field_name] = {
                    'expected': expected_value,
                    'observed': observed,
                    'status': field_result.get('status'),
                    'classification': classification,
                }
                self.assertEqual(observed, expected_value, field_name)
            self.assertEqual(
                record.field_results['place_of_death_components']['status'],
                'extracted',
            )
            self.assertEqual(
                record.field_results['place_of_death']['components']['city']['value'],
                'Freetown',
            )

            reference = record.field_results['certificate_reference_number']
            self.assertEqual(reference['source']['engine'], 'paddleocr')
            self.assertEqual(reference['supplementary']['source']['engine'], 'paddleocr_mrz')
            self.assertEqual(reference['secondary']['source']['engine'], 'tesseract')
            self.assertEqual(reference['status'], 'extracted')

            entry_number = record.field_results['entry_number']
            self.assertEqual(entry_number['source']['engine'], 'paddleocr')
            if entry_number.get('secondary'):
                self.assertEqual(entry_number['secondary']['source']['engine'], 'tesseract')
                if entry_number['secondary'].get('value') != entry_number.get('value'):
                    self.assertEqual(entry_number['status'], 'needs_review')

            for event_type in (
                AuditEvent.EventType.OCR_PROCESSING_QUEUED,
                AuditEvent.EventType.OCR_PROCESSING_STARTED,
                AuditEvent.EventType.OCR_PROCESSING_COMPLETED,
            ):
                event_query = AuditEvent.objects.filter(event_type=event_type)
                if event_type == AuditEvent.EventType.OCR_PROCESSING_QUEUED:
                    event_query = event_query.filter(details__evidence_id=evidence.pk)
                else:
                    event_query = event_query.filter(details__ocr_record_id=record.pk)
                self.assertEqual(event_query.count(), 1, event_type)

            queued_again = enqueue_death_certificate_ocr(evidence, actor=self.claimant)
            self.assertEqual(queued_again.pk, record.pk)
            self.assertEqual(
                DeathCertificateOCRRecord.objects.filter(evidence=evidence).count(),
                1,
            )
            self.assertEqual(
                AuditEvent.objects.filter(
                    event_type=AuditEvent.EventType.OCR_PROCESSING_QUEUED,
                    details__evidence_id=evidence.pk,
                ).count(),
                1,
            )
            attempts_before_second_pass[record.pk] = attempt.pk
            field_diagnostics = {}
            for field_name in diagnostic_field_names:
                field_result = record.field_results.get(field_name, {})
                diagnostic = summarize_diagnostic(field_result) or {}
                for source_name in ('secondary', 'supplementary'):
                    if source_name in field_result:
                        diagnostic[source_name] = summarize_diagnostic(
                            field_result[source_name],
                        )
                field_diagnostics[field_name] = diagnostic
            print(json.dumps({
                'synthetic_specimen': path.name,
                'paddle_device': 'cpu',
                'model_reused': record.raw_metadata.get('model_reused'),
                'worker_persistence': {
                    'status': record.status,
                    'attempt_count': record.attempt_count,
                    'attempt_status': attempt.status,
                    'source_sha256_unchanged': (
                        hashlib.sha256(path.read_bytes()).hexdigest() == source_hashes[path]
                    ),
                    'stored_sha256_matches': (
                        private_document_storage.checksum(evidence.storage_key)
                        == evidence.checksum_sha256
                    ),
                },
                'field_quality': field_quality[path.name],
                'field_diagnostics': field_diagnostics,
                'timings_seconds': record.raw_metadata['timings_seconds'],
                'machine_readable_zone': record.raw_metadata.get('machine_readable_zone'),
                'rendered_pages': providers[0]._integration_rendered_pages[document_index],
                'memory': providers[0]._integration_memory_samples[document_index],
            }, sort_keys=True))
            self.assertEqual(
                CaseEvidence.objects.filter(
                    evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE,
                ).count(),
                len(evidence_records),
            )

        if len(evidence_records) > 1:
            self.assertTrue(
                DeathCertificateOCRRecord.objects.get(
                    evidence=evidence_records[1],
                ).raw_metadata.get('model_reused'),
            )
        with override_settings(AI_OCR_PROVIDER='local'):
            call_command('process_death_certificate_ocr', batch_size=len(evidence_records))
        for evidence in evidence_records:
            record = DeathCertificateOCRRecord.objects.get(evidence=evidence)
            self.assertEqual(record.status, DeathCertificateOCRRecord.Status.COMPLETED)
            self.assertEqual(record.attempt_count, 1)
            self.assertEqual(
                OCRProcessingAttempt.objects.filter(record=record).count(),
                1,
            )
            self.assertEqual(
                OCRProcessingAttempt.objects.get(record=record).pk,
                attempts_before_second_pass[record.pk],
            )
        self.case.refresh_from_db()
        self.assertEqual(self.case.status, VerificationCase.Status.OPEN)


# ==============================================================================
# SECTION 2B: EXTENDED SYNTHETIC LIVE LAYOUT VALIDATION
# ==============================================================================

@unittest.skipUnless(
    os.environ.get('RUN_LOCAL_OCR_EXTENDED_LAYOUT_INTEGRATION') == '1',
    'Set RUN_LOCAL_OCR_EXTENDED_LAYOUT_INTEGRATION=1 to run real OCR against fixture layouts.',
)
class LocalOCRExtendedLayoutIntegrationTests(BaseOCRTestCase):
    def test_real_ocr_processes_four_independent_synthetic_layouts(self):
        fixture_dir = (
            Path(__file__).resolve().parent
            / 'tests'
            / 'fixtures'
            / 'local_ocr'
        )
        inventory_path = fixture_dir / 'extended_layout_inventory.json'
        inventory = json.loads(inventory_path.read_text(encoding='utf-8'))
        evidence_records = []
        ground_truth_by_layout = {}

        for layout_id, spec in inventory.items():
            pdf_path = fixture_dir / spec['pdf']
            self.assertTrue(pdf_path.is_file(), pdf_path)
            content = pdf_path.read_bytes()
            self.assertEqual(
                spec['synthetic_marking'],
                'SYNTHETIC TEST DOCUMENT - NOT OFFICIAL',
            )
            self.assertEqual(len(PdfReader(io.BytesIO(content)).pages), spec['pages'])
            upload = SimpleUploadedFile(
                pdf_path.name,
                content,
                content_type='application/pdf',
            )
            evidence = upload_evidence(
                case=self.case,
                actor=self.claimant,
                upload_file=upload,
                evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE,
                description=f"Independent synthetic OCR layout {layout_id}",
            )
            evidence_records.append(evidence)
            ground_truth_by_layout[evidence.pk] = {
                'layout_id': layout_id,
                'description': spec['description'],
                'pages': spec['pages'],
                'ground_truth': spec['ground_truth'],
                'omitted': spec['omitted'],
                'ambiguous': spec['ambiguous'],
            }

        with override_settings(AI_OCR_PROVIDER='local'):
            call_command(
                'process_death_certificate_ocr',
                batch_size=len(evidence_records),
            )

        critical_fields = (
            'deceased_name',
            'date_of_birth',
            'date_of_death',
            'gender',
            'age_at_death',
            'entry_number',
            'entry_date',
            'place_of_death',
            'issue_date',
            'issuing_authority',
            'certificate_reference_number',
        )
        summary = []
        for evidence in evidence_records:
            record = DeathCertificateOCRRecord.objects.get(evidence=evidence)
            spec = ground_truth_by_layout[evidence.pk]
            ground_truth = spec['ground_truth']
            omitted = set(spec['omitted'])
            ambiguous = set(spec['ambiguous'])
            field_quality = {}

            self.assertEqual(record.status, DeathCertificateOCRRecord.Status.COMPLETED)
            self.assertEqual(record.attempt_count, 1)
            self.assertEqual(
                OCRProcessingAttempt.objects.filter(record=record).count(),
                1,
            )
            self.assertEqual(
                private_document_storage.checksum(evidence.storage_key),
                evidence.checksum_sha256,
            )

            for field_name in critical_fields:
                expected = ground_truth.get(field_name)
                observed = record.extracted_data.get(field_name)
                field_result = record.field_results.get(field_name, {})
                if field_name in omitted:
                    classification = 'omitted'
                elif field_name in ambiguous:
                    classification = 'ambiguous'
                elif expected is None and observed is None:
                    classification = 'correct_missing'
                elif observed is None:
                    classification = 'missing'
                elif observed == expected:
                    classification = 'exact_match'
                elif (
                    expected is not None
                    and LocalDocumentIntelligenceProvider._normalized_field_value(
                        field_name,
                        observed,
                    )
                    == LocalDocumentIntelligenceProvider._normalized_field_value(
                        field_name,
                        expected,
                    )
                ):
                    classification = 'normalized_match'
                else:
                    classification = 'incorrect'

                field_quality[field_name] = {
                    'expected': expected,
                    'observed': observed,
                    'status': field_result.get('status'),
                    'classification': classification,
                    'secondary': field_result.get('secondary'),
                }

            disagreements = {
                field_name: field_result
                for field_name, field_result in record.field_results.items()
                if field_result.get('status') == 'needs_review'
            }
            summary.append({
                'layout_id': spec['layout_id'],
                'description': spec['description'],
                'filename': evidence.original_filename,
                'pages': spec['pages'],
                'attempt_count': record.attempt_count,
                'provider': record.provider,
                'timings_seconds': record.raw_metadata.get('timings_seconds'),
                'rendered_page_count': record.raw_metadata.get('page_count'),
                'model_reused': record.raw_metadata.get('model_reused'),
                'field_quality': field_quality,
                'needs_review': disagreements,
            })

        print(json.dumps({
            'extended_synthetic_layout_validation': summary,
        }, sort_keys=True))


# ==============================================================================
# SECTION 3: PROCESSING STATE TRANSITIONS & INTEGRITY TESTS
# ==============================================================================

class ProcessingStateTransitionTests(BaseOCRTestCase):
    def test_enqueue_death_certificate_creates_pending_record(self):
        evidence = BaseOCRTestCase.upload_death_certificate_evidence(self)
        record = DeathCertificateOCRRecord.objects.filter(evidence=evidence).first()
        self.assertIsNotNone(record)
        self.assertEqual(record.status, DeathCertificateOCRRecord.Status.PENDING)
        self.assertEqual(record.attempt_count, 0)
        self.assertEqual(record.document_sha256, evidence.checksum_sha256)

        # Audit event emitted
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.OCR_PROCESSING_QUEUED,
                details__evidence_id=evidence.pk,
            ).exists()
        )

    def test_enqueue_non_death_certificate_rejected(self):
        upload = SimpleUploadedFile('identity.pdf', PDF_BYTES, content_type='application/pdf')
        evidence = upload_evidence(
            case=self.case,
            actor=self.claimant,
            upload_file=upload,
            evidence_type=CaseEvidence.EvidenceType.IDENTITY_DOCUMENT,
        )
        with self.assertRaises(UnsupportedDocumentTypeError):
            enqueue_death_certificate_ocr(evidence)

    def test_enqueue_pre_death_case_rejected(self):
        pre_death_case = create_case(
            case_type=VerificationCase.CaseType.PRE_DEATH_REVIEW,
            submission_type=VerificationCase.SubmissionType.OWNER_INITIATED,
            initiator=self.owner,
            will=self.will,
        )
        upload = SimpleUploadedFile('cert.pdf', PDF_BYTES, content_type='application/pdf')
        evidence = upload_evidence(
            case=pre_death_case,
            actor=self.owner,
            upload_file=upload,
            evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE,
        )
        with self.assertRaises(UnsupportedDocumentTypeError):
            enqueue_death_certificate_ocr(evidence)

    def test_successful_processing_transitions_pending_to_completed(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)

        updated = process_death_certificate_ocr_record(record)
        self.assertEqual(updated.status, DeathCertificateOCRRecord.Status.COMPLETED)
        self.assertEqual(updated.attempt_count, 1)
        self.assertIsNotNone(updated.started_at)
        self.assertIsNotNone(updated.completed_at)
        self.assertTrue(updated.is_successful)

        # Audit events: STARTED and COMPLETED
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.OCR_PROCESSING_STARTED,
                details__ocr_record_id=record.pk,
            ).exists()
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.OCR_PROCESSING_COMPLETED,
                details__ocr_record_id=record.pk,
            ).exists()
        )

    def test_successful_processing_persists_entities_and_confidence(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)
        updated = process_death_certificate_ocr_record(record)

        self.assertIn('deceased_name', updated.extracted_data)
        self.assertIn('date_of_death', updated.extracted_data)
        self.assertIn('death_certificate_number', updated.extracted_data)
        self.assertGreater(updated.confidence_data.get('overall_confidence', 0), 0.7)
        self.assertTrue(updated.confidence_data.get('is_high_confidence'))

    def test_disabled_provider_fails_closed_instead_of_returning_mock_data(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)

        with override_settings(AI_OCR_PROVIDER='disabled'):
            updated = process_death_certificate_ocr_record(record)

        self.assertEqual(updated.status, DeathCertificateOCRRecord.Status.FAILED)
        self.assertEqual(updated.error_code, 'OCR_DISABLED')
        self.assertIsNone(updated.next_retry_at)
        self.assertEqual(updated.extracted_data, {})

    def test_provider_failure_transitions_pending_to_failed_with_error_code(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)

        fail_provider = MockDocumentIntelligenceProvider(simulate_failure=True)
        updated = process_death_certificate_ocr_record(record, provider=fail_provider)

        self.assertEqual(updated.status, DeathCertificateOCRRecord.Status.FAILED)
        self.assertEqual(updated.error_code, 'UNREADABLE_IMAGE')
        self.assertTrue(updated.error_message)
        self.assertIsNotNone(updated.next_retry_at)

        # Audit event emitted
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.OCR_PROCESSING_FAILED,
                details__ocr_record_id=record.pk,
            ).exists()
        )

    def test_temporary_azure_outage_is_scheduled_for_worker_retry(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)

        class TemporarilyUnavailableProvider(MockDocumentIntelligenceProvider):
            def analyze_death_certificate(self, **kwargs):
                raise OCRProviderError(
                    'provider response details must not be stored',
                    error_code='AZURE_SERVICE_UNAVAILABLE',
                )

        updated = process_death_certificate_ocr_record(
            record,
            provider=TemporarilyUnavailableProvider(),
        )

        self.assertEqual(updated.status, DeathCertificateOCRRecord.Status.FAILED)
        self.assertIsNotNone(updated.next_retry_at)
        self.assertNotIn('provider response details', updated.error_message)

    def test_duplicate_processing_request_does_not_create_another_attempt(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)
        record.status = DeathCertificateOCRRecord.Status.PROCESSING
        record.save(update_fields=['status'])
        provider = MockDocumentIntelligenceProvider()

        updated = process_death_certificate_ocr_record(record, provider=provider)

        self.assertEqual(updated.status, DeathCertificateOCRRecord.Status.PROCESSING)
        self.assertEqual(updated.attempt_count, 0)
        self.assertEqual(OCRProcessingAttempt.objects.filter(record=record).count(), 0)

    def test_provider_exception_details_are_not_persisted(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)

        class SecretBearingProvider(MockDocumentIntelligenceProvider):
            def analyze_death_certificate(self, **kwargs):
                raise OCRProviderError('API key secret-value and document contents', error_code='CONNECTION_FAILED')

        updated = process_death_certificate_ocr_record(record, provider=SecretBearingProvider())
        self.assertEqual(updated.status, DeathCertificateOCRRecord.Status.FAILED)
        self.assertNotIn('secret-value', updated.error_message)
        attempt = OCRProcessingAttempt.objects.get(record=updated)
        self.assertNotIn('document contents', attempt.error_message)

    def test_abandoned_worker_attempt_is_recovered_and_audited(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)
        original_hash = evidence.checksum_sha256
        original_storage_hash = private_document_storage.checksum(evidence.storage_key)
        started_at = timezone.now() - timedelta(minutes=10)
        record.status = DeathCertificateOCRRecord.Status.PROCESSING
        record.attempt_count = 1
        record.started_at = started_at
        record.save(update_fields=['status', 'attempt_count', 'started_at'])
        attempt = OCRProcessingAttempt.objects.create(
            record=record,
            attempt_number=1,
            status=DeathCertificateOCRRecord.Status.PROCESSING,
            started_at=started_at,
        )

        recovered = recover_stale_ocr_processing(stale_before=timezone.now())

        self.assertEqual(recovered, 1)
        record.refresh_from_db()
        attempt.refresh_from_db()
        self.assertEqual(record.status, DeathCertificateOCRRecord.Status.FAILED)
        self.assertEqual(record.error_code, 'WORKER_INTERRUPTED')
        self.assertIsNotNone(record.next_retry_at)
        self.assertEqual(attempt.status, DeathCertificateOCRRecord.Status.FAILED)
        self.assertEqual(evidence.checksum_sha256, original_hash)
        self.assertEqual(
            private_document_storage.checksum(evidence.storage_key),
            original_storage_hash,
        )

        recovered_record = process_death_certificate_ocr_record(
            record,
            provider=MockDocumentIntelligenceProvider(),
        )

        self.assertEqual(
            recovered_record.status,
            DeathCertificateOCRRecord.Status.COMPLETED,
        )
        self.assertEqual(recovered_record.attempt_count, 2)
        self.assertEqual(
            OCRProcessingAttempt.objects.filter(record=recovered_record).count(),
            2,
        )
        self.assertEqual(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.OCR_PROCESSING_FAILED,
                details__ocr_record_id=recovered_record.pk,
            ).count(),
            1,
        )
        self.assertEqual(
            private_document_storage.checksum(evidence.storage_key),
            original_storage_hash,
        )

    def test_worker_dry_run_does_not_change_queued_job(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)

        call_command(
            'process_death_certificate_ocr',
            evidence_id=evidence.pk,
            dry_run=True,
        )

        record.refresh_from_db()
        self.assertEqual(record.status, DeathCertificateOCRRecord.Status.PENDING)
        self.assertEqual(record.attempt_count, 0)

    def test_worker_reuses_one_provider_for_a_batch(self):
        self.upload_death_certificate_evidence(filename='certificate-one.pdf')
        self.upload_death_certificate_evidence(filename='certificate-two.pdf')
        provider = MockDocumentIntelligenceProvider()
        analyze = MagicMock(wraps=provider.analyze_death_certificate)
        provider.analyze_death_certificate = analyze

        with patch(
            'apps.ai_services.management.commands.process_death_certificate_ocr.get_ocr_provider',
            return_value=provider,
        ) as provider_factory:
            call_command('process_death_certificate_ocr', batch_size=10)

        self.assertEqual(provider_factory.call_count, 1)
        self.assertEqual(analyze.call_count, 2)
        self.assertFalse(
            DeathCertificateOCRRecord.objects.exclude(
                status=DeathCertificateOCRRecord.Status.COMPLETED,
            ).exists(),
        )

    def test_local_tesseract_timeout_is_scheduled_for_retry(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)

        class TimedOutProvider:
            def analyze_death_certificate(self, **kwargs):
                raise OCRTimeoutError(
                    'Local OCR timed out.',
                    error_code='LOCAL_TESSERACT_TIMEOUT',
                )

        updated = process_death_certificate_ocr_record(record, provider=TimedOutProvider())
        self.assertEqual(updated.status, DeathCertificateOCRRecord.Status.FAILED)
        self.assertEqual(updated.error_code, 'LOCAL_TESSERACT_TIMEOUT')
        self.assertIsNotNone(updated.next_retry_at)

    def test_worker_fails_at_startup_for_incomplete_azure_configuration(self):
        with override_settings(
            AI_OCR_PROVIDER='azure',
            AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT='',
            AZURE_DOCUMENT_INTELLIGENCE_KEY='',
        ):
            with self.assertRaises(CommandError) as ctx:
                call_command('process_death_certificate_ocr')

        self.assertIn('MISSING_ENDPOINT', str(ctx.exception))

    def test_retry_resets_failed_record_to_pending(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)

        fail_provider = MockDocumentIntelligenceProvider(simulate_failure=True)
        record = process_death_certificate_ocr_record(record, provider=fail_provider)
        self.assertEqual(record.status, DeathCertificateOCRRecord.Status.FAILED)

        retried = retry_death_certificate_ocr(record, actor=self.lawyer)
        self.assertEqual(retried.status, DeathCertificateOCRRecord.Status.PENDING)
        self.assertEqual(retried.error_code, '')
        self.assertEqual(retried.error_message, '')

        # Audit event emitted
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.OCR_PROCESSING_RETRY_REQUESTED,
                details__ocr_record_id=record.pk,
            ).exists()
        )

    def test_injected_provider_failure_then_manual_retry_restores_success(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)
        original_hash = evidence.checksum_sha256
        original_storage_hash = private_document_storage.checksum(evidence.storage_key)

        class InjectedProviderFailure(MockDocumentIntelligenceProvider):
            def analyze_death_certificate(self, **kwargs):
                raise OCRProviderError(
                    'synthetic provider execution failure',
                    error_code='CONNECTION_FAILED',
                )

        failed = process_death_certificate_ocr_record(
            record,
            provider=InjectedProviderFailure(),
        )

        self.assertEqual(failed.status, DeathCertificateOCRRecord.Status.FAILED)
        self.assertEqual(failed.error_code, 'CONNECTION_FAILED')
        self.assertEqual(failed.attempt_count, 1)
        self.assertIsNotNone(failed.next_retry_at)
        self.assertEqual(
            OCRProcessingAttempt.objects.filter(record=failed).count(),
            1,
        )
        failed_attempt = OCRProcessingAttempt.objects.get(record=failed)
        self.assertEqual(failed_attempt.attempt_number, 1)
        self.assertEqual(failed_attempt.status, DeathCertificateOCRRecord.Status.FAILED)
        self.assertEqual(evidence.checksum_sha256, original_hash)
        self.assertEqual(
            private_document_storage.checksum(evidence.storage_key),
            original_storage_hash,
        )
        self.assertEqual(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.OCR_PROCESSING_FAILED,
                details__ocr_record_id=failed.pk,
            ).count(),
            1,
        )

        retried = retry_death_certificate_ocr(failed, actor=self.lawyer)
        restored = process_death_certificate_ocr_record(
            retried,
            provider=MockDocumentIntelligenceProvider(),
        )

        self.assertEqual(restored.status, DeathCertificateOCRRecord.Status.COMPLETED)
        self.assertEqual(restored.attempt_count, 2)
        self.assertEqual(
            OCRProcessingAttempt.objects.filter(record=restored).count(),
            2,
        )
        self.assertEqual(
            OCRProcessingAttempt.objects.filter(
                record=restored,
                attempt_number=2,
                status=DeathCertificateOCRRecord.Status.COMPLETED,
            ).count(),
            1,
        )
        self.assertIsNone(restored.next_retry_at)
        self.assertEqual(
            evidence.checksum_sha256,
            original_hash,
        )
        self.assertEqual(
            private_document_storage.checksum(evidence.storage_key),
            original_storage_hash,
        )
        self.assertEqual(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.OCR_PROCESSING_FAILED,
                details__ocr_record_id=restored.pk,
            ).count(),
            1,
        )
        self.assertEqual(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.OCR_PROCESSING_STARTED,
                details__ocr_record_id=restored.pk,
            ).count(),
            2,
        )
        self.assertEqual(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.OCR_PROCESSING_COMPLETED,
                details__ocr_record_id=restored.pk,
            ).count(),
            1,
        )

    def test_controlled_provider_subprocess_exit_is_persisted_for_retry(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)
        original_hash = evidence.checksum_sha256

        class SubprocessExitProvider(MockDocumentIntelligenceProvider):
            def analyze_death_certificate(self, **kwargs):
                child = subprocess.Popen(
                    [sys.executable, '-c', 'import os; os._exit(23)'],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                exit_code = child.wait(timeout=10)
                self.assert_provider_exit = exit_code
                raise OCRProviderError(
                    'provider subprocess exited unexpectedly',
                    error_code='CONNECTION_FAILED',
                )

        provider = SubprocessExitProvider()
        failed = process_death_certificate_ocr_record(record, provider=provider)

        self.assertEqual(provider.assert_provider_exit, 23)
        self.assertEqual(failed.status, DeathCertificateOCRRecord.Status.FAILED)
        self.assertEqual(failed.error_code, 'CONNECTION_FAILED')
        self.assertEqual(failed.attempt_count, 1)
        self.assertIsNotNone(failed.next_retry_at)
        self.assertEqual(
            OCRProcessingAttempt.objects.filter(record=failed).count(),
            1,
        )
        self.assertEqual(evidence.checksum_sha256, original_hash)
        self.assertEqual(
            private_document_storage.checksum(evidence.storage_key),
            evidence.checksum_sha256,
        )
        retried = retry_death_certificate_ocr(failed, actor=self.lawyer)
        restored = process_death_certificate_ocr_record(
            retried,
            provider=MockDocumentIntelligenceProvider(),
        )
        self.assertEqual(restored.status, DeathCertificateOCRRecord.Status.COMPLETED)
        self.assertEqual(restored.attempt_count, 2)
        self.assertEqual(
            OCRProcessingAttempt.objects.filter(record=restored).count(),
            2,
        )

    def test_document_tampering_triggers_checksum_mismatch_and_security_alert(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)

        # Tamper with recorded checksum
        record.document_sha256 = '0000000000000000000000000000000000000000000000000000000000000000'
        record.save(update_fields=['document_sha256'])

        updated = process_death_certificate_ocr_record(record)
        self.assertEqual(updated.status, DeathCertificateOCRRecord.Status.FAILED)
        self.assertEqual(updated.error_code, 'CHECKSUM_MISMATCH')

        # Security alert audit event emitted
        self.assertTrue(
            AuditEvent.objects.filter(
                event_type=AuditEvent.EventType.SECURITY_ALERT,
                details__alert='ocr_document_tamper_detected',
            ).exists()
        )

    def test_ocr_result_does_not_mutate_case_status_or_sufficiency_flag(self):
        """Crucial Architectural Rule: OCR extraction must NEVER approve or set sufficiency."""
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)

        initial_case_status = self.case.status
        initial_sufficiency = evidence.sufficiency_flag

        process_death_certificate_ocr_record(record)

        self.case.refresh_from_db()
        evidence.refresh_from_db()

        self.assertEqual(self.case.status, initial_case_status)
        self.assertEqual(evidence.sufficiency_flag, initial_sufficiency)
        self.assertFalse(evidence.sufficiency_flag)

    def test_ocr_attempt_history_is_recorded(self):
        evidence = self.upload_death_certificate_evidence()
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)

        process_death_certificate_ocr_record(record)
        attempts = OCRProcessingAttempt.objects.filter(record=record)
        self.assertEqual(attempts.count(), 1)
        self.assertEqual(attempts.first().attempt_number, 1)
        self.assertEqual(attempts.first().status, DeathCertificateOCRRecord.Status.COMPLETED)


# ==============================================================================
# SECTION 4: PERMISSION ENFORCEMENT & CREDENTIAL PROTECTION TESTS
# ==============================================================================

class PermissionEnforcementTests(BaseOCRTestCase):
    def setUp(self):
        super().setUp()
        self.evidence = self.upload_death_certificate_evidence()
        self.ocr_record = DeathCertificateOCRRecord.objects.get(evidence=self.evidence)
        process_death_certificate_ocr_record(self.ocr_record)
        self.list_url = reverse(
            'ai_services:case-ocr-list',
            kwargs={'case_pk': self.case.pk},
        )

        self.detail_url = reverse(
            'ai_services:evidence-ocr-detail',
            kwargs={'case_pk': self.case.pk, 'evidence_pk': self.evidence.pk},
        )
        self.retry_url = reverse(
            'ai_services:evidence-ocr-retry',
            kwargs={'case_pk': self.case.pk, 'evidence_pk': self.evidence.pk},
        )
        self.process_url = reverse(
            'ai_services:evidence-ocr-process',
            kwargs={'case_pk': self.case.pk, 'evidence_pk': self.evidence.pk},
        )

    def test_unauthenticated_request_rejected(self):
        resp = self.client.get(self.detail_url)
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_case_initiator_can_view_ocr_result(self):
        resp = self.client.get(self.detail_url, **self.auth_headers(self.claimant))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['status'], 'COMPLETED')
        self.assertIn('extracted_data', resp.data)

    def test_assigned_lawyer_can_view_ocr_result(self):
        resp = self.client.get(self.detail_url, **self.auth_headers(self.lawyer))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['status'], 'COMPLETED')

    def test_administrator_can_view_ocr_result(self):
        resp = self.client.get(self.detail_url, **self.auth_headers(self.admin))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

    def test_case_ocr_list_accepts_a_verification_case_object(self):
        lawyer_resp = self.client.get(self.list_url, **self.auth_headers(self.lawyer))
        self.assertEqual(lawyer_resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(lawyer_resp.data), 1)
        self.assertEqual(lawyer_resp.data[0]['evidence_id'], self.evidence.pk)

        claimant_resp = self.client.get(self.list_url, **self.auth_headers(self.claimant))
        self.assertEqual(claimant_resp.status_code, status.HTTP_200_OK)

        unrelated_resp = self.client.get(self.list_url, **self.auth_headers(self.other_user))
        self.assertEqual(unrelated_resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_unrelated_user_cannot_view_ocr_result(self):
        resp = self.client.get(self.detail_url, **self.auth_headers(self.other_user))
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

    def test_only_lawyer_or_admin_can_trigger_ocr_retry(self):
        # Claimant is forbidden from triggering retry
        resp_claimant = self.client.post(self.retry_url, **self.auth_headers(self.claimant))
        self.assertEqual(resp_claimant.status_code, status.HTTP_403_FORBIDDEN)

        # Lawyer is allowed
        resp_lawyer = self.client.post(self.retry_url, **self.auth_headers(self.lawyer))
        self.assertEqual(resp_lawyer.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(resp_lawyer.data['status'], 'PENDING')

    def test_process_endpoint_only_queues_work(self):
        self.ocr_record.status = DeathCertificateOCRRecord.Status.PENDING
        self.ocr_record.save(update_fields=['status'])

        with patch('apps.ai_services.services.get_ocr_provider') as provider_factory:
            response = self.client.post(self.process_url, **self.auth_headers(self.lawyer))

        self.assertEqual(response.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(response.data['status'], 'PENDING')
        provider_factory.assert_not_called()

    def test_health_endpoint_is_admin_only_and_reports_disabled_provider(self):
        health_url = reverse('ai_services:ocr-health')
        self.assertEqual(
            self.client.get(health_url, **self.auth_headers(self.lawyer)).status_code,
            status.HTTP_403_FORBIDDEN,
        )

        with override_settings(AI_OCR_PROVIDER='disabled'):
            response = self.client.get(health_url, **self.auth_headers(self.admin))

        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(response.data['status'], 'disabled')

    def test_ocr_serializer_never_exposes_api_key_or_storage_key(self):
        serializer = DeathCertificateOCRRecordSerializer(self.ocr_record)
        data_str = str(serializer.data)

        self.assertNotIn('api_key', data_str)
        self.assertNotIn('storage_key', data_str)
        self.assertNotIn(self.evidence.storage_key, data_str)
        self.assertNotIn('private_documents', data_str)

        # Check advisory notice presence
        self.assertIn('advisory_notice', serializer.data)
        self.assertIn('automated machine suggestions', serializer.data['advisory_notice'])
        self.assertIn('field_results', serializer.data)


# ==============================================================================
# SECTION 5: BACKWARD COMPATIBILITY TESTS
# ==============================================================================

class BackwardCompatibilityTests(BaseOCRTestCase):
    def test_existing_evidence_upload_still_works_with_ocr_enqueued(self):
        upload = SimpleUploadedFile('new_death_cert.pdf', PDF_BYTES, content_type='application/pdf')
        evidence = upload_evidence(
            case=self.case,
            actor=self.claimant,
            upload_file=upload,
            evidence_type=CaseEvidence.EvidenceType.DEATH_CERTIFICATE,
        )
        self.assertIsNotNone(evidence.pk)
        self.assertEqual(evidence.review_status, CaseEvidence.ReviewStatus.PENDING)
        self.assertFalse(evidence.sufficiency_flag)

        # OCR record enqueued seamlessly
        self.assertTrue(DeathCertificateOCRRecord.objects.filter(evidence=evidence).exists())

    def test_non_death_certificate_upload_works_without_ocr(self):
        upload = SimpleUploadedFile('probate.pdf', PDF_BYTES, content_type='application/pdf')
        evidence = upload_evidence(
            case=self.case,
            actor=self.claimant,
            upload_file=upload,
            evidence_type=CaseEvidence.EvidenceType.PROBATE_DOCUMENT,
        )
        self.assertIsNotNone(evidence.pk)
        self.assertFalse(DeathCertificateOCRRecord.objects.filter(evidence=evidence).exists())

    def test_pre_death_review_flow_remains_unaffected(self):
        pre_case = create_case(
            case_type=VerificationCase.CaseType.PRE_DEATH_REVIEW,
            submission_type=VerificationCase.SubmissionType.OWNER_INITIATED,
            initiator=self.owner,
            will=self.will,
        )
        upload = SimpleUploadedFile('will_copy.pdf', PDF_BYTES, content_type='application/pdf')
        evidence = upload_evidence(
            case=pre_case,
            actor=self.owner,
            upload_file=upload,
            evidence_type=CaseEvidence.EvidenceType.WILL_COPY,
        )
        self.assertIsNotNone(evidence.pk)
        self.assertFalse(DeathCertificateOCRRecord.objects.filter(evidence=evidence).exists())

    def test_module8_verification_status_remains_intact(self):
        """Module 8 status endpoint continues to function without disruption."""
        # Terminal approved case
        self.case.status = VerificationCase.Status.APPROVED
        self.case.save()

        status_url = reverse('verification:will-verification-status', kwargs={'will_pk': self.will.pk})
        resp = self.client.get(status_url, **self.auth_headers(self.lawyer))
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(resp.data['data']['status'], 'APPROVED')
        self.assertEqual(resp.data['data']['will_id'], self.will.pk)


class ConcurrentWorkerTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        super().setUp()
        BaseOCRTestCase.setUp(self)

    def test_concurrent_worker_skips_a_record_claimed_by_another_worker(self):
        from django.db import close_old_connections, connection

        evidence = BaseOCRTestCase.upload_death_certificate_evidence(self)
        record = DeathCertificateOCRRecord.objects.get(evidence=evidence)
        started = Event()
        release = Event()
        provider_calls = []

        class BlockingProvider(MockDocumentIntelligenceProvider):
            def analyze_death_certificate(inner_self, **kwargs):
                provider_calls.append(True)
                started.set()
                if not release.wait(timeout=15):
                    raise TimeoutError('Test worker was not released.')
                return super(BlockingProvider, inner_self).analyze_death_certificate(**kwargs)

        provider = BlockingProvider()
        worker_errors = []

        def run_first_worker():
            close_old_connections()
            try:
                process_death_certificate_ocr_record(record, provider=provider)
            except Exception as exc:
                worker_errors.append(exc)
            finally:
                connection.close()

        worker = Thread(target=run_first_worker)
        worker.start()
        try:
            self.assertTrue(started.wait(timeout=10), 'First worker did not claim the job.')
            duplicate = process_death_certificate_ocr_record(record, provider=provider)
            self.assertEqual(duplicate.status, DeathCertificateOCRRecord.Status.PROCESSING)
            self.assertEqual(len(provider_calls), 1)
        finally:
            release.set()
            worker.join(timeout=20)

        self.assertFalse(worker.is_alive(), 'First worker did not finish.')
        self.assertEqual(worker_errors, [])
        record.refresh_from_db()
        self.assertEqual(record.status, DeathCertificateOCRRecord.Status.COMPLETED)
        self.assertEqual(record.attempt_count, 1)
        self.assertEqual(OCRProcessingAttempt.objects.filter(record=record).count(), 1)
