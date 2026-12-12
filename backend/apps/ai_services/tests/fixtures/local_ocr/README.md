# Local OCR test fixtures

The JSON files in this directory contain captured PaddleOCR text and bounding boxes from two approved synthetic death-certificate specimens:

- `Death Certificate OCR Verification Specimen.pdf`
- `Death Certificate OCR Verification Specimen (1).pdf`

Both PDFs are watermarked `SPECIMEN FOR OCR VERIFICATION ONLY`. The source PDFs remain outside the repository; the JSON captures support fast deterministic matcher tests and are not a replacement for live OCR validation.

To run the opt-in worker integration test, set `RUN_LOCAL_OCR_WORKER_INTEGRATION=1` and set `LOCAL_OCR_SYNTHETIC_SPECIMEN_PATHS` to the semicolon-separated absolute paths of those two PDFs on Windows. The Django test runner uses an isolated test database and temporary private-document storage. Do not point this test setting at production or confidential documents. OCR results are advisory test output only and must not be used to make legal, beneficiary-release, or identity decisions.

## Phase 2B hardening coverage

The automated suite covers injected provider failures at the worker boundary separately from naturally occurring engine failures. An injected failure is expected to persist a failed attempt, schedule a retry, preserve the evidence hash, and permit a later successful attempt without duplicate audit or attempt records. Stale-processing recovery and concurrent-worker claiming are also tested with isolated database records.

The geographic hierarchy emitted for place of death is descriptive OCR output, not an authoritative administrative classification. `place_of_death_components` preserves the backward-compatible string in `place_of_death`; component values and OCR provenance remain distinguishable. Component values must not be presented as government-verified geography without authoritative supporting evidence.

The currently approved live specimens share one visual certificate design. They validate one synthetic layout only and must not be used to claim support for every Sierra Leone death-certificate layout. Broader confidence requires additional independently designed synthetic layouts, including:

- a certificate with the place-of-death hierarchy arranged in separate rows or columns;
- a layout that uses a distinct issuing-authority label and page placement;
- alternate certificate-reference and serial-number presentations;
- a layout with a separate issue-date line and clearly different caption text;
- missing and ambiguous fields;
- malformed custom/MRZ-like verification data;
- a cross-engine disagreement unrelated to the entry-number field.

## Phase 2B extended synthetic layouts

`generate_extended_layouts.py` creates four independently designed PDFs:

- Layout A: relocated fields and a two-column/two-page reading sequence.
- Layout B: alternate labels and compact single-column naming conventions.
- Layout C: split geographic hierarchy and authority placement across pages.
- Layout D: missing fields, ambiguous values, and alternate reference formatting.

Every page contains `SYNTHETIC TEST DOCUMENT - NOT OFFICIAL` and uses invented names only.
Each JSON ground-truth file records the page count, expected values, intentionally omitted fields,
and ambiguous fields. These files are test fixtures and must never be uploaded as production evidence.
Parser unit tests also cover issuing-authority boundaries before adjacent date, location, and
reference labels, including wrapped authority text and reordered fields.

Regenerate fixtures from the backend directory with:

```powershell
.\.venv\Scripts\python.exe apps\ai_services\tests\fixtures\local_ocr\generate_extended_layouts.py
```

Run the opt-in live OCR worker validation with:

```powershell
$env:RUN_LOCAL_OCR_EXTENDED_LAYOUT_INTEGRATION = '1'
.\.venv\Scripts\python.exe manage.py test apps.ai_services.tests.LocalOCRExtendedLayoutIntegrationTests --verbosity 1
```

The separate `isolated_worker_harness.py` supports OS-process interruption experiments only when
given an explicit SQLite database path and private-storage root under a disposable test directory.
Never point it at the project database or production storage. The harness uses the configured local
PaddleOCR/Tesseract engines and creates only synthetic verification records.
