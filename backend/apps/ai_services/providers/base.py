"""
Abstract base class and data structures for Document Intelligence providers.
"""

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from typing import Any, BinaryIO, Dict, List, Optional


@dataclass
class ExtractedDeathCertificateData:
    deceased_name: Optional[str] = None
    deceased_first_name: Optional[str] = None
    deceased_middle_name: Optional[str] = None
    deceased_last_name: Optional[str] = None
    date_of_birth: Optional[str] = None
    date_of_death: Optional[str] = None
    certificate_reference_number: Optional[str] = None
    death_certificate_number: Optional[str] = None
    place_of_death: Optional[str] = None
    place_of_death_components: Optional[Dict[str, str]] = None
    place_of_birth: Optional[str] = None
    issuing_authority: Optional[str] = None
    age_at_death: Optional[str] = None
    registration_number: Optional[str] = None
    registration_date: Optional[str] = None
    entry_number: Optional[str] = None
    entry_date: Optional[str] = None
    certification_date: Optional[str] = None
    issue_date: Optional[str] = None
    certifying_official: Optional[str] = None
    cause_of_death: Optional[str] = None
    gender: Optional[str] = None
    nationality: Optional[str] = None
    national_id_number: Optional[str] = None
    father_name: Optional[str] = None
    mother_name: Optional[str] = None
    raw_summary: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ConfidenceScoreData:
    overall_confidence: float = 0.0
    field_confidences: Dict[str, float] = field(default_factory=dict)
    confidence_threshold: float = 0.7
    low_confidence_fields: List[str] = field(default_factory=list)
    is_high_confidence: bool = False

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class OCRAnalysisResult:
    is_successful: bool
    extracted_data: ExtractedDeathCertificateData = field(default_factory=ExtractedDeathCertificateData)
    confidence_data: ConfidenceScoreData = field(default_factory=ConfidenceScoreData)
    field_results: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    raw_metadata: dict = field(default_factory=dict)
    error_code: str = ''
    error_message: str = ''
    provider_name: str = ''
    model_id: str = ''


class BaseDocumentIntelligenceProvider(ABC):
    """
    Contract interface for AI-powered document intelligence and OCR providers.
    All concrete providers (Azure, Mock, etc.) must implement this interface.
    """

    @abstractmethod
    def analyze_death_certificate(
        self,
        file_stream: BinaryIO,
        media_type: str,
        filename: str = '',
    ) -> OCRAnalysisResult:
        """
        Analyzes a death certificate file stream and returns structured entity data
        along with confidence scores.
        """
        pass

    @abstractmethod
    def is_configured(self) -> bool:
        """Returns True if the provider has all necessary credentials and configuration."""
        pass

    @abstractmethod
    def check_health(self) -> dict:
        """Performs a non-destructive health and connectivity check."""
        pass
