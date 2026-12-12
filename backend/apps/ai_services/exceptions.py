"""
Exceptions for Module 7: AI Services & Document Intelligence.
"""


class AIServiceError(Exception):
    """Base class for all AI service domain exceptions."""
    def __init__(self, message, error_code='AI_SERVICE_ERROR'):
        super().__init__(message)
        self.message = message
        self.error_code = error_code


class OCRConfigurationError(AIServiceError):
    """Raised when OCR provider settings, credentials, or endpoints are invalid."""
    def __init__(self, message, error_code='OCR_CONFIG_ERROR'):
        super().__init__(message, error_code=error_code)


class OCRProcessingError(AIServiceError):
    """Raised when document intelligence processing fails."""
    def __init__(self, message, error_code='OCR_PROCESSING_FAILED'):
        super().__init__(message, error_code=error_code)


class DocumentIntegrityError(AIServiceError):
    """Raised when document content fails SHA-256 integrity verification."""
    def __init__(self, message='Document SHA-256 checksum mismatch.', error_code='CHECKSUM_MISMATCH'):
        super().__init__(message, error_code=error_code)


class OCRProviderError(AIServiceError):
    """Raised when upstream OCR provider (e.g. Azure) encounters an error."""
    def __init__(self, message, error_code='PROVIDER_ERROR', status_code=None):
        super().__init__(message, error_code=error_code)
        self.status_code = status_code


class OCRTimeoutError(OCRProviderError):
    """Raised when upstream OCR request times out."""
    def __init__(self, message='OCR provider timed out waiting for analysis result.', error_code='PROVIDER_TIMEOUT'):
        super().__init__(message, error_code=error_code, status_code=408)


class OCRRateLimitError(OCRProviderError):
    """Raised when upstream OCR provider rate limit is exceeded."""
    def __init__(self, message='OCR provider rate limit exceeded.', error_code='PROVIDER_RATE_LIMITED'):
        super().__init__(message, error_code=error_code, status_code=429)


class UnsupportedDocumentTypeError(AIServiceError):
    """Raised when evidence document is not of supported type or format."""
    def __init__(self, message='Evidence is not a supported death certificate format.', error_code='UNSUPPORTED_DOCUMENT'):
        super().__init__(message, error_code=error_code)
