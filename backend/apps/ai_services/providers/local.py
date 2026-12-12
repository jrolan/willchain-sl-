"""Local CPU OCR provider using PaddleOCR with selective Tesseract cross-checks."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
import importlib.util
import io
import math
import os
import re
import shutil
import sys
import threading
import time
from typing import Any, BinaryIO, Dict, List, Optional, Tuple

from PIL import Image, UnidentifiedImageError

from ..config import OCRConfig
from ..exceptions import OCRConfigurationError, OCRProcessingError, OCRTimeoutError, UnsupportedDocumentTypeError
from .base import (
    BaseDocumentIntelligenceProvider,
    ConfidenceScoreData,
    ExtractedDeathCertificateData,
    OCRAnalysisResult,
)


MAX_DOCUMENT_SIZE_BYTES = 10_000_000
MAX_IMAGE_PIXELS = 40_000_000
MODEL_DETECTION_NAME = 'PP-OCRv6_medium_det'
MODEL_RECOGNITION_NAME = 'PP-OCRv6_medium_rec'
_TESSERACT_LOCK = threading.Lock()

_FIELD_LABELS = {
    'deceased_name': (
        'full name of deceased', 'name of deceased', 'deceased full name',
        'deceased person', 'person deceased', 'deceased name', 'full name',
    ),
    'deceased_first_name': (
        'first names', 'given names', 'first name', 'given name', 'forename', 'name',
    ),
    'deceased_middle_name': (
        'middle name', 'additional name', 'other name', 'patronymic',
    ),
    'deceased_last_name': ('surname', 'family name', 'last name'),
    'date_of_birth': ('date of birth', 'date born', 'birth date', 'born on'),
    'date_of_death': (
        'date of death', 'date deceased', 'death date', 'passed on', 'died on', 'died',
    ),
    'certificate_reference_number': (
        'certificate reference number', 'death certificate number',
        'certificate reference', 'certificate ref number', 'certificate ref no',
        'certificate number', 'certificate no', 'certificate #',
        'document reference number', 'document reference', 'document number',
        'document no', 'document #', 'reference number', 'reference no',
        'reference #', 'ref number', 'ref no',         'ref #', 'registry reference', 'registry token',
        'serial number', 'serial no', 'serial #',
        'series number', 'series no', 'series',
    ),
    'place_of_death': (
        'place of death', 'place of passing', 'location at death',
        'location of death', 'usual city at demise', 'died at',
    ),
    'place_of_birth': ('place of birth', 'born at'),
    'issuing_authority': (
        'state body that issued the certificate', 'state body that issued certificate',
        'issuing authority', 'issue authority', 'state body',
        'registration authority', 'authority',
    ),
    'age_at_death': (
        'age at time of death', 'age at death', 'age at passing', 'completed age',
        'at the age of', 'aged', 'age',
    ),
    'registration_number': (
        'registration serial number', 'registration serial', 'registration number',
        'registration no',
    ),
    'registration_date': ('registration date', 'date of registration', 'registered on'),
    'entry_number': (
        'whereof a relevant entry no', 'whereof a relevant entry number',
        'relevant entry number', 'relevant entry no', 'entry serial number',
        'entry serial', 'entry number', 'entry no',
    ),
    'entry_date': (
        'entry date', 'date of entry', 'entry recorded', 'was made on',
        'made on', 'date made',
    ),
    'certification_date': ('certification date', 'date certified', 'certified on'),
    'issue_date': (
        'date of issue',
        'date issued',
        'certificate issued',
        'issue date',
        'issued on',
    ),
    'certifying_official': ('certifying official', 'certified by', 'registrar'),
    'gender': ('gender marker', 'recorded gender', 'reported sex', 'sex', 'gender'),
    'nationality': ('nationality', 'nationality of deceased'),
    'national_id_number': ('national id number', 'national identification number', 'identity number'),
    'father_name': ("father's name", 'father name', 'name of father'),
    'mother_name': ("mother's name", 'mother name', 'name of mother'),
}

_NON_EXTRACTABLE_LABELS = {
    'cause of death',
    'name of civil registry',
    'name of civil',
    'place of state registration',
}
_BOUNDARY_ONLY_LABELS = {
    'issued at',
}
_INLINE_SINGLE_WORD_LABELS = {
    'age',
    'authority',
    'gender',
    'name',
    'nationality',
    'patronymic',
    'registrar',
    'sex',
    'surname',
}

_CROSS_CHECK_FIELDS = {
    'deceased_name',
    'deceased_first_name',
    'deceased_middle_name',
    'deceased_last_name',
    'date_of_birth',
    'date_of_death',
    'certificate_reference_number',
    'registration_number',
    'entry_number',
}
_DATE_FIELDS = {
    'date_of_birth',
    'date_of_death',
    'registration_date',
    'entry_date',
    'certification_date',
    'issue_date',
}
_ENTRY_DATE_TEXT_PATTERN = re.compile(
    r'(?:the\s+)?\d{1,2}(?:st|nd|rd|th)?(?:\s+day of)?\s+'
    r'[A-Za-z]+[,]?\s+(?:month\s+)?[,]?\s*\d{4}(?:\s+year)?'
    r'|[A-Za-z]+\s+\d{1,2},?\s+\d{4}'
    r'|\d{1,2}[/-]\d{1,2}[/-]\d{4}'
    r'|\d{4}-\d{1,2}-\d{1,2}',
    re.IGNORECASE,
)
_INLINE_SENTENCE_FIELDS = {
    'date_of_death',
    'age_at_death',
    'entry_number',
    'entry_date',
}
_LONG_TEXT_FIELDS = {
    'place_of_death',
    'place_of_birth',
    'issuing_authority',
}
_INLINE_SENTENCE_LABELS = {
    'date_of_death': {'died on'},
    'age_at_death': {'at the age of'},
    'entry_number': {
        'whereof a relevant entry no',
        'whereof a relevant entry number',
        'relevant entry no',
        'relevant entry number',
    },
    'entry_date': {'was made on'},
}
_IDENTIFIER_FIELDS = {
    'certificate_reference_number',
    'registration_number',
    'entry_number',
    'national_id_number',
}
_PERSON_NAME_FIELDS = {
    'deceased_name',
    'deceased_first_name',
    'deceased_middle_name',
    'deceased_last_name',
    'father_name',
    'mother_name',
}
_NON_IDENTIFIER_VALUES = {
    'day of',
    'month',
    'year',
    'january',
    'february',
    'march',
    'april',
    'may',
    'june',
    'july',
    'august',
    'september',
    'october',
    'november',
    'december',
}
_NON_VALUE_TEXT = {
    'day of',
    'month',
    'year',
    'signature',
    'surname',
}
_CAPTION_VALUES = {
    'state',
    'region',
    'district',
    'city village',
    'in figures and words',
    'date month year',
    'name of civil',
    'registry office',
}
_PLACE_COMPONENT_CAPTIONS = {
    'state': 'country_state',
    'country': 'country_state',
    'country state': 'country_state',
    'province': 'region',
    'region': 'region',
    'district': 'district',
    'city village': 'city',
    'city': 'city',
    'village': 'city',
}


@dataclass(frozen=True)
class _OCRLine:
    page_number: int
    text: str
    confidence: Optional[float]
    box: Tuple[int, int, int, int]
    page_width: int
    page_height: int


@dataclass(frozen=True)
class _FieldCandidate:
    line: _OCRLine
    label_line: _OCRLine
    value: str
    box: Tuple[int, int, int, int]
    recognized_text: str
    identification_method: str
    association_score: float
    validation_status: str
    validation_reason: str = ''
    needs_review: bool = False
    alternatives: Tuple[str, ...] = ()
    matched_label: str = ''


class LocalDocumentIntelligenceProvider(BaseDocumentIntelligenceProvider):
    """CPU-only provider; model initialization is lazy and reused by the worker."""

    def __init__(self, config: OCRConfig):
        self.config = config
        self._paddle_engine = None
        self._paddle_initialization_seconds = 0.0
        self._last_pdf_open_seconds = 0.0
        self._last_pdf_render_seconds = []
        self._last_image_decode_seconds = 0.0
        self._configured_field_labels = self._field_labels()

    def is_configured(self) -> bool:
        return bool(
            self.config.local_detection_model_dir
            and self._model_directory_is_ready(self.config.local_detection_model_dir)
            and self.config.local_recognition_model_dir
            and self._model_directory_is_ready(self.config.local_recognition_model_dir)
            and self.config.local_tesseract_cmd
            and (
                os.path.isfile(self.config.local_tesseract_cmd)
                or shutil.which(self.config.local_tesseract_cmd)
            )
            and importlib.util.find_spec('paddleocr')
            and importlib.util.find_spec('paddle')
            and importlib.util.find_spec('pypdfium2')
            and importlib.util.find_spec('pytesseract')
            and importlib.util.find_spec('cv2')
        )

    def check_health(self) -> dict:
        configured = self.is_configured()
        return {
            'status': 'configured' if configured else 'configuration_required',
            'provider': 'local',
            'models_loaded': self._paddle_engine is not None,
            'message': (
                'Local CPU OCR dependencies, model files, and executable paths are configured; inference has not been smoke-tested.'
                if configured
                else 'Configure the local OCR model directories and Tesseract 5 executable.'
            ),
        }

    def analyze_death_certificate(
        self,
        file_stream: BinaryIO,
        media_type: str,
        filename: str = '',
    ) -> OCRAnalysisResult:
        total_started = time.perf_counter()
        if not self.is_configured():
            raise OCRConfigurationError(
                'Local OCR dependencies, model files, or Tesseract are not configured.',
                error_code='LOCAL_OCR_NOT_CONFIGURED',
            )
        stage_timings: Dict[str, Any] = {}
        started = time.perf_counter()
        content = self._read_document(file_stream, media_type)
        stage_timings['document_read_seconds'] = round(time.perf_counter() - started, 4)
        started = time.perf_counter()
        images = self._load_pages(content, media_type)
        stage_timings['page_loading_rendering_seconds'] = round(time.perf_counter() - started, 4)
        if media_type == 'application/pdf':
            stage_timings['pdf_open_seconds'] = round(self._last_pdf_open_seconds, 4)
            stage_timings['pdf_render_seconds_by_page'] = [
                round(value, 4) for value in self._last_pdf_render_seconds
            ]
        else:
            stage_timings['image_decode_seconds'] = round(
                self._last_image_decode_seconds,
                4,
            )
        if not images:
            raise OCRProcessingError('The document contains no readable pages.', error_code='EMPTY_DOCUMENT')

        paddle_lines: List[_OCRLine] = []
        tesseract_lines: List[_OCRLine] = []
        preprocessing_timings = []
        paddle_timings = []
        tesseract_timings = []
        initialization_before = self._paddle_initialization_seconds
        model_was_loaded = self._paddle_engine is not None
        for page_number, image in enumerate(images, start=1):
            started = time.perf_counter()
            prepared = self._preprocess_image(image)
            preprocessing_timings.append(round(time.perf_counter() - started, 4))
            started = time.perf_counter()
            paddle_lines.extend(self._run_paddle(prepared, page_number))
            paddle_timings.append(round(time.perf_counter() - started, 4))
            started = time.perf_counter()
            tesseract_lines.extend(self._run_tesseract_page(prepared, page_number))
            tesseract_timings.append(round(time.perf_counter() - started, 4))

        initialization_seconds = (
            self._paddle_initialization_seconds - initialization_before
        )
        if not model_was_loaded and paddle_timings:
            paddle_timings[0] = round(
                max(0.0, paddle_timings[0] - initialization_seconds),
                4,
            )
        stage_timings['preprocessing_seconds_by_page'] = preprocessing_timings
        stage_timings['paddle_inference_seconds_by_page'] = paddle_timings
        stage_timings['paddle_initialization_seconds'] = round(initialization_seconds, 4)
        stage_timings['tesseract_seconds_by_page'] = tesseract_timings
        started = time.perf_counter()
        candidates = self._extract_fields(paddle_lines)
        secondary_candidates = self._extract_fields(tesseract_lines)
        stage_timings['structured_extraction_seconds'] = round(time.perf_counter() - started, 4)
        started = time.perf_counter()
        machine_readable_zone = self._extract_machine_readable_zone(paddle_lines)
        mrz_candidates = machine_readable_zone.pop('candidates')
        stage_timings['machine_readable_zone_seconds'] = round(time.perf_counter() - started, 4)
        extracted = ExtractedDeathCertificateData()
        field_results: Dict[str, Dict[str, Any]] = {
            field_name: {
                'value': None,
                'confidence': None,
                'status': 'unavailable',
                'validation_status': 'unavailable',
                'source': None,
            }
            for field_name in extracted.to_dict()
        }
        field_confidences: Dict[str, float] = {}

        for field_name in extracted.to_dict():
            candidate = candidates.get(field_name)
            secondary_candidate = secondary_candidates.get(field_name)
            mrz_candidate = mrz_candidates.get(field_name)
            if candidate is None and secondary_candidate is None and mrz_candidate is None:
                continue

            result: Dict[str, Any] = {
                'value': None,
                'confidence': None,
                'status': 'unavailable',
                'validation_status': 'unavailable',
                'source': None,
            }
            if candidate is not None:
                confidence = candidate.line.confidence
                result.update(self._serialize_candidate(candidate, 'paddleocr'))
                result['confidence'] = confidence
                if candidate.validation_status == 'valid' and not candidate.needs_review:
                    setattr(extracted, field_name, candidate.value)
                    result['value'] = candidate.value
                    result['status'] = self._confidence_status(confidence)
                    if confidence is not None:
                        field_confidences[field_name] = confidence
                else:
                    result['status'] = 'needs_review'
                    if candidate.alternatives:
                        result['candidate_values'] = list(candidate.alternatives)
            elif secondary_candidate is not None:
                result['status'] = 'needs_review'
                result['validation_status'] = secondary_candidate.validation_status
                result['secondary_only'] = True
            elif mrz_candidate is not None:
                result['status'] = 'needs_review'
                result['validation_status'] = mrz_candidate.validation_status

            if field_name in _CROSS_CHECK_FIELDS:
                if secondary_candidate is not None:
                    result['secondary'] = self._serialize_candidate(
                        secondary_candidate,
                        'tesseract',
                    )
                    result['secondary']['confidence'] = secondary_candidate.line.confidence
                    if candidate is not None and (
                        candidate.validation_status != 'valid'
                        or secondary_candidate.validation_status != 'valid'
                        or self._normalized_field_value(field_name, candidate.value)
                        != self._normalized_field_value(field_name, secondary_candidate.value)
                    ):
                        result['status'] = 'needs_review'
                elif candidate is not None:
                    result['secondary'] = {
                        'engine': 'tesseract',
                        'value': None,
                        'confidence': None,
                        'status': 'unavailable',
                    }
                    result['status'] = 'crosscheck_unavailable'

            if mrz_candidate is not None:
                result['supplementary'] = self._serialize_candidate(
                    mrz_candidate,
                    'paddleocr_mrz',
                )
                if candidate is not None and (
                    candidate.validation_status != 'valid'
                    or self._normalized_field_value(field_name, candidate.value)
                    != self._normalized_field_value(field_name, mrz_candidate.value)
                ):
                    result['status'] = 'needs_review'
                elif candidate is None:
                    result['status'] = 'needs_review'
            field_results[field_name] = result

        place_components = self._extract_place_of_death_components(paddle_lines)
        if place_components:
            extracted.place_of_death_components = {
                name: component['value']
                for name, component in place_components.items()
            }
            component_pages = sorted({
                component['source']['page_number']
                for component in place_components.values()
            })
            field_results['place_of_death_components'] = {
                'value': extracted.place_of_death_components,
                'confidence': None,
                'status': 'extracted',
                'validation_status': 'valid',
                'identification_method': 'caption_hierarchy',
                'source': {
                    'engine': 'paddleocr',
                    'page_numbers': component_pages,
                },
                'components': place_components,
            }
            if field_results.get('place_of_death', {}).get('source'):
                field_results['place_of_death']['components'] = place_components

        if not extracted.deceased_name:
            parts = [
                extracted.deceased_first_name,
                extracted.deceased_middle_name,
                extracted.deceased_last_name,
            ]
            combined = ' '.join(part for part in parts if part)
            if combined:
                components = [
                    {
                        'field': field_name,
                        'page_number': field_results[field_name]['source']['page_number'],
                        'bounding_box': field_results[field_name]['source']['bounding_box'],
                    }
                    for field_name in (
                        'deceased_first_name',
                        'deceased_middle_name',
                        'deceased_last_name',
                    )
                    if field_results[field_name]['source']
                ]
                extracted.deceased_name = combined
                field_results['deceased_name'] = {
                    'value': combined,
                    'confidence': None,
                    'status': 'confidence_unavailable',
                    'validation_status': 'valid',
                    'identification_method': 'name_components',
                    'source': {
                        'engine': 'paddleocr',
                        'components': components,
                    },
                }

        mrz_name = mrz_candidates.get('deceased_name')
        if mrz_name is not None:
            name_result = field_results['deceased_name']
            name_result['supplementary'] = self._serialize_candidate(
                mrz_name,
                'paddleocr_mrz',
            )
            if extracted.deceased_name and (
                self._normalized_field_value('deceased_name', extracted.deceased_name)
                != self._normalized_field_value('deceased_name', mrz_name.value)
            ):
                name_result['status'] = 'needs_review'
            elif not extracted.deceased_name:
                name_result['status'] = 'needs_review'

        if extracted.certificate_reference_number:
            extracted.death_certificate_number = extracted.certificate_reference_number
            field_results['death_certificate_number'] = dict(
                field_results['certificate_reference_number'],
            )

        scores = list(field_confidences.values())
        low_confidence_fields = [
            field_name for field_name, score in field_confidences.items()
            if score < self.config.confidence_threshold
        ]
        confidence_data = ConfidenceScoreData(
            overall_confidence=round(sum(scores) / len(scores), 3) if scores else 0.0,
            field_confidences=field_confidences,
            confidence_threshold=self.config.confidence_threshold,
            low_confidence_fields=low_confidence_fields,
            is_high_confidence=bool(
                extracted.deceased_name
                and extracted.date_of_death
                and not low_confidence_fields
                and field_results['deceased_name']['status'] == 'extracted'
                and field_results['date_of_death']['status'] == 'extracted'
            ),
        )
        stage_timings['total_seconds'] = round(time.perf_counter() - total_started, 4)
        return OCRAnalysisResult(
            is_successful=True,
            extracted_data=extracted,
            confidence_data=confidence_data,
            field_results=field_results,
            raw_metadata={
                'page_count': len(images),
                'preprocessing': 'opencv-clahe-deskew-v1',
                'cpu_only': True,
                'model_reused': model_was_loaded,
                'timings_seconds': stage_timings,
                'machine_readable_zone': machine_readable_zone,
            },
            provider_name='local',
            model_id=f'{MODEL_DETECTION_NAME}+{MODEL_RECOGNITION_NAME}',
        )

    @staticmethod
    def _model_directory_is_ready(directory: str) -> bool:
        from pathlib import Path

        path = Path(directory)
        try:
            if not path.is_dir():
                return False
            files = {item.name.lower() for item in path.iterdir() if item.is_file()}
        except OSError:
            return False
        has_weights = any(name.endswith(('.pdiparams', '.pdparams')) for name in files)
        has_model = any(
            name.endswith(('.json', '.yml', '.yaml', '.pdmodel'))
            for name in files
        )
        return has_weights and has_model

    @staticmethod
    def _read_document(file_stream: BinaryIO, media_type: str) -> bytes:
        if media_type not in {'application/pdf', 'image/jpeg', 'image/png'}:
            raise UnsupportedDocumentTypeError()
        try:
            file_stream.seek(0)
            content = file_stream.read(MAX_DOCUMENT_SIZE_BYTES + 1)
        except (OSError, ValueError):
            raise OCRProcessingError('The private evidence file could not be read.', error_code='FILE_READ_ERROR') from None
        if not content:
            raise OCRProcessingError('The evidence file is empty.', error_code='EMPTY_DOCUMENT')
        if len(content) > MAX_DOCUMENT_SIZE_BYTES:
            raise OCRProcessingError('The evidence file exceeds the 10 MB limit.', error_code='DOCUMENT_TOO_LARGE')
        if media_type == 'application/pdf' and not content.startswith(b'%PDF-'):
            raise UnsupportedDocumentTypeError('The file content is not a valid PDF.', error_code='CORRUPTED_DOCUMENT')
        if media_type == 'image/jpeg' and not content.startswith(b'\xff\xd8\xff'):
            raise UnsupportedDocumentTypeError('The file content is not a valid JPEG.', error_code='CORRUPTED_DOCUMENT')
        if media_type == 'image/png' and not content.startswith(b'\x89PNG\r\n\x1a\n'):
            raise UnsupportedDocumentTypeError('The file content is not a valid PNG.', error_code='CORRUPTED_DOCUMENT')
        return content

    def _load_pages(self, content: bytes, media_type: str) -> List[np.ndarray]:
        import numpy as np

        self._last_pdf_open_seconds = 0.0
        self._last_pdf_render_seconds = []
        self._last_image_decode_seconds = 0.0
        if media_type != 'application/pdf':
            decode_started = time.perf_counter()
            try:
                with Image.open(io.BytesIO(content)) as image:
                    expected_format = 'JPEG' if media_type == 'image/jpeg' else 'PNG'
                    if image.format != expected_format:
                        raise UnsupportedDocumentTypeError(
                            'The image content does not match its media type.',
                            error_code='CORRUPTED_DOCUMENT',
                        )
                    width, height = image.size
                    if width * height > min(MAX_IMAGE_PIXELS, self.config.local_max_pixels):
                        raise UnsupportedDocumentTypeError(
                            'The image dimensions exceed the OCR pixel limit.',
                            error_code='IMAGE_TOO_LARGE',
                        )
                    image.verify()
            except UnsupportedDocumentTypeError:
                raise
            except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
                raise UnsupportedDocumentTypeError(
                    'The image is corrupted or unreadable.',
                    error_code='CORRUPTED_DOCUMENT',
                ) from None
            import cv2

            decoded = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_COLOR)
            if decoded is None:
                raise UnsupportedDocumentTypeError(
                    'The image is corrupted or unreadable.',
                    error_code='CORRUPTED_DOCUMENT',
                )
            self._last_image_decode_seconds = time.perf_counter() - decode_started
            return [decoded]

        import pypdfium2 as pdfium

        open_started = time.perf_counter()
        try:
            document = pdfium.PdfDocument(content)
        except Exception:
            raise UnsupportedDocumentTypeError(
                'The PDF is corrupted or unreadable.',
                error_code='CORRUPTED_DOCUMENT',
            ) from None
        self._last_pdf_open_seconds = time.perf_counter() - open_started
        try:
            page_count = len(document)
            if page_count < 1:
                raise UnsupportedDocumentTypeError('The PDF contains no pages.', error_code='EMPTY_DOCUMENT')
            if page_count > self.config.local_pdf_max_pages:
                raise UnsupportedDocumentTypeError(
                    'The PDF exceeds the configured page limit.',
                    error_code='PDF_PAGE_LIMIT',
                )
            pages = []
            used_pixels = 0
            for index in range(page_count):
                page = document[index]
                width_points, height_points = page.get_size()
                if not width_points or not height_points:
                    raise UnsupportedDocumentTypeError(
                        'The PDF contains a page with invalid dimensions.',
                        error_code='CORRUPTED_DOCUMENT',
                    )
                remaining_pixels = self.config.local_max_pixels - used_pixels
                if remaining_pixels <= 0:
                    raise UnsupportedDocumentTypeError(
                        'The PDF exceeds the OCR pixel limit.',
                        error_code='DOCUMENT_TOO_LARGE',
                    )
                scale = min(180.0 / 72.0, math.sqrt(remaining_pixels / (width_points * height_points)))
                render_started = time.perf_counter()
                bitmap = page.render(scale=scale)
                image = bitmap.to_numpy()
                if image.shape[0] * image.shape[1] > remaining_pixels:
                    raise UnsupportedDocumentTypeError(
                        'The rendered PDF exceeds the OCR pixel limit.',
                        error_code='DOCUMENT_TOO_LARGE',
                    )
                used_pixels += image.shape[0] * image.shape[1]
                import cv2

                rgb = np.asarray(bitmap.to_pil().convert('RGB'))
                pages.append(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
                bitmap.close()
                page.close()
                self._last_pdf_render_seconds.append(time.perf_counter() - render_started)
            return pages
        except UnsupportedDocumentTypeError:
            raise
        except Exception:
            raise UnsupportedDocumentTypeError(
                'The PDF contains corrupted or unreadable page data.',
                error_code='CORRUPTED_DOCUMENT',
            ) from None
        finally:
            document.close()

    @staticmethod
    def _preprocess_image(image: np.ndarray) -> np.ndarray:
        import cv2
        import numpy as np

        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
        enhanced = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
        edges = cv2.Canny(enhanced, 50, 150)
        min_line_length = max(80, int(image.shape[1] * 0.15))
        lines = cv2.HoughLinesP(
            edges,
            rho=1,
            theta=np.pi / 180,
            threshold=80,
            minLineLength=min_line_length,
            maxLineGap=20,
        )
        angles = []
        if lines is not None:
            for x1, y1, x2, y2 in lines[:, 0]:
                angle = math.degrees(math.atan2(y2 - y1, x2 - x1))
                if abs(angle) <= 7:
                    angles.append(angle)
        if angles:
            skew = float(np.median(angles))
            if 0.5 <= abs(skew) <= 7:
                height, width = enhanced.shape
                transform = cv2.getRotationMatrix2D((width / 2, height / 2), skew, 1.0)
                enhanced = cv2.warpAffine(
                    enhanced,
                    transform,
                    (width, height),
                    flags=cv2.INTER_CUBIC,
                    borderMode=cv2.BORDER_REPLICATE,
                )
        return cv2.cvtColor(enhanced, cv2.COLOR_GRAY2BGR)

    def _run_paddle(self, image: np.ndarray, page_number: int) -> List[_OCRLine]:
        engine = self._get_paddle_engine()
        try:
            predictions = engine.predict(input=image)
        except Exception:
            raise OCRProcessingError(
                'The local text-recognition engine could not process the evidence.',
                error_code='LOCAL_PADDLE_FAILED',
            ) from None
        height, width = image.shape[:2]
        lines = []
        for prediction in predictions or []:
            payload = getattr(prediction, 'json', prediction)
            if callable(payload):
                payload = payload()
            if isinstance(payload, str):
                import json

                try:
                    payload = json.loads(payload)
                except ValueError:
                    continue
            if not isinstance(payload, dict):
                continue
            data = payload.get('res', payload)
            if not isinstance(data, dict):
                continue
            texts = data.get('rec_texts')
            scores = data.get('rec_scores')
            boxes = data.get('rec_polys')
            if boxes is None:
                boxes = data.get('dt_polys')
            texts = [] if texts is None else texts
            scores = [] if scores is None else scores
            boxes = [] if boxes is None else boxes
            for index, text in enumerate(texts):
                text = str(text).strip()
                if not text:
                    continue
                box = self._absolute_box(boxes[index] if index < len(boxes) else None, width, height)
                score = self._valid_confidence(scores[index] if index < len(scores) else None)
                lines.append(_OCRLine(page_number, text, score, box, width, height))
        return lines

    def _get_paddle_engine(self):
        if self._paddle_engine is None:
            os.environ['PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT'] = '0'
            loaded_flags = sys.modules.get('paddlex.utils.flags')
            if loaded_flags is not None and getattr(
                loaded_flags,
                'ENABLE_MKLDNN_BYDEFAULT',
                False,
            ):
                raise OCRConfigurationError(
                    'PaddleX was initialized before the local CPU runtime setting; restart the worker.',
                    error_code='LOCAL_PADDLE_RUNTIME_ALREADY_INITIALIZED',
                )
            started = time.perf_counter()
            try:
                from paddleocr import PaddleOCR

                self._paddle_engine = PaddleOCR(
                    text_detection_model_name=MODEL_DETECTION_NAME,
                    text_detection_model_dir=self.config.local_detection_model_dir,
                    text_recognition_model_name=MODEL_RECOGNITION_NAME,
                    text_recognition_model_dir=self.config.local_recognition_model_dir,
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=False,
                    use_textline_orientation=False,
                    lang='en',
                    device='cpu',
                    cpu_threads=self.config.local_cpu_threads,
                )
            except Exception:
                raise OCRConfigurationError(
                    'PaddleOCR could not initialize with the configured local model files.',
                    error_code='LOCAL_PADDLE_INITIALIZATION_FAILED',
                ) from None
            finally:
                self._paddle_initialization_seconds += time.perf_counter() - started
        return self._paddle_engine

    def _field_labels(self) -> Dict[str, Tuple[str, ...]]:
        labels = {field_name: list(values) for field_name, values in _FIELD_LABELS.items()}
        for field_name, synonyms in self.config.local_field_label_synonyms.items():
            if field_name not in labels:
                raise OCRConfigurationError(
                    'LOCAL_OCR_FIELD_LABEL_SYNONYMS contains an unsupported field name.',
                    error_code='INVALID_LOCAL_FIELD_LABEL_SYNONYMS',
                )
            labels[field_name].extend(synonyms)
        return {
            field_name: tuple(dict.fromkeys(label.strip() for label in values if label.strip()))
            for field_name, values in labels.items()
        }

    def _find_label_matches(
        self,
        text: str,
    ) -> List[Tuple[Optional[str], str, int, int]]:
        labels = self._configured_field_labels
        patterns = [
            (field_name, label)
            for field_name, values in labels.items()
            for label in values
        ] + [
            (None, label)
            for label in _NON_EXTRACTABLE_LABELS | _BOUNDARY_ONLY_LABELS
        ]
        matches = []
        for field_name, label in sorted(patterns, key=lambda item: len(item[1]), reverse=True):
            expression = re.escape(label).replace(r'\ ', r'\s+')
            for match in re.finditer(
                rf'(?<![A-Za-z0-9]){expression}(?![A-Za-z0-9])',
                text,
                re.IGNORECASE,
            ):
                prefix = text[:match.start()].strip()
                if (
                    field_name is not None
                    and prefix
                    and not prefix.endswith((':', '|', ';'))
                    and len(self._normalize_label(label).split()) == 1
                    and self._normalize_label(label) not in _INLINE_SINGLE_WORD_LABELS
                ):
                    continue
                matches.append((field_name, label, match.start(), match.end()))

        accepted = []
        for candidate in sorted(matches, key=lambda item: (item[2], -(item[3] - item[2]))):
            if any(
                candidate[2] < existing[3] and candidate[3] > existing[2]
                for existing in accepted
            ):
                continue
            accepted.append(candidate)
        return accepted

    def _extract_fields(self, lines: List[_OCRLine]) -> Dict[str, _FieldCandidate]:
        observations: Dict[str, List[_FieldCandidate]] = {}
        ordered_lines = sorted(lines, key=lambda line: (line.page_number, line.box[1], line.box[0]))
        label_matches = {
            id(line): self._find_label_matches(line.text)
            for line in ordered_lines
        }

        for line in ordered_lines:
            matches = label_matches[id(line)]
            field_matches = [match for match in matches if match[0] is not None]
            for field_name, label, start, end in field_matches:
                next_start = min(
                    (match[2] for match in matches if match[2] >= end),
                    default=len(line.text),
                )
                inline_value = self._assemble_inline_value(
                    field_name,
                    line,
                    end,
                    next_start,
                    ordered_lines,
                    label_matches,
                )
                if inline_value is not None:
                    inline, recognized_text, value_line, method = inline_value
                    if field_name == 'place_of_death':
                        city_candidate = self._city_level_place_candidate(
                            line,
                            ordered_lines,
                            label_matches,
                            1.0,
                        )
                        if city_candidate is not None:
                            observations.setdefault(field_name, []).append(city_candidate)
                            continue
                    original_inline = inline
                    value_box = value_line.box
                    if field_name in _DATE_FIELDS and self._parse_date(inline) is None:
                        if field_name == 'entry_date':
                            inline, recognized_text, value_line = self._extend_inline_sentence_date(
                                line,
                                inline,
                                recognized_text,
                                value_line,
                                ordered_lines,
                                label_matches,
                            )
                            value_box = value_line.box
                        elif field_name not in _INLINE_SENTENCE_FIELDS:
                            inline, recognized_text, value_box = self._extend_inline_value(
                                field_name,
                                line,
                                inline,
                                recognized_text,
                                value_box,
                                ordered_lines,
                                label_matches,
                            )
                            value_line = self._line_with_value(
                                value_line,
                                inline,
                                recognized_text,
                                value_box,
                            )
                    elif field_name in _LONG_TEXT_FIELDS:
                        inline, recognized_text, value_box = self._extend_inline_value(
                            field_name,
                            line,
                            inline,
                            recognized_text,
                            value_box,
                            ordered_lines,
                            label_matches,
                        )
                        value_line = self._line_with_value(
                            value_line,
                            inline,
                            recognized_text,
                            value_box,
                        )
                    if self._is_non_value_text(inline):
                        continue
                    candidate = self._make_candidate(
                        field_name,
                        value_line,
                        line,
                        inline,
                        value_box,
                        recognized_text,
                        method,
                        1.0,
                    )
                    if field_name == 'place_of_death' and inline != original_inline:
                        candidate = replace(candidate, needs_review=True)
                    observations.setdefault(field_name, []).append(candidate)
                    continue

                nearby = self._nearby_candidates(
                    field_name,
                    line,
                    ordered_lines,
                    label_matches,
                )
                if not nearby:
                    continue
                valid_candidates = [candidate for candidate in nearby if candidate.validation_status == 'valid']
                ranked = valid_candidates or nearby
                best = ranked[0]
                alternatives = tuple(
                    candidate.value
                    for candidate in ranked[1:]
                    if candidate.validation_status == best.validation_status
                    if self._normalize(candidate.value) != self._normalize(best.value)
                    and best.association_score - candidate.association_score <= 0.08
                )
                if alternatives:
                    best = replace(best, needs_review=True, alternatives=(best.value,) + alternatives)
                elif best.validation_status != 'valid':
                    best = replace(best, needs_review=True)
                if field_name == 'place_of_death':
                    city_candidate = self._city_level_place_candidate(
                        line,
                        ordered_lines,
                        label_matches,
                        best.association_score,
                    )
                    if city_candidate is not None:
                        best = replace(
                            city_candidate,
                            needs_review=city_candidate.validation_status != 'valid',
                        )
                        observations.setdefault(field_name, []).append(best)
                        continue
                if field_name in _LONG_TEXT_FIELDS:
                    original_value = best.value
                    extended_value, recognized_text, value_box = self._extend_inline_value(
                        field_name,
                        line,
                        best.value,
                        best.recognized_text,
                        best.box,
                        ordered_lines,
                        label_matches,
                    )
                    if extended_value != best.value:
                        value_line = self._line_with_value(
                            best.line,
                            extended_value,
                            recognized_text,
                            value_box,
                        )
                        extended_candidate = self._make_candidate(
                            field_name,
                            value_line,
                            line,
                            extended_value,
                            value_box,
                            recognized_text,
                            best.identification_method,
                            best.association_score,
                        )
                        best = replace(
                            extended_candidate,
                            needs_review=bool(best.alternatives)
                            or extended_candidate.validation_status != 'valid'
                            or (
                                field_name == 'place_of_death'
                                and extended_value != original_value
                            ),
                            alternatives=best.alternatives,
                        )
                observations.setdefault(field_name, []).append(best)

        choices = []
        for field_name, field_candidates in observations.items():
            ranked = sorted(
                field_candidates,
                key=lambda item: (
                    item.validation_status != 'valid',
                    -item.association_score,
                ),
            )
            best = ranked[0]
            alternatives = tuple(
                candidate.value
                for candidate in ranked[1:]
                if candidate.validation_status == best.validation_status
                if self._normalize(candidate.value) != self._normalize(best.value)
                and best.association_score - candidate.association_score <= 0.08
            )
            if alternatives:
                best = replace(best, needs_review=True, alternatives=(best.value,) + alternatives)
            choices.append((field_name, best))

        selected: Dict[str, _FieldCandidate] = {}
        used_value_boxes = set()
        for field_name, candidate in sorted(
            choices,
            key=lambda item: item[1].association_score,
            reverse=True,
        ):
            key = (candidate.line.page_number, candidate.box)
            if key in used_value_boxes:
                candidate = replace(candidate, needs_review=True, alternatives=(candidate.value,))
            else:
                used_value_boxes.add(key)
            selected[field_name] = candidate
        return selected

    @staticmethod
    def _same_visual_row(first: _OCRLine, second: _OCRLine) -> bool:
        if first.page_number != second.page_number:
            return False
        first_height = max(1, first.box[3] - first.box[1])
        second_height = max(1, second.box[3] - second.box[1])
        overlap = max(
            0,
            min(first.box[3], second.box[3]) - max(first.box[1], second.box[1]),
        )
        return overlap / min(first_height, second_height) >= 0.35

    @staticmethod
    def _box_union(boxes: List[Tuple[int, int, int, int]]) -> Tuple[int, int, int, int]:
        return (
            min(box[0] for box in boxes),
            min(box[1] for box in boxes),
            max(box[2] for box in boxes),
            max(box[3] for box in boxes),
        )

    @staticmethod
    def _line_with_value(
        line: _OCRLine,
        value: str,
        recognized_text: str,
        box: Tuple[int, int, int, int],
    ) -> _OCRLine:
        return _OCRLine(
            page_number=line.page_number,
            text=recognized_text or value,
            confidence=line.confidence,
            box=box,
            page_width=line.page_width,
            page_height=line.page_height,
        )

    def _assemble_inline_value(
        self,
        field_name: str,
        label_line: _OCRLine,
        value_start: int,
        value_end: int,
        lines: List[_OCRLine],
        label_matches: Dict[int, List[Tuple[Optional[str], str, int, int]]],
    ) -> Optional[Tuple[str, str, _OCRLine, str]]:
        inline_sentence_label = any(
            matched_field == field_name
            and self._normalize_label(label) in _INLINE_SENTENCE_LABELS.get(field_name, set())
            for matched_field, label, _, _ in label_matches[id(label_line)]
        )
        fragments = []
        boxes = []
        confidences = []
        same_line_fragment = re.sub(
            r'^[\s:：\-–—|;,.]+',
            '',
            label_line.text[value_start:value_end],
        ).strip()
        if same_line_fragment and self._is_non_value_text(same_line_fragment):
            return None
        join_same_row = (
            inline_sentence_label
            or field_name in _PERSON_NAME_FIELDS
            or field_name in _DATE_FIELDS
        )
        if not same_line_fragment and not join_same_row:
            return None
        if same_line_fragment:
            left, top, right, bottom = label_line.box
            start_fraction = value_start / max(1, len(label_line.text))
            end_fraction = value_end / max(1, len(label_line.text))
            fragments.append(same_line_fragment)
            boxes.append((
                int(left + (right - left) * start_fraction),
                top,
                int(left + (right - left) * end_fraction),
                bottom,
            ))
            if label_line.confidence is not None:
                confidences.append(label_line.confidence)

        row_neighbors = sorted(
            (
                line for line in lines
                if line is not label_line
                and join_same_row
                and line.page_number == label_line.page_number
                and line.box[0] >= label_line.box[0]
                and self._same_visual_row(label_line, line)
            ),
            key=lambda line: (line.box[0], line.box[1]),
        )
        if (
            not same_line_fragment
            and (field_name in _PERSON_NAME_FIELDS or field_name in _DATE_FIELDS)
        ):
            has_left_value = any(
                line.box[2] <= label_line.box[0]
                and not label_matches[id(line)]
                and not self._is_non_value_text(line.text)
                and self._validate_field_value(field_name, self._clean_value(line.text))[0]
                == 'valid'
                for line in lines
                if line is not label_line and self._same_visual_row(label_line, line)
            )
            if has_left_value:
                return None
        added_neighbor = False
        for line in row_neighbors:
            matches = label_matches[id(line)]
            if matches:
                next_label_start = min(match[2] for match in matches)
                fragment = line.text[:next_label_start].strip()
                if fragment and not self._is_non_value_text(fragment):
                    fragments.append(fragment)
                    boxes.append(line.box)
                    if line.confidence is not None:
                        confidences.append(line.confidence)
                    added_neighbor = True
                break
            fragment = line.text.strip()
            if not fragment or self._is_non_value_text(fragment):
                continue
            fragments.append(fragment)
            boxes.append(line.box)
            if line.confidence is not None:
                confidences.append(line.confidence)
            added_neighbor = True

        value = self._clean_value(' '.join(fragments))
        if not value or self._is_non_value_text(value) or not boxes:
            return None
        box = self._box_union(boxes)
        candidate_line = _OCRLine(
            page_number=label_line.page_number,
            text=value,
            confidence=sum(confidences) / len(confidences) if confidences else None,
            box=box,
            page_width=label_line.page_width,
            page_height=label_line.page_height,
        )
        if added_neighbor:
            method = 'inline_row_value' if inline_sentence_label else 'right_of_label'
        else:
            method = 'inline_label_value'
        return value, value, candidate_line, method

    def _extend_inline_sentence_date(
        self,
        label_line: _OCRLine,
        value: str,
        recognized_text: str,
        value_line: _OCRLine,
        lines: List[_OCRLine],
        label_matches: Dict[int, List[Tuple[Optional[str], str, int, int]]],
    ) -> Tuple[str, str, _OCRLine]:
        if self._parse_date(value) is not None:
            return value, recognized_text, value_line

        current_value = value
        current_text = recognized_text
        boxes = [value_line.box]
        same_row = [
            line for line in lines
            if self._same_visual_row(label_line, line)
        ]
        previous_bottom = max(
            [label_line.box[3]] + [line.box[3] for line in same_row],
        )
        maximum_gap = max(
            (label_line.box[3] - label_line.box[1]) * 6,
            int(label_line.page_height * 0.03),
        )
        pending = sorted(
            (
                line for line in lines
                if line.page_number == label_line.page_number
                and line not in same_row
                and line.box[1] >= previous_bottom
            ),
            key=lambda line: (line.box[1], line.box[0]),
        )
        while pending:
            first = pending[0]
            row = [line for line in pending if self._same_visual_row(first, line)]
            pending = [line for line in pending if line not in row]
            row_top = min(line.box[1] for line in row)
            if row_top - previous_bottom > maximum_gap:
                break

            stop_after_row = False
            date_complete = False
            for line in sorted(row, key=lambda item: (item.box[0], item.box[1])):
                matches = label_matches[id(line)]
                if matches:
                    first_label_start = min(match[2] for match in matches)
                    fragment = line.text[:first_label_start].strip()
                    if fragment and not re.search(r'[()]', fragment):
                        current_value = f'{current_value} {fragment}'.strip()
                        current_text = f'{current_text} {fragment}'.strip()
                        boxes.append(line.box)
                    stop_after_row = True
                    break
                fragment = line.text.strip()
                if not fragment or re.search(r'[()]', fragment):
                    continue
                if date_complete and self._normalize_label(fragment) != 'year':
                    break
                current_value = f'{current_value} {fragment}'.strip()
                current_text = f'{current_text} {fragment}'.strip()
                boxes.append(line.box)
                if self._parse_date(current_value) is not None:
                    date_complete = True
                if date_complete and self._normalize_label(fragment) == 'year':
                    break
            if date_complete:
                candidate_line = self._line_with_value(
                    value_line,
                    current_value,
                    current_text,
                    self._box_union(boxes),
                )
                return current_value, current_text, candidate_line
            if stop_after_row:
                break
            previous_bottom = max(line.box[3] for line in row)

        return value, recognized_text, value_line

    def _nearby_candidates(
        self,
        field_name: str,
        label_line: _OCRLine,
        lines: List[_OCRLine],
        label_matches: Dict[int, List[Tuple[Optional[str], str, int, int]]],
    ) -> List[_FieldCandidate]:
        candidates = []
        inline_sentence_label = any(
            matched_field == field_name
            and self._normalize_label(label) in _INLINE_SENTENCE_LABELS.get(field_name, set())
            for matched_field, label, _, _ in label_matches[id(label_line)]
        )
        for line in lines:
            if line is label_line or line.page_number != label_line.page_number:
                continue
            if label_matches[id(line)]:
                continue
            text = self._clean_value(line.text)
            if not text or self._is_non_value_text(text):
                continue
            score, method = self._spatial_relationship(label_line, line)
            if inline_sentence_label and method in {'above_label', 'below_label'}:
                continue
            if score < 0.2:
                continue
            belongs_to_another_label = False
            for other_label in lines:
                if (
                    other_label is line
                    or other_label is label_line
                    or other_label.page_number != line.page_number
                ):
                    continue
                for other_field, _, _, _ in label_matches[id(other_label)]:
                    if other_field is None:
                        continue
                    competing_score, competing_method = self._spatial_relationship(
                        other_label,
                        line,
                    )
                    favors_rightward_label = (
                        method == 'left_of_label'
                        and competing_method == 'right_of_label'
                        and competing_score >= score - 0.05
                    )
                    if competing_score <= score + 0.05 and not favors_rightward_label:
                        continue
                    competing_candidate = self._make_candidate(
                        other_field,
                        line,
                        other_label,
                        text,
                        line.box,
                        text,
                        competing_method,
                        competing_score,
                    )
                    if competing_candidate.validation_status == 'valid':
                        belongs_to_another_label = True
                        break
                if belongs_to_another_label:
                    break
            if belongs_to_another_label:
                continue
            candidates.append(self._make_candidate(
                field_name,
                line,
                label_line,
                text,
                line.box,
                text,
                method,
                score,
            ))
        candidates.sort(
            key=lambda candidate: (
                candidate.validation_status != 'valid',
                -candidate.association_score,
            ),
        )
        return candidates

    def _extend_inline_value(
        self,
        field_name: str,
        label_line: _OCRLine,
        value: str,
        recognized_text: str,
        box: Tuple[int, int, int, int],
        lines: List[_OCRLine],
        label_matches: Dict[int, List[Tuple[Optional[str], str, int, int]]],
    ) -> Tuple[str, str, Tuple[int, int, int, int]]:
        is_date = field_name in _DATE_FIELDS
        is_long_text = field_name in _LONG_TEXT_FIELDS
        if not is_date and not is_long_text:
            return value, recognized_text, box
        if is_date and self._parse_date(value) is not None:
            return value, recognized_text, box

        maximum_lines = 4 if is_date else 6
        combined = value
        source_text = recognized_text
        left, top, right, bottom = box
        previous_line = label_line
        added = 0
        for line in lines:
            if line.page_number != label_line.page_number or line.box[1] < label_line.box[3]:
                continue
            if line is label_line:
                continue
            if (
                line.box == box
                and self._clean_value(line.text) == self._clean_value(recognized_text)
            ):
                previous_line = line
                continue
            if line.box[1] < previous_line.box[3]:
                continue
            gap = line.box[1] - previous_line.box[3]
            line_height = max(1, previous_line.box[3] - previous_line.box[1])
            if gap > max(line_height * 4, int(label_line.page_height * 0.03)):
                break
            caption = self._normalize_label(line.text)
            if self._is_non_value_text(line.text) and not (
                is_date and caption in {'day of', 'month', 'year'}
            ):
                previous_line = line
                continue
            matches = label_matches[id(line)]
            if matches or any(
                other_label is not label_line
                and other_label.page_number == line.page_number
                and label_matches[id(other_label)]
                and self._same_visual_row(line, other_label)
                for other_label in lines
            ):
                break
            horizontal_overlap = max(
                0,
                min(right, line.box[2]) - max(left, line.box[0]),
            )
            center_delta = abs(
                (left + right) / 2 - (line.box[0] + line.box[2]) / 2,
            )
            if (
                horizontal_overlap == 0
                and center_delta > max(right - left, line.box[2] - line.box[0]) * 1.5
            ):
                break
            combined = f'{combined} {self._clean_value(line.text)}'.strip()
            source_text = f'{source_text} {self._clean_value(line.text)}'.strip()
            left = min(left, line.box[0])
            top = min(top, line.box[1])
            right = max(right, line.box[2])
            bottom = max(bottom, line.box[3])
            previous_line = line
            added += 1
            if is_date and self._parse_date(combined) is not None:
                break
            if added >= maximum_lines:
                break
        return combined, source_text, (left, top, right, bottom)

    def _city_level_place_candidate(
        self,
        label_line: _OCRLine,
        lines: List[_OCRLine],
        label_matches: Dict[int, List[Tuple[Optional[str], str, int, int]]],
        association_score: float,
    ) -> Optional[_FieldCandidate]:
        values = []
        city_captions = []
        inline_city_values = []
        previous_line = label_line
        ordered_lines = sorted(
            lines,
            key=lambda line: (line.page_number, line.box[1], line.box[0]),
        )
        for line in ordered_lines:
            if line.page_number != label_line.page_number or line is label_line:
                continue
            if line.box[1] < label_line.box[3] or line.box[1] < previous_line.box[3]:
                continue
            gap = line.box[1] - previous_line.box[3]
            line_height = max(1, previous_line.box[3] - previous_line.box[1])
            if gap > max(line_height * 6, int(label_line.page_height * 0.03)):
                break

            normalized = self._normalize_label(line.text)
            if normalized == 'city village':
                city_captions.append(line)
                previous_line = line
                continue
            inline_component = re.match(
                r'^\s*(country|state|province|region|district|city|village)\s*[:\-]\s*(.+?)\s*$',
                line.text,
                re.IGNORECASE,
            )
            if inline_component:
                if _PLACE_COMPONENT_CAPTIONS.get(
                    self._normalize_label(inline_component.group(1)),
                ) == 'city':
                    inline_city_values.append((line, inline_component.group(2).strip()))
                previous_line = line
                continue
            if self._is_non_value_text(line.text):
                previous_line = line
                continue

            if label_matches[id(line)] or any(
                other_label is not label_line
                and other_label.page_number == line.page_number
                and label_matches[id(other_label)]
                and self._same_visual_row(line, other_label)
                for other_label in ordered_lines
            ):
                break
            if self._clean_value(line.text):
                values.append(line)
                previous_line = line

        if inline_city_values:
            city_value_line, recognized_text = inline_city_values[-1]
            value = re.sub(
                r'^(?:the\s+)?city\s+of\s+',
                '',
                recognized_text,
                flags=re.IGNORECASE,
            ).strip()
            return self._make_candidate(
                'place_of_death',
                city_value_line,
                label_line,
                value,
                city_value_line.box,
                city_value_line.text,
                'city_level_place',
                association_score,
            ) if value else None

        if not city_captions or not values:
            return None
        city_caption = city_captions[-1]
        caption_center = (city_caption.box[1] + city_caption.box[3]) / 2
        city_value_line = min(
            values,
            key=lambda line: abs((line.box[1] + line.box[3]) / 2 - caption_center),
        )
        city_value_center = (city_value_line.box[1] + city_value_line.box[3]) / 2
        if abs(city_value_center - caption_center) > max(
            (city_caption.box[3] - city_caption.box[1]) * 4,
            int(label_line.page_height * 0.03),
        ):
            return None

        recognized_text = self._clean_value(city_value_line.text)
        value = re.sub(
            r'^(?:the\s+)?city\s+of\s+',
            '',
            recognized_text,
            flags=re.IGNORECASE,
        ).strip()
        if not value:
            return None
        return self._make_candidate(
            'place_of_death',
            city_value_line,
            label_line,
            value,
            city_value_line.box,
            recognized_text,
            'city_level_place',
            association_score,
        )

    def _extract_place_of_death_components(
        self,
        lines: List[_OCRLine],
    ) -> Dict[str, Dict[str, Any]]:
        ordered_lines = sorted(
            lines,
            key=lambda line: (line.page_number, line.box[1], line.box[0]),
        )
        for label_line in ordered_lines:
            matches = self._find_label_matches(label_line.text)
            place_labels = [
                (label, start, end)
                for field_name, label, start, end in matches
                if field_name == 'place_of_death'
            ]
            if not place_labels:
                continue

            _, _, label_end = place_labels[0]
            next_start = min(
                (start for _, _, start, _ in matches if start >= label_end),
                default=len(label_line.text),
            )
            pending_value = self._clean_value(label_line.text[label_end:next_start])
            pending_lines = [label_line] if pending_value else []
            if not pending_value:
                row_values = sorted(
                    (
                        line for line in ordered_lines
                        if line is not label_line
                        and line.page_number == label_line.page_number
                        and line.box[0] >= label_line.box[2]
                        and self._same_visual_row(label_line, line)
                        and not self._find_label_matches(line.text)
                        and not self._is_non_value_text(line.text)
                    ),
                    key=lambda line: line.box[0],
                )
                if row_values:
                    pending_value = self._clean_value(row_values[0].text)
                    pending_lines = [row_values[0]]
            components: Dict[str, Dict[str, Any]] = {}
            previous_line = label_line

            for line in ordered_lines:
                if line.page_number != label_line.page_number or line is label_line:
                    continue
                if line.box[1] < label_line.box[3] or line.box[1] < previous_line.box[3]:
                    continue
                gap = line.box[1] - previous_line.box[3]
                line_height = max(1, previous_line.box[3] - previous_line.box[1])
                if gap > max(line_height * 6, int(label_line.page_height * 0.03)):
                    break

                line_matches = self._find_label_matches(line.text)
                if line_matches:
                    break

                inline_component = re.match(
                    r'^\s*(country|state|province|region|district|city|village)\s*[:\-]\s*(.+?)\s*$',
                    line.text,
                    re.IGNORECASE,
                )
                if inline_component:
                    component_name = _PLACE_COMPONENT_CAPTIONS.get(
                        self._normalize_label(inline_component.group(1)),
                    )
                    component_value = self._clean_value(inline_component.group(2))
                    if component_name and component_value:
                        components[component_name] = {
                            'value': component_value,
                            'recognized_text': line.text,
                            'source': {
                                'engine': 'paddleocr',
                                'page_number': line.page_number,
                                'bounding_box': self._normalized_box(line.box, line),
                            },
                        }
                        pending_value = ''
                        pending_lines = []
                        previous_line = line
                        continue

                caption = self._normalize_label(line.text.strip('()[]{}:;,. '))
                component_name = _PLACE_COMPONENT_CAPTIONS.get(caption)
                if component_name:
                    if pending_value and pending_lines:
                        value = pending_value
                        recognized_text = pending_value
                        source_line = pending_lines[0]
                        if component_name == 'city':
                            value = re.sub(
                                r'^(?:the\s+)?city\s+of\s+',
                                '',
                                value,
                                flags=re.IGNORECASE,
                            ).strip()
                        if value:
                            components[component_name] = {
                                'value': value,
                                'recognized_text': recognized_text,
                                'source': {
                                    'engine': 'paddleocr',
                                    'page_number': source_line.page_number,
                                    'bounding_box': self._normalized_box(
                                        source_line.box,
                                        source_line,
                                    ),
                                },
                            }
                    pending_value = ''
                    pending_lines = []
                    previous_line = line
                    continue

                if self._is_non_value_text(line.text):
                    previous_line = line
                    continue
                clean_value = self._clean_value(line.text)
                if clean_value:
                    pending_value = clean_value
                    pending_lines = [line]
                previous_line = line

            if components:
                return components
        return {}

    @staticmethod
    def _spatial_relationship(
        label_line: _OCRLine,
        value_line: _OCRLine,
    ) -> Tuple[float, str]:
        label_left, label_top, label_right, label_bottom = label_line.box
        value_left, value_top, value_right, value_bottom = value_line.box
        label_height = max(1, label_bottom - label_top)
        value_height = max(1, value_bottom - value_top)
        label_width = max(1, label_right - label_left)
        value_width = max(1, value_right - value_left)
        vertical_overlap = max(0, min(label_bottom, value_bottom) - max(label_top, value_top))
        overlap_ratio = vertical_overlap / max(1, min(label_height, value_height))

        if overlap_ratio >= 0.35:
            gap = max(0, max(label_left - value_right, value_left - label_right))
            max_gap = max(label_height * 12, int(label_line.page_width * 0.4))
            if gap <= max_gap:
                vertical_delta = abs(
                    (label_top + label_bottom) / 2 - (value_top + value_bottom) / 2,
                ) / max(label_height, value_height)
                score = 0.98 - min(0.28, gap / max(1, max_gap) * 0.28)
                score -= min(0.18, vertical_delta * 0.08)
                method = 'right_of_label' if value_left >= label_left else 'left_of_label'
                return round(max(0.2, score), 4), method

        if value_top >= label_bottom:
            vertical_gap = value_top - label_bottom
        elif label_top >= value_bottom:
            vertical_gap = label_top - value_bottom
        else:
            vertical_gap = 0
        max_vertical_gap = max(label_height * 6, value_height * 4)
        horizontal_center_delta = abs(
            (label_left + label_right) / 2 - (value_left + value_right) / 2,
        )
        horizontal_alignment_limit = max(label_width, value_width) + label_height * 2
        if (
            vertical_gap <= max_vertical_gap
            and horizontal_center_delta <= horizontal_alignment_limit
        ):
            vertical_score = 0.78 - 0.22 * vertical_gap / max(1, max_vertical_gap)
            horizontal_score = 0.08 * (
                1 - horizontal_center_delta / max(1, horizontal_alignment_limit)
            )
            method = 'below_label' if value_top >= label_bottom else 'above_label'
            reading_order_adjustment = 0.1 if method == 'above_label' else 0.0
            return round(max(0.2, vertical_score + horizontal_score - reading_order_adjustment), 4), method
        return 0.0, ''

    def _make_candidate(
        self,
        field_name: str,
        line: _OCRLine,
        label_line: _OCRLine,
        value: str,
        box: Tuple[int, int, int, int],
        recognized_text: str,
        method: str,
        score: float,
    ) -> _FieldCandidate:
        clean_value = self._clean_value(value)
        if field_name in _DATE_FIELDS and method != 'machine_readable_zone_supplemental':
            parsed_date = (
                self._parse_entry_date(clean_value)
                if field_name == 'entry_date'
                else self._parse_date(clean_value)
            )
            if parsed_date is not None:
                clean_value = parsed_date.strftime('%d %B %Y')
        if field_name == 'certificate_reference_number':
            serial_match = re.search(
                r'\b(?:no\.?|number|serial)\s*([A-Z0-9][A-Z0-9/-]*)\s*$',
                clean_value,
                re.IGNORECASE,
            )
            if serial_match:
                clean_value = serial_match.group(1)
        validation_status, reason = self._validate_field_value(field_name, clean_value)
        matched_label = next(
            (
                label_line.text[start:end]
                for matched_field, _, start, end in self._find_label_matches(label_line.text)
                if matched_field == field_name
            ),
            '',
        )
        return _FieldCandidate(
            line=line,
            label_line=label_line,
            value=clean_value,
            box=box,
            recognized_text=recognized_text,
            identification_method=method,
            association_score=score,
            validation_status=validation_status,
            validation_reason=reason,
            matched_label=matched_label,
        )

    @classmethod
    def _is_non_value_text(cls, value: str) -> bool:
        normalized = cls._normalize_label(value)
        return (
            bool(re.search(r'[()]', value))
            or normalized in _CAPTION_VALUES
            or normalized in _NON_VALUE_TEXT
        )

    @classmethod
    def _validate_field_value(cls, field_name: str, value: str) -> Tuple[str, str]:
        normalized = cls._normalize_label(value)
        if not value or not re.search(r'[A-Za-z0-9]', value):
            return 'invalid', 'empty_or_punctuation_only'
        if cls._is_non_value_text(value):
            return 'invalid', 'document_caption_not_value'
        if field_name in _PERSON_NAME_FIELDS and cls._parse_date(value) is not None:
            return 'invalid', 'date_not_a_person_name'
        if field_name in _DATE_FIELDS:
            parsed_date = (
                cls._parse_entry_date(value)
                if field_name == 'entry_date'
                else cls._parse_date(value)
            )
            if parsed_date is None:
                return 'invalid', 'invalid_or_incomplete_date'
            return 'valid', ''
        if field_name == 'age_at_death':
            match = re.fullmatch(
                r'(\d{1,3})(?:\s*(?:years?|yrs?|months?|days?))?[.,]?',
                value,
                re.IGNORECASE,
            )
            if not match or int(match.group(1)) > 130:
                return 'invalid', 'invalid_age_format_or_range'
            return 'valid', ''
        elif field_name == 'gender':
            if cls._normalize_label(value.strip('.,')) not in {'m', 'f', 'male', 'female', 'other'}:
                return 'invalid', 'unrecognized_sex_or_gender_value'
            return 'valid', ''
        elif field_name in _IDENTIFIER_FIELDS:
            if normalized in _NON_IDENTIFIER_VALUES:
                return 'invalid', 'document_caption_not_identifier'
            if len(re.sub(r'[^A-Za-z0-9]', '', value)) < 2:
                return 'invalid', 'identifier_requires_alphanumeric_value'
            return 'valid', ''
        if not re.search(r'[A-Za-z]', value):
            return 'invalid', 'text_value_requires_letters'
        return 'valid', ''

    @staticmethod
    def _clean_value(value: str) -> str:
        value = re.sub(r'\s+', ' ', value).strip(' \t:：-–—|;')
        return value

    @staticmethod
    def _parse_date(value: str) -> Optional[datetime]:
        normalized = re.sub(r'\bthe\s+', '', value.strip('.,; '), flags=re.IGNORECASE)
        normalized = re.sub(
            r'\b(\d{1,2})(?:st|nd|rd|th)\b',
            r'\1',
            normalized,
            flags=re.IGNORECASE,
        )
        normalized = re.sub(r'(?<=\d)(?=[A-Za-z])|(?<=[A-Za-z])(?=\d)', ' ', normalized)
        normalized = re.sub(r'\b(\d{1,2})(?:st|nd|rd|th)\s+day of\b', r'\1', normalized, flags=re.IGNORECASE)
        normalized = re.sub(r'\bday of\b|\b(?:month|year)\b', ' ', normalized, flags=re.IGNORECASE)
        normalized = re.sub(r'\s+', ' ', normalized).strip()
        for date_format in (
            '%d/%m/%Y',
            '%d-%m-%Y',
            '%Y-%m-%d',
            '%d %B %Y',
            '%d %B, %Y',
            '%d %b %Y',
            '%d %b, %Y',
            '%B %d, %Y',
            '%b %d, %Y',
        ):
            try:
                return datetime.strptime(normalized, date_format)
            except ValueError:
                continue
        return None

    @classmethod
    def _parse_entry_date(cls, value: str) -> Optional[datetime]:
        if not _ENTRY_DATE_TEXT_PATTERN.fullmatch(value.strip()):
            return None
        return cls._parse_date(value)

    @classmethod
    def _normalized_field_value(cls, field_name: str, value: str) -> str:
        if field_name in _DATE_FIELDS:
            parsed = cls._parse_date(value)
            if parsed is not None:
                return parsed.strftime('%Y-%m-%d')
        if field_name == 'gender':
            return {
                'm': 'male',
                'f': 'female',
                'x': 'other',
            }.get(cls._normalize(value), cls._normalize(value))
        return cls._normalize(value)

    @staticmethod
    def _serialize_candidate(candidate: _FieldCandidate, engine: str) -> Dict[str, Any]:
        valid = candidate.validation_status == 'valid' and not candidate.needs_review
        source = {
            'engine': engine,
            'page_number': candidate.line.page_number,
            'bounding_box': LocalDocumentIntelligenceProvider._normalized_box(
                candidate.box,
                candidate.line,
            ),
            'label_bounding_box': LocalDocumentIntelligenceProvider._normalized_box(
                candidate.label_line.box,
                candidate.label_line,
            ),
        }
        serialized = {
            'value': candidate.value if valid else None,
            'recognized_text': candidate.recognized_text,
            'identification_method': candidate.identification_method,
            'matched_label': candidate.matched_label or None,
            'association_confidence': candidate.association_score,
            'validation_status': candidate.validation_status,
            'status': (
                'needs_review'
                if candidate.needs_review or candidate.validation_status != 'valid'
                else 'extracted'
            ),
            'source': source,
        }
        if candidate.validation_reason:
            serialized['validation_reason'] = candidate.validation_reason
        if candidate.alternatives:
            serialized['candidate_values'] = list(candidate.alternatives)
        return serialized

    def _extract_machine_readable_zone(
        self,
        lines: List[_OCRLine],
    ) -> Dict[str, Any]:
        zone_lines = []
        for line in lines:
            compact = re.sub(r'\s+', '', line.text.upper())
            if (
                len(compact) >= 20
                and compact.count('<') >= 2
                and re.fullmatch(r'[A-Z0-9<]+', compact)
            ):
                zone_lines.append((line, compact))

        pages = sorted({line.page_number for line, _ in zone_lines})
        metadata: Dict[str, Any] = {
            'detected': bool(zone_lines),
            'pages': pages,
            'status': 'not_detected' if not zone_lines else 'detected_unparsed',
            'parsed_field_names': [],
            'format': None if not zone_lines else 'unverified',
            'check_digit_validation': (
                'not_applicable'
                if not zone_lines
                else 'not_defined_by_specimen'
            ),
            'candidates': {},
        }
        pairs = []
        for first, first_text in zone_lines:
            for second, second_text in zone_lines:
                if first.page_number != second.page_number or second.box[1] <= first.box[1]:
                    continue
                first_height = max(1, first.box[3] - first.box[1])
                gap = second.box[1] - first.box[3]
                if 0 <= gap <= max(first_height * 6, int(first.page_height * 0.05)):
                    pairs.append((first, first_text, second, second_text))

        if len(pairs) != 1:
            if pairs:
                metadata['status'] = 'ambiguous_zone'
            return metadata

        name_line, name_text, detail_line, detail_text = pairs[0]
        name_match = re.fullmatch(
            r'DC[A-Z]{3}(?P<surname>[A-Z]+)<<'
            r'(?P<given>[A-Z]+(?:<[A-Z]+)*)<{3,}',
            name_text,
        )
        detail_match = re.fullmatch(
            r'DC(?P<number>[A-Z0-9]{2,16})<\d[A-Z]{3}'
            r'(?P<birth>\d{6})\d(?P<gender>[A-Z<])'
            r'(?P<death>\d{6})\d<+(?P<trailer>[A-Z0-9]{2})',
            detail_text,
        )
        if detail_match:
            metadata['format'] = 'custom_verification_zone_unverified'
        candidates: Dict[str, _FieldCandidate] = {}

        def add_candidate(field_name: str, value: str, source_line: _OCRLine, recognized: str):
            candidate = self._make_candidate(
                field_name,
                source_line,
                source_line,
                value,
                source_line.box,
                recognized,
                'machine_readable_zone_supplemental',
                1.0,
            )
            if candidate.validation_status == 'valid':
                candidates[field_name] = candidate

        if name_match:
            surname = name_match.group('surname').replace('<', ' ')
            given_names = name_match.group('given').replace('<', ' ')
            full_name = f'{given_names} {surname}'.strip()
            add_candidate('deceased_name', full_name, name_line, full_name)
        if detail_match:
            number = detail_match.group('number')
            add_candidate('certificate_reference_number', number, detail_line, number)
            gender = {'M': 'male', 'F': 'female', 'X': 'other'}.get(
                detail_match.group('gender'),
            )
            if gender:
                add_candidate('gender', gender, detail_line, gender)
            for field_name, date_key in (
                ('date_of_birth', 'birth'),
                ('date_of_death', 'death'),
            ):
                date_digits = detail_match.group(date_key)
                try:
                    month = int(date_digits[2:4])
                    day = int(date_digits[4:6])
                    year_part = int(date_digits[:2])
                    current_year = datetime.now().year
                    year = (current_year // 100) * 100 + year_part
                    if year > current_year:
                        year -= 100
                    parsed = datetime(year, month, day)
                except ValueError:
                    continue
                value = parsed.strftime('%Y-%m-%d')
                add_candidate(field_name, value, detail_line, value)

        metadata['candidates'] = candidates
        metadata['parsed_field_names'] = sorted(candidates)
        metadata['status'] = 'supplementary_parsed' if candidates else 'detected_unparsed'
        return metadata

    def _run_tesseract(
        self,
        image: np.ndarray,
        box: Tuple[int, int, int, int],
    ) -> Tuple[str, Optional[float]]:
        import cv2
        import pytesseract
        from pytesseract import Output
        from pytesseract.pytesseract import TesseractNotFoundError

        height, width = image.shape[:2]
        left, top, right, bottom = box
        margin_x = max(4, int((right - left) * 0.08))
        margin_y = max(4, int((bottom - top) * 0.2))
        left, top = max(0, left - margin_x), max(0, top - margin_y)
        right, bottom = min(width, right + margin_x), min(height, bottom + margin_y)
        crop = image[top:bottom, left:right]
        if crop.size == 0:
            return '', None
        try:
            with _TESSERACT_LOCK:
                previous_cmd = pytesseract.pytesseract.tesseract_cmd
                pytesseract.pytesseract.tesseract_cmd = self.config.local_tesseract_cmd
                try:
                    data = pytesseract.image_to_data(
                        crop,
                        lang=self.config.local_tesseract_language,
                        config='--psm 6',
                        output_type=Output.DICT,
                        timeout=self.config.local_tesseract_timeout,
                    )
                finally:
                    pytesseract.pytesseract.tesseract_cmd = previous_cmd
        except TesseractNotFoundError:
            raise OCRConfigurationError(
                'The configured Tesseract executable is unavailable.',
                error_code='LOCAL_TESSERACT_NOT_FOUND',
            ) from None
        except RuntimeError as exc:
            if str(exc) == 'Tesseract process timeout':
                raise OCRTimeoutError(
                    'The local secondary OCR engine timed out.',
                    error_code='LOCAL_TESSERACT_TIMEOUT',
                ) from None
            raise OCRProcessingError(
                'The local secondary OCR engine could not process a critical field.',
                error_code='LOCAL_TESSERACT_FAILED',
            ) from None
        except Exception:
            raise OCRProcessingError(
                'The local secondary OCR engine could not process a critical field.',
                error_code='LOCAL_TESSERACT_FAILED',
            ) from None
        words = []
        scores = []
        for text, confidence in zip(data.get('text', []), data.get('conf', [])):
            text = str(text).strip()
            if text:
                words.append(text)
            try:
                value = float(confidence) / 100
            except (TypeError, ValueError):
                continue
            if 0 <= value <= 1:
                scores.append(value)
        return ' '.join(words).strip(), self._valid_confidence(
            sum(scores) / len(scores) if scores else None,
        )

    def _run_tesseract_page(self, image: np.ndarray, page_number: int) -> List[_OCRLine]:
        import pytesseract
        from pytesseract import Output
        from pytesseract.pytesseract import TesseractNotFoundError

        height, width = image.shape[:2]
        try:
            with _TESSERACT_LOCK:
                previous_cmd = pytesseract.pytesseract.tesseract_cmd
                pytesseract.pytesseract.tesseract_cmd = self.config.local_tesseract_cmd
                try:
                    data = pytesseract.image_to_data(
                        image,
                        lang=self.config.local_tesseract_language,
                        config='--psm 6',
                        output_type=Output.DICT,
                        timeout=self.config.local_tesseract_timeout,
                    )
                finally:
                    pytesseract.pytesseract.tesseract_cmd = previous_cmd
        except TesseractNotFoundError:
            raise OCRConfigurationError(
                'The configured Tesseract executable is unavailable.',
                error_code='LOCAL_TESSERACT_NOT_FOUND',
            ) from None
        except RuntimeError as exc:
            if str(exc) == 'Tesseract process timeout':
                raise OCRTimeoutError(
                    'The local secondary OCR engine timed out.',
                    error_code='LOCAL_TESSERACT_TIMEOUT',
                ) from None
            raise OCRProcessingError(
                'The local secondary OCR engine could not process a page.',
                error_code='LOCAL_TESSERACT_FAILED',
            ) from None
        except Exception:
            raise OCRProcessingError(
                'The local secondary OCR engine could not process a page.',
                error_code='LOCAL_TESSERACT_FAILED',
            ) from None

        groups: Dict[Tuple[Any, ...], Dict[str, Any]] = {}
        for index, text in enumerate(data.get('text', [])):
            text = str(text).strip()
            if not text:
                continue
            key = tuple(
                data.get(name, [0] * len(data.get('text', [])))[index]
                for name in ('block_num', 'par_num', 'line_num')
            )
            group = groups.setdefault(key, {'words': [], 'scores': [], 'boxes': []})
            group['words'].append(text)
            try:
                score = float(data.get('conf', [])[index]) / 100
            except (TypeError, ValueError, IndexError):
                score = None
            valid_score = self._valid_confidence(score)
            if valid_score is not None:
                group['scores'].append(valid_score)
            try:
                left = int(data.get('left', [])[index])
                top = int(data.get('top', [])[index])
                word_width = int(data.get('width', [])[index])
                word_height = int(data.get('height', [])[index])
                group['boxes'].append(
                    (left, top, left + word_width, top + word_height),
                )
            except (TypeError, ValueError, IndexError):
                continue

        lines = []
        for group in groups.values():
            if not group['boxes']:
                continue
            boxes = group['boxes']
            box = (
                max(0, min(item[0] for item in boxes)),
                max(0, min(item[1] for item in boxes)),
                min(width, max(item[2] for item in boxes)),
                min(height, max(item[3] for item in boxes)),
            )
            confidence = (
                self._valid_confidence(sum(group['scores']) / len(group['scores']))
                if group['scores']
                else None
            )
            lines.append(_OCRLine(
                page_number,
                ' '.join(group['words']),
                confidence,
                box,
                width,
                height,
            ))
        return lines

    def _confidence_status(self, confidence: Optional[float]) -> str:
        if confidence is None:
            return 'confidence_unavailable'
        return 'extracted' if confidence >= self.config.confidence_threshold else 'low_confidence'

    @staticmethod
    def _valid_confidence(value: Any) -> Optional[float]:
        try:
            score = float(value)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(score) or score < 0 or score > 1:
            return None
        return round(score, 4)

    @staticmethod
    def _absolute_box(points: Any, width: int, height: int) -> Tuple[int, int, int, int]:
        import numpy as np

        try:
            coords = np.asarray(points, dtype=float).reshape(-1, 2)
            left = max(0, int(np.min(coords[:, 0])))
            top = max(0, int(np.min(coords[:, 1])))
            right = min(width, int(np.max(coords[:, 0])))
            bottom = min(height, int(np.max(coords[:, 1])))
            if right > left and bottom > top:
                return left, top, right, bottom
        except (TypeError, ValueError, IndexError):
            pass
        return 0, 0, width, height

    @staticmethod
    def _normalized_box(box: Tuple[int, int, int, int], line: _OCRLine) -> Dict[str, float]:
        left, top, right, bottom = box
        return {
            'x1': round(left / max(1, line.page_width), 5),
            'y1': round(top / max(1, line.page_height), 5),
            'x2': round(right / max(1, line.page_width), 5),
            'y2': round(bottom / max(1, line.page_height), 5),
        }

    @staticmethod
    def _normalize_label(value: str) -> str:
        return re.sub(r'[^a-z0-9]+', ' ', value.casefold()).strip()

    @staticmethod
    def _normalize(value: str) -> str:
        return re.sub(r'[^a-z0-9]+', '', value.casefold())
