"""
Factory for instantiating document intelligence providers.
"""

from typing import Optional

from ..config import OCRConfig, get_ocr_config
from ..exceptions import OCRConfigurationError
from .azure import AzureDocumentIntelligenceProvider
from .base import BaseDocumentIntelligenceProvider
from .mock import MockDocumentIntelligenceProvider


def get_ocr_provider(
    provider_name: Optional[str] = None,
    config: Optional[OCRConfig] = None,
) -> BaseDocumentIntelligenceProvider:
    """
    Factory function returning the configured OCR provider instance.
    """
    if config is None:
        config = get_ocr_config()

    name = (provider_name or config.provider).lower().strip()

    if name == 'azure':
        return AzureDocumentIntelligenceProvider(config=config)
    elif name == 'local':
        from .local import LocalDocumentIntelligenceProvider

        return LocalDocumentIntelligenceProvider(config=config)
    elif name in {'mock', 'stub'}:
        return MockDocumentIntelligenceProvider(config=config)
    elif name == 'disabled':
        raise OCRConfigurationError(
            'Document intelligence service is currently disabled in environment configuration.',
            error_code='OCR_DISABLED',
        )
    else:
        raise OCRConfigurationError(
            f"Unknown OCR provider '{name}'. Supported providers: azure, local, mock, stub, disabled.",
            error_code='UNKNOWN_PROVIDER',
        )
