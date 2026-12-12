"""
Azure AI Document Intelligence provider using the official Python SDK.
"""

from collections import defaultdict
import re
from statistics import mean
from typing import Any, BinaryIO, Dict, Optional
from urllib.parse import urlparse

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential
from azure.core.exceptions import (
    AzureError,
    HttpResponseError,
    ServiceRequestTimeoutError,
    ServiceResponseTimeoutError,
)
from azure.core.pipeline.policies import RetryPolicy, SansIOHTTPPolicy
from azure.core.rest import HttpRequest

from ..config import OCRConfig, validate_ocr_configuration
from ..exceptions import (
    OCRConfigurationError,
    OCRProviderError,
    OCRRateLimitError,
    OCRTimeoutError,
    UnsupportedDocumentTypeError,
)
from .base import (
    BaseDocumentIntelligenceProvider,
    ConfidenceScoreData,
    ExtractedDeathCertificateData,
    OCRAnalysisResult,
)


FIELD_LABELS = {
    'deceased_name': ('name of deceased', 'deceased full name', 'deceased name', 'full name'),
    'date_of_birth': ('date of birth', 'birth date', 'dob'),
    'date_of_death': ('date of death', 'death date', 'date of passing'),
    'certificate_reference_number': (
        'death certificate number',
        'certificate number',
        'certificate reference',
        'certificate no',
        'reference number',
        'entry number',
    ),
    'place_of_death': ('place of death', 'location of death', 'death location'),
    'issuing_authority': ('issuing authority', 'registration authority', 'registrar general'),
    'age_at_death': ('age at death', 'age'),
    'registration_number': ('registration number', 'registration no', 'register number'),
    'registration_date': ('registration date', 'date registered'),
    'certifying_official': ('certifying official', 'medical examiner', 'registrar'),
    'gender': ('gender', 'sex'),
    'nationality': ('nationality', 'citizenship'),
    'national_id_number': ('national id number', 'national id', 'identity number', 'id number'),
    'father_name': ("father's name", 'father name', 'name of father'),
    'mother_name': ("mother's name", 'mother name', 'name of mother'),
}

ALLOWED_MEDIA_TYPES = {
    'application/pdf',
    'image/jpeg',
    'image/png',
}
MAX_DOCUMENT_BYTES = 10_000_000


class EndpointOriginPolicy(SansIOHTTPPolicy):
    """Reject SDK requests outside the configured HTTPS endpoint origin."""

    def __init__(self, endpoint: str):
        self._origin = urlparse(endpoint)

    def on_request(self, request) -> None:
        target = urlparse(request.http_request.url)
        if (
            target.scheme != 'https'
            or target.netloc.lower() != self._origin.netloc.lower()
            or target.username
            or target.password
        ):
            raise OCRProviderError(
                'Azure returned a request URL outside the configured endpoint origin.',
                error_code='UNTRUSTED_OPERATION_URL',
            )


class AzureDocumentIntelligenceProvider(BaseDocumentIntelligenceProvider):
    """Analyze permitted death-certificate evidence with the Azure SDK."""

    def __init__(self, config: Optional[OCRConfig] = None, client_factory=None):
        if config is None:
            from ..config import get_ocr_config
            config = get_ocr_config()
        self.config = validate_ocr_configuration(config)
        self._client_factory = client_factory or DocumentIntelligenceClient

    def is_configured(self) -> bool:
        return bool(self.config.endpoint and self.config.api_key and self.config.is_azure)

    def _create_client(self):
        if not self.is_configured():
            raise OCRConfigurationError(
                'Azure Document Intelligence is not configured.',
                error_code='UNCONFIGURED_PROVIDER',
            )

        retries = self.config.max_retries
        return self._client_factory(
            self.config.endpoint.rstrip('/'),
            AzureKeyCredential(self.config.api_key),
            api_version=self.config.api_version,
            polling_interval=1,
            connection_timeout=self.config.timeout,
            read_timeout=self.config.timeout,
            retry_policy=RetryPolicy(
                retry_total=retries,
                retry_connect=retries,
                retry_read=0,
                retry_status=retries,
                retry_mode='exponential',
            ),
            per_call_policies=[EndpointOriginPolicy(self.config.endpoint)],
            permit_redirects=False,
            logging_enable=False,
        )

    def check_health(self) -> dict:
        if not self.is_configured():
            return {
                'status': 'unconfigured',
                'provider': 'azure',
                'message': 'Azure credentials or endpoint are not configured.',
            }

        client = None
        try:
            client = self._create_client()
            url = (
                f"{self.config.endpoint.rstrip('/')}/documentintelligence/info"
                f"?api-version={self.config.api_version}"
            )
            response = client.send_request(HttpRequest('GET', url), logging_enable=False)
            if response.status_code == 200:
                return {
                    'status': 'healthy',
                    'provider': 'azure',
                    'api_version': self.config.api_version,
                    'model_id': self.config.model_id,
                }
            if response.status_code in {401, 403}:
                return {
                    'status': 'unauthorized',
                    'provider': 'azure',
                    'error_code': 'AZURE_AUTHENTICATION_ERROR',
                    'message': 'Azure rejected the configured credentials.',
                }
            return {
                'status': 'degraded',
                'provider': 'azure',
                'status_code': response.status_code,
                'message': 'Azure Document Intelligence health check failed.',
            }
        except (ServiceRequestTimeoutError, ServiceResponseTimeoutError, TimeoutError):
            return {
                'status': 'timeout',
                'provider': 'azure',
                'message': 'Azure Document Intelligence health check timed out.',
            }
        except OCRProviderError:
            return {
                'status': 'untrusted_endpoint',
                'provider': 'azure',
                'error_code': 'UNTRUSTED_OPERATION_URL',
            }
        except HttpResponseError as exc:
            if exc.status_code in {401, 403}:
                return {
                    'status': 'unauthorized',
                    'provider': 'azure',
                    'error_code': 'AZURE_AUTHENTICATION_ERROR',
                    'message': 'Azure rejected the configured credentials.',
                }
            return {
                'status': 'degraded',
                'provider': 'azure',
                'status_code': exc.status_code,
                'message': 'Azure Document Intelligence health check failed.',
            }
        except AzureError:
            return {
                'status': 'unreachable',
                'provider': 'azure',
                'message': 'Unable to reach Azure Document Intelligence.',
            }
        finally:
            if client is not None:
                client.close()

    def analyze_death_certificate(
        self,
        file_stream: BinaryIO,
        media_type: str,
        filename: str = '',
    ) -> OCRAnalysisResult:
        if not self.is_configured():
            raise OCRConfigurationError(
                'Cannot analyze document: Azure Document Intelligence is not configured.',
                error_code='UNCONFIGURED_PROVIDER',
            )
        if media_type.lower() not in ALLOWED_MEDIA_TYPES:
            raise UnsupportedDocumentTypeError(
                'OCR supports PDF, JPEG, and PNG evidence only.',
            )

        try:
            file_stream.seek(0, 2)
            file_size = file_stream.tell()
            file_stream.seek(0)
        except (AttributeError, OSError, ValueError):
            raise OCRProviderError(
                'The private evidence stream cannot be read.',
                error_code='FILE_READ_ERROR',
            ) from None
        if file_size <= 0:
            raise OCRProviderError('The evidence file is empty.', error_code='EMPTY_DOCUMENT') from None
        if file_size > MAX_DOCUMENT_BYTES:
            raise UnsupportedDocumentTypeError(
                'OCR evidence must not exceed the 10 MB upload limit.',
            )

        client = None
        try:
            client = self._create_client()
            poller = client.begin_analyze_document(
                model_id=self.config.model_id,
                body=file_stream,
                content_type=media_type.lower(),
                logging_enable=False,
            )
            result = poller.result(timeout=self.config.timeout)
        except (ServiceRequestTimeoutError, ServiceResponseTimeoutError, TimeoutError):
            raise OCRTimeoutError(
                'Azure Document Intelligence analysis timed out.',
                error_code='AZURE_TIMEOUT',
            ) from None
        except HttpResponseError as exc:
            self._raise_provider_error(exc)
        except OCRProviderError:
            raise
        except AzureError:
            raise OCRProviderError(
                'Azure Document Intelligence could not complete the request.',
                error_code='AZURE_SERVICE_ERROR',
            ) from None
        finally:
            if client is not None:
                client.close()

        return self._parse_result(result)

    @staticmethod
    def _raise_provider_error(exc: HttpResponseError) -> None:
        status_code = exc.status_code
        if status_code in {401, 403}:
            raise OCRProviderError(
                'Azure Document Intelligence rejected the configured credentials.',
                error_code='AZURE_AUTHENTICATION_ERROR',
                status_code=status_code,
            ) from None
        if status_code == 429:
            raise OCRRateLimitError(
                'Azure Document Intelligence is rate limiting requests.',
                error_code='AZURE_RATE_LIMITED',
            ) from None
        if status_code in {408, 504}:
            raise OCRTimeoutError(
                'Azure Document Intelligence analysis timed out.',
                error_code='AZURE_TIMEOUT',
            ) from None
        if status_code is not None and status_code >= 500:
            raise OCRProviderError(
                'Azure Document Intelligence is temporarily unavailable.',
                error_code='AZURE_SERVICE_UNAVAILABLE',
                status_code=status_code,
            ) from None
        if status_code == 404:
            code = 'AZURE_MODEL_NOT_FOUND'
            message = 'The configured Azure Document Intelligence model was not found.'
        elif status_code in {400, 413, 415, 422}:
            code = 'INVALID_DOCUMENT'
            message = 'Azure Document Intelligence could not process this document.'
        else:
            code = 'AZURE_REQUEST_REJECTED'
            message = 'Azure Document Intelligence rejected the request.'
        raise OCRProviderError(message, error_code=code, status_code=status_code) from None

    def _parse_result(self, result: Any) -> OCRAnalysisResult:
        extracted = ExtractedDeathCertificateData()
        candidates = self._get_key_value_candidates(result)
        candidates.extend(self._get_table_candidates(result))
        candidates.extend(self._get_page_line_candidates(result))

        field_results = {}
        field_confidences: Dict[str, float] = {}
        for field_name in extracted.to_dict():
            field_results[field_name] = {
                'value': None,
                'confidence': None,
                'status': 'unavailable',
                'source': None,
            }

        seen_fields = set()
        for candidate in candidates:
            field_name, value, confidence, page_number, source_text = candidate
            if field_name in seen_fields or not value:
                continue
            seen_fields.add(field_name)
            confidence = self._valid_confidence(confidence)
            if confidence is not None:
                field_confidences[field_name] = confidence
                field_status = (
                    'extracted'
                    if confidence >= self.config.confidence_threshold
                    else 'low_confidence'
                )
            else:
                field_status = 'confidence_unavailable'

            setattr(extracted, field_name, value)
            field_results[field_name] = {
                'value': value,
                'confidence': confidence,
                'status': field_status,
                'source': {
                    'page_number': page_number,
                    'text': self._source_text(source_text),
                },
            }

        # Preserve the old reference field while introducing the explicit alias.
        if extracted.certificate_reference_number is not None:
            extracted.death_certificate_number = extracted.certificate_reference_number
            field_results['death_certificate_number'] = field_results['certificate_reference_number'].copy()

        available_confidences = list(field_confidences.values())
        overall_confidence = round(mean(available_confidences), 3) if available_confidences else 0.0
        low_confidence_fields = [
            field for field, score in field_confidences.items()
            if score < self.config.confidence_threshold
        ]
        confidence_data = ConfidenceScoreData(
            overall_confidence=overall_confidence,
            field_confidences=field_confidences,
            confidence_threshold=self.config.confidence_threshold,
            low_confidence_fields=low_confidence_fields,
            is_high_confidence=bool(
                extracted.deceased_name
                and extracted.date_of_death
                and not low_confidence_fields
                and field_results['deceased_name']['confidence'] is not None
                and field_results['date_of_death']['confidence'] is not None
            ),
        )
        pages = self._get(result, 'pages', []) or []
        metadata = {'page_count': len(pages), 'api_version': self.config.api_version}
        return OCRAnalysisResult(
            is_successful=True,
            extracted_data=extracted,
            confidence_data=confidence_data,
            field_results=field_results,
            raw_metadata=metadata,
            provider_name='azure',
            model_id=self.config.model_id,
        )

    def _get_key_value_candidates(self, result):
        candidates = []
        for pair in self._get(result, 'key_value_pairs', []) or []:
            key = self._get(pair, 'key')
            value = self._get(pair, 'value')
            if key is None or value is None:
                continue
            label = self._get(key, 'content', '')
            value_text = self._get(value, 'content', '')
            confidence = self._get(pair, 'confidence')
            page_number = self._first_page_number(pair)
            candidates.extend(self._candidate_for_label(label, value_text, confidence, page_number))
        return candidates

    def _get_table_candidates(self, result):
        candidates = []
        for table in self._get(result, 'tables', []) or []:
            rows = defaultdict(dict)
            for cell in self._get(table, 'cells', []) or []:
                row = self._get(cell, 'row_index')
                column = self._get(cell, 'column_index')
                rows[row][column] = cell
            for cells in rows.values():
                if not cells:
                    continue
                ordered = [cells[index] for index in sorted(cells)]
                for label_cell, value_cell in zip(ordered, ordered[1:]):
                    label = self._get(label_cell, 'content', '')
                    value = self._get(value_cell, 'content', '')
                    page_number = self._first_page_number(value_cell) or self._first_page_number(table)
                    candidates.extend(self._candidate_for_label(label, value, None, page_number))
        return candidates

    def _get_page_line_candidates(self, result):
        candidates = []
        for page in self._get(result, 'pages', []) or []:
            lines = self._get(page, 'lines', []) or []
            page_number = self._get(page, 'page_number')
            for index, line in enumerate(lines):
                text = self._get(line, 'content', '')
                confidence = self._line_confidence(line, page)
                matched = self._candidate_for_label(text, None, confidence, page_number)
                if matched:
                    candidates.extend(matched)
                    continue
                exact_field = self._field_for_label(text)
                if exact_field and index + 1 < len(lines):
                    next_line = lines[index + 1]
                    next_text = self._get(next_line, 'content', '')
                    if next_text and not self._field_for_label(next_text):
                        source = f'{text.strip()}: {next_text.strip()}'
                        candidates.append((
                            exact_field,
                            next_text.strip(),
                            self._line_confidence(next_line, page),
                            page_number,
                            source,
                        ))
        return candidates

    def _candidate_for_label(self, label, value, confidence, page_number):
        field_name = self._field_for_label(label)
        if not field_name:
            return []
        if value is None:
            for alias in FIELD_LABELS[field_name]:
                match = re.match(
                    rf'^\s*{re.escape(alias)}\s*(?::|\s+-\s+)\s*(.+?)\s*$',
                    str(label),
                    flags=re.IGNORECASE,
                )
                if match:
                    value = match.group(1)
                    break
        value_text = self._clean_value(value)
        if not value_text:
            return []
        source_label = str(label).strip()
        return [(
            field_name,
            value_text,
            confidence,
            page_number,
            f'{source_label}: {value_text}',
        )]

    @staticmethod
    def _field_for_label(label):
        normalized = re.sub(r'[^a-z0-9]+', ' ', str(label or '').lower()).strip()
        if not normalized:
            return None
        for field_name, aliases in FIELD_LABELS.items():
            for alias in aliases:
                normalized_alias = re.sub(r'[^a-z0-9]+', ' ', alias.lower()).strip()
                if normalized == normalized_alias:
                    return field_name
        for field_name, aliases in FIELD_LABELS.items():
            for alias in aliases:
                pattern = rf'^\s*{re.escape(alias)}\s*(?::|\s+-\s+)\s*(.+?)\s*$'
                match = re.match(pattern, str(label), flags=re.IGNORECASE)
                if match:
                    return field_name
        return None

    @staticmethod
    def _clean_value(value):
        if value is None:
            return None
        cleaned = re.sub(r'\s+', ' ', str(value)).strip(' \t\r\n:;,-')
        return cleaned or None

    @staticmethod
    def _source_text(value):
        return str(value)[:256] if value else None

    @staticmethod
    def _valid_confidence(value):
        try:
            confidence = float(value)
        except (TypeError, ValueError):
            return None
        if not 0.0 <= confidence <= 1.0:
            return None
        return round(confidence, 3)

    @classmethod
    def _line_confidence(cls, line, page):
        line_spans = cls._get(line, 'spans', []) or []
        words = cls._get(page, 'words', []) or []
        if line_spans and words:
            start = cls._get(line_spans[0], 'offset')
            length = cls._get(line_spans[0], 'length')
            if isinstance(start, int) and isinstance(length, int):
                end = start + length
                scores = []
                for word in words:
                    word_spans = cls._get(word, 'span', None)
                    if word_spans is None:
                        word_spans = cls._get(word, 'spans', [])
                    if not isinstance(word_spans, (list, tuple)):
                        word_spans = [word_spans] if word_spans else []
                    for span in word_spans:
                        word_start = cls._get(span, 'offset')
                        word_length = cls._get(span, 'length')
                        if (
                            isinstance(word_start, int)
                            and isinstance(word_length, int)
                            and word_start < end
                            and word_start + word_length > start
                        ):
                            score = cls._valid_confidence(cls._get(word, 'confidence'))
                            if score is not None:
                                scores.append(score)
                            break
                if scores:
                    return round(mean(scores), 3)
        return cls._valid_confidence(cls._get(line, 'confidence'))

    @classmethod
    def _first_page_number(cls, item):
        regions = cls._get(item, 'bounding_regions', []) or []
        return cls._get(regions[0], 'page_number') if regions else None

    @staticmethod
    def _get(item, name, default=None):
        if isinstance(item, dict):
            return item.get(name, default)
        return getattr(item, name, default)
