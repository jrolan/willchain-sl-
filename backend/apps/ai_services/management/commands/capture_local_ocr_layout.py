import json
import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.ai_services.config import get_ocr_config
from apps.ai_services.exceptions import (
    OCRConfigurationError,
    OCRProcessingError,
    UnsupportedDocumentTypeError,
)
from apps.ai_services.providers.local import (
    LocalDocumentIntelligenceProvider,
    _OCRLine,
)


_SYNTHETIC_SPECIMENS = {
    'Death Certificate OCR Verification Specimen.pdf',
    'Death Certificate OCR Verification Specimen (1).pdf',
}


def _sanitize_line(provider, line):
    match = re.search(r'\bcauses?\b', line.text, re.IGNORECASE)
    if match is None:
        return line

    text = line.text[:match.start()].strip()
    if not text or not any(
        field_name is not None
        for field_name, _, _, _ in provider._find_label_matches(text)
    ):
        return None
    return _OCRLine(
        line.page_number,
        text,
        line.confidence,
        line.box,
        line.page_width,
        line.page_height,
    )


class Command(BaseCommand):
    help = 'Capture sanitized PaddleOCR layout diagnostics for a synthetic specimen page.'

    def add_arguments(self, parser):
        parser.add_argument('specimen', help='Path to an approved synthetic OCR specimen PDF.')
        parser.add_argument('--page', type=int, default=1, help='One-based page number to capture.')
        parser.add_argument('--output', required=True, help='Path for the diagnostic JSON file.')

    def handle(self, *args, **options):
        specimen_path = Path(options['specimen']).expanduser()
        if specimen_path.name not in _SYNTHETIC_SPECIMENS:
            raise CommandError('Only the named synthetic OCR specimens are allowed.')
        if not specimen_path.is_file():
            raise CommandError('The selected synthetic specimen file does not exist.')
        output_path = Path(options['output']).expanduser()
        if output_path.resolve() == specimen_path.resolve():
            raise CommandError('The diagnostic output must not overwrite the source specimen.')
        if output_path.suffix.lower() != '.json':
            raise CommandError('The diagnostic output path must use the .json extension.')

        config = get_ocr_config()
        if not config.is_local:
            raise CommandError('Set AI_OCR_PROVIDER=local before running this diagnostic.')

        provider = LocalDocumentIntelligenceProvider(config)
        if not provider.is_configured():
            raise CommandError('Local OCR dependencies, models, or Tesseract are not configured.')

        try:
            with specimen_path.open('rb') as specimen:
                content = provider._read_document(specimen, 'application/pdf')
            pages = provider._load_pages(content, 'application/pdf')
            if not pages:
                raise CommandError('The synthetic specimen has no readable pages.')
            page_number = options['page']
            if page_number < 1 or page_number > len(pages):
                raise CommandError('The selected page number is outside the specimen.')

            image = provider._preprocess_image(pages[page_number - 1])
            captured = provider._run_paddle(image, page_number=page_number)
            lines = []
            for line in captured:
                safe_line = _sanitize_line(provider, line)
                if safe_line is not None:
                    lines.append(safe_line)

            output = {
                'synthetic_specimen': specimen_path.name,
                'page_number': page_number,
                'page_width': int(image.shape[1]),
                'page_height': int(image.shape[0]),
                'lines': [
                    {
                        'text': line.text,
                        'box': list(line.box),
                        'confidence': line.confidence,
                    }
                    for line in lines
                ],
            }
            serialized = json.dumps(output, ensure_ascii=False, indent=2, sort_keys=True)
            if 'cause' in serialized.casefold():
                raise CommandError(
                    'Diagnostic output was blocked because cause-related text was detected.'
                )

            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(serialized + '\n', encoding='utf-8')
        except (
            OSError,
            OCRConfigurationError,
            OCRProcessingError,
            UnsupportedDocumentTypeError,
        ) as exc:
            raise CommandError(str(exc)) from None

        self.stdout.write(self.style.SUCCESS(
            f'Wrote sanitized page-{page_number} OCR diagnostics to {output_path}'
        ))
