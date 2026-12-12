"""
Configuration validation and accessors for Module 7: AI Services.
"""

from dataclasses import dataclass, field
from pathlib import Path
import re
import shutil
from typing import Dict, List
from urllib.parse import urlparse

from django.conf import settings

from .exceptions import OCRConfigurationError


SUPPORTED_PROVIDERS = {'azure', 'local', 'mock', 'stub', 'disabled'}
SUPPORTED_AZURE_API_VERSIONS = {'2024-11-30'}
SUPPORTED_AZURE_MODELS = {'prebuilt-layout', 'prebuilt-read'}
VALID_MODEL_PATTERN = re.compile(r'^[a-zA-Z0-9_\-\.]{1,128}$')
VALID_TESSERACT_LANGUAGE_PATTERN = re.compile(r'^[a-zA-Z0-9_+\-]{1,32}$')


@dataclass(frozen=True)
class OCRConfig:
    provider: str
    endpoint: str
    api_key: str = field(repr=False)
    model_id: str
    api_version: str
    timeout: int
    max_retries: int
    confidence_threshold: float
    local_detection_model_dir: str = ''
    local_recognition_model_dir: str = ''
    local_tesseract_cmd: str = ''
    local_tesseract_language: str = 'eng'
    local_tesseract_timeout: int = 20
    local_cpu_threads: int = 2
    local_pdf_max_pages: int = 10
    local_max_pixels: int = 40000000
    local_field_label_synonyms: Dict[str, List[str]] = field(default_factory=dict)

    @property
    def is_azure(self) -> bool:
        return self.provider == 'azure'

    @property
    def is_mock(self) -> bool:
        return self.provider in {'mock', 'stub'}

    @property
    def is_local(self) -> bool:
        return self.provider == 'local'

    @property
    def is_enabled(self) -> bool:
        return self.provider != 'disabled'

    def masked_key(self) -> str:
        """Returns a fully masked key; never reveals any credential characters."""
        return '****' if self.api_key else '<not-configured>'


def validate_ocr_configuration(config: OCRConfig = None) -> OCRConfig:
    """
    Validates OCR configuration.
    Raises OCRConfigurationError on missing or invalid parameters.
    Ensures credentials meet strict security criteria.
    """
    if config is None:
        config = get_ocr_config()

    if config.provider not in SUPPORTED_PROVIDERS:
        raise OCRConfigurationError(
            f"Unsupported AI_OCR_PROVIDER '{config.provider}'. "
            f"Must be one of: {', '.join(sorted(SUPPORTED_PROVIDERS))}.",
            error_code='INVALID_PROVIDER',
        )

    if config.confidence_threshold < 0.0 or config.confidence_threshold > 1.0:
        raise OCRConfigurationError(
            'AZURE_DOCUMENT_INTELLIGENCE_CONFIDENCE_THRESHOLD must be between 0.0 and 1.0.',
            error_code='INVALID_CONFIDENCE_THRESHOLD',
        )

    if config.timeout < 1:
        raise OCRConfigurationError(
            'AZURE_DOCUMENT_INTELLIGENCE_TIMEOUT must be at least 1 second.',
            error_code='INVALID_TIMEOUT',
        )

    if config.max_retries < 0 or config.max_retries > 10:
        raise OCRConfigurationError(
            'AZURE_DOCUMENT_INTELLIGENCE_MAX_RETRIES must be between 0 and 10.',
            error_code='INVALID_MAX_RETRIES',
        )

    if config.is_local:
        if not isinstance(config.local_field_label_synonyms, dict) or any(
            not isinstance(field_name, str)
            or not isinstance(labels, (list, tuple))
            or any(not isinstance(label, str) or not label.strip() for label in labels)
            for field_name, labels in config.local_field_label_synonyms.items()
        ):
            raise OCRConfigurationError(
                'LOCAL_OCR_FIELD_LABEL_SYNONYMS must map field names to non-empty label lists.',
                error_code='INVALID_LOCAL_FIELD_LABEL_SYNONYMS',
            )
        if not _is_paddle_model_directory(config.local_detection_model_dir):
            raise OCRConfigurationError(
                'LOCAL_OCR_DETECTION_MODEL_DIR must contain PaddleOCR model metadata and weights.',
                error_code='MISSING_LOCAL_DETECTION_MODEL',
            )
        if not _is_paddle_model_directory(config.local_recognition_model_dir):
            raise OCRConfigurationError(
                'LOCAL_OCR_RECOGNITION_MODEL_DIR must contain PaddleOCR model metadata and weights.',
                error_code='MISSING_LOCAL_RECOGNITION_MODEL',
            )
        if not config.local_tesseract_cmd:
            raise OCRConfigurationError(
                'LOCAL_OCR_TESSERACT_CMD must point to the Tesseract 5 executable.',
                error_code='MISSING_LOCAL_TESSERACT',
            )
        executable = Path(config.local_tesseract_cmd)
        if not executable.is_file() and shutil.which(config.local_tesseract_cmd) is None:
            raise OCRConfigurationError(
                'LOCAL_OCR_TESSERACT_CMD does not identify an available executable.',
                error_code='INVALID_LOCAL_TESSERACT',
            )
        if config.local_tesseract_timeout < 1:
            raise OCRConfigurationError(
                'LOCAL_OCR_TESSERACT_TIMEOUT must be at least 1 second.',
                error_code='INVALID_LOCAL_TIMEOUT',
            )
        if not VALID_TESSERACT_LANGUAGE_PATTERN.fullmatch(config.local_tesseract_language):
            raise OCRConfigurationError(
                'LOCAL_OCR_TESSERACT_LANGUAGE contains unsupported characters or is empty.',
                error_code='INVALID_LOCAL_TESSERACT_LANGUAGE',
            )
        if config.local_cpu_threads < 1 or config.local_cpu_threads > 8:
            raise OCRConfigurationError(
                'LOCAL_OCR_CPU_THREADS must be between 1 and 8.',
                error_code='INVALID_LOCAL_CPU_THREADS',
            )
        if config.local_pdf_max_pages < 1 or config.local_pdf_max_pages > 20:
            raise OCRConfigurationError(
                'LOCAL_OCR_PDF_MAX_PAGES must be between 1 and 20.',
                error_code='INVALID_LOCAL_PDF_MAX_PAGES',
            )
        if config.local_max_pixels < 1 or config.local_max_pixels > 40000000:
            raise OCRConfigurationError(
                'LOCAL_OCR_MAX_PIXELS must be between 1 and 40000000.',
                error_code='INVALID_LOCAL_MAX_PIXELS',
            )

    if config.is_azure:
        if not config.endpoint:
            raise OCRConfigurationError(
                'AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT must be configured when AI_OCR_PROVIDER is azure.',
                error_code='MISSING_ENDPOINT',
            )

        parsed_url = urlparse(config.endpoint)
        if (
            parsed_url.scheme != 'https'
            or parsed_url.username
            or parsed_url.password
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise OCRConfigurationError(
                'AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT must be a credential-free HTTPS base URL.',
                error_code='INSECURE_ENDPOINT',
            )

        if not parsed_url.netloc:
            raise OCRConfigurationError(
                'AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT must include a valid hostname.',
                error_code='INVALID_ENDPOINT_HOSTNAME',
            )

        if not config.api_key:
            raise OCRConfigurationError(
                'AZURE_DOCUMENT_INTELLIGENCE_KEY must be configured when AI_OCR_PROVIDER is azure.',
                error_code='MISSING_API_KEY',
            )

        if len(config.api_key.strip()) < 16:
            raise OCRConfigurationError(
                'AZURE_DOCUMENT_INTELLIGENCE_KEY appears invalid (too short).',
                error_code='INVALID_API_KEY_FORMAT',
            )

        if any(c.isspace() for c in config.api_key):
            raise OCRConfigurationError(
                'AZURE_DOCUMENT_INTELLIGENCE_KEY must not contain whitespace.',
                error_code='INVALID_API_KEY_FORMAT',
            )

        if not config.model_id or not VALID_MODEL_PATTERN.match(config.model_id):
            raise OCRConfigurationError(
                f"AZURE_DOCUMENT_INTELLIGENCE_MODEL_ID '{config.model_id}' is invalid. "
                'Must be 1-128 alphanumeric characters, hyphens, underscores, or periods.',
                error_code='INVALID_MODEL_ID',
            )
        if config.model_id not in SUPPORTED_AZURE_MODELS:
            raise OCRConfigurationError(
                'AZURE_DOCUMENT_INTELLIGENCE_MODEL_ID must be prebuilt-layout or prebuilt-read.',
                error_code='UNSUPPORTED_MODEL_ID',
            )

        if config.api_version not in SUPPORTED_AZURE_API_VERSIONS:
            raise OCRConfigurationError(
                f"AZURE_DOCUMENT_INTELLIGENCE_API_VERSION '{config.api_version}' is not in supported list: "
                f"{', '.join(sorted(SUPPORTED_AZURE_API_VERSIONS))}.",
                error_code='INVALID_API_VERSION',
            )

    return config


def _is_paddle_model_directory(directory: str) -> bool:
    if not directory:
        return False
    path = Path(directory)
    try:
        if not path.is_dir():
            return False
        files = {item.name.lower() for item in path.iterdir() if item.is_file()}
    except OSError:
        return False
    has_weights = any(name.endswith(('.pdiparams', '.pdparams')) for name in files)
    has_model = any(name.endswith(('.json', '.yml', '.yaml', '.pdmodel')) for name in files)
    return has_weights and has_model


def get_ocr_config() -> OCRConfig:
    """Instantiates OCRConfig from Django settings."""
    return OCRConfig(
        provider=getattr(settings, 'AI_OCR_PROVIDER', 'disabled').lower(),
        endpoint=getattr(settings, 'AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT', '').strip(),
        api_key=getattr(settings, 'AZURE_DOCUMENT_INTELLIGENCE_KEY', '').strip(),
        model_id=getattr(settings, 'AZURE_DOCUMENT_INTELLIGENCE_MODEL_ID', 'prebuilt-layout').strip(),
        api_version=getattr(settings, 'AZURE_DOCUMENT_INTELLIGENCE_API_VERSION', '2024-11-30').strip(),
        timeout=getattr(settings, 'AZURE_DOCUMENT_INTELLIGENCE_TIMEOUT', 30),
        max_retries=getattr(settings, 'AZURE_DOCUMENT_INTELLIGENCE_MAX_RETRIES', 3),
        confidence_threshold=getattr(settings, 'AZURE_DOCUMENT_INTELLIGENCE_CONFIDENCE_THRESHOLD', 0.7),
        local_detection_model_dir=getattr(settings, 'LOCAL_OCR_DETECTION_MODEL_DIR', '').strip(),
        local_recognition_model_dir=getattr(settings, 'LOCAL_OCR_RECOGNITION_MODEL_DIR', '').strip(),
        local_tesseract_cmd=getattr(settings, 'LOCAL_OCR_TESSERACT_CMD', '').strip(),
        local_tesseract_language=getattr(settings, 'LOCAL_OCR_TESSERACT_LANGUAGE', 'eng').strip(),
        local_tesseract_timeout=getattr(settings, 'LOCAL_OCR_TESSERACT_TIMEOUT', 20),
        local_cpu_threads=getattr(settings, 'LOCAL_OCR_CPU_THREADS', 2),
        local_pdf_max_pages=getattr(settings, 'LOCAL_OCR_PDF_MAX_PAGES', 10),
        local_max_pixels=getattr(settings, 'LOCAL_OCR_MAX_PIXELS', 40000000),
        local_field_label_synonyms=getattr(settings, 'LOCAL_OCR_FIELD_LABEL_SYNONYMS', {}),
    )
