# WillChain SL Backend

This folder contains the Django REST Framework backend.

## Intended layout

- `config/` — Django project configuration and global settings.
- `apps/` — domain modules, each with isolated business responsibilities.
- `tests/` — cross-module integration and security tests.
- `requirements/` — dependency definitions for development and production.

## Planned domain modules

- `accounts` — identity, authentication, roles, account status, and baseline permissions.
- `wills` — will drafts, versions, finalisation, and lifecycle.
- `beneficiaries` — beneficiary relationships and identity-bound access to named will entries.
- `documents` — private document metadata and storage integration.
- `verification` — post-death verification workflow and human decisions.
- `integrity` — encrypted finalized snapshots, immutable commitments, and blockchain anchoring.
- `ai_services` — advisory death-certificate OCR integration; it never makes legal decisions.
- `notifications` — authorised messages and delivery status.
- `audit` — security and business-event audit records.

No private will content, credentials, API keys, or blockchain keys belong in this repository.

## Wallet recovery PostgreSQL integration tests

The regular Django test suite uses in-memory SQLite. The recovery concurrency and
wallet replacement integration tests are PostgreSQL-only and are skipped unless
the configured database is PostgreSQL. To opt in, set
`USE_POSTGRES_TEST_DATABASE=true` and run:

```powershell
$env:USE_POSTGRES_TEST_DATABASE = 'true'
python manage.py test apps.accounts.tests.PostgresWalletRecoveryIntegrationTests
```

This uses Django's PostgreSQL test database, runs migrations, and destroys the
test database when the test run finishes. Configure Django to use an isolated,
disposable PostgreSQL instance first; never point this at a production or shared
database. `USE_SQLITE=true` overrides the PostgreSQL test setting.

## Module 2: Will Management

The current will-management API is available under `/api/v1/wills/` and requires an active JWT-authenticated will owner:

- `GET /api/v1/wills/` — list the authenticated owner's wills.
- `POST /api/v1/wills/` — create a draft; ownership is assigned by the server.
- `GET /api/v1/wills/<id>/` — retrieve an owned will.
- `PATCH /api/v1/wills/<id>/` — update an eligible draft and increment its version.
- `DELETE /api/v1/wills/<id>/` — delete an eligible draft.
- `POST /api/v1/wills/<id>/finalize/` — finalize an owned draft once.

Finalized wills cannot be edited, deleted, or finalized again. Ownership is enforced at the API object-permission layer, and create, access, update, finalization, and denied-access events are recorded in the audit log without storing private will content.

Blockchain anchoring is implemented by Module 6 and is intentionally kept out of the will lifecycle's synchronous finalization path. See [`../blockchain/README.md`](../blockchain/README.md) for deployment, configuration, verification, and local integration instructions.

The separate Phase 8A.3 workflow registry requires an owner's EIP-712 wallet signature for finalized-will registration, a lawyer's typed case approval, each frozen witness's typed confirmation, and a beneficiary-scoped lawyer release. The workflow worker tracks pending and retryable transactions; database-only beneficiary releases are disabled. The backend checks the configured workflow chain and exact on-chain release scope before exposing private entries. Local Hardhat setup is documented in [`../blockchain/README.md`](../blockchain/README.md#local-eip-712-workflow-registry).

Docker Compose starts the workflow transaction worker automatically with the backend stack; use `docker compose up --build` rather than launching the worker in a separate terminal. For a backend run directly on the host, start `python manage.py process_workflow_transactions --loop` separately.

## Google sign-in and beneficiary releases

Create an OAuth 2.0 **Web application** client in Google Cloud Console. Add `http://localhost:3000` (and your deployed frontend origin) under **Authorized JavaScript origins**. This app posts Google Identity Services ID tokens to Django, so no redirect URI is required for this flow.

Use the same Google client ID in `GOOGLE_OAUTH2_CLIENT_ID` in `backend/.env` and `NEXT_PUBLIC_GOOGLE_OAUTH2_CLIENT_ID` in `frontend/.env.local`. The client ID is public; do not put a client secret in frontend code. For Docker Compose, set the public ID in the PowerShell environment before building: `$env:NEXT_PUBLIC_GOOGLE_OAUTH2_CLIENT_ID = '<your-client-id>'`, then run `docker compose up --build`. The frontend value is embedded at build time. The backend requires `google-auth` and rejects tokens it cannot verify. New Google-first accounts use the normal default OWNER role, remain pending email verification, and receive no application JWT until eligible. Existing account roles are preserved.

For live release email, set `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS` or `EMAIL_USE_SSL`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, and `DEFAULT_FROM_EMAIL` in `backend/.env`. Example Gmail SMTP uses `smtp.gmail.com`, port `587`, and TLS; use a Google App Password (with 2-Step Verification), not your normal account password. Other SMTP providers can use their host and credentials. Never commit `.env` or paste secrets into chat. The console backend is blocked for release notifications because it prints claim links.

Beneficiary relationship creation and editing do not send notifications. Owner-managed relationship records store each beneficiary's email and optional telephone separately from the will content; only the will owner can read these contact fields. The email address is used for verification-stage updates and explicitly authorized release notices. Telephone numbers are stored for contact planning; SMS delivery is not configured.

Verification status changes on finalized wills create one idempotent email outbox record per beneficiary and case status. These updates disclose no will contents or other beneficiaries and do not grant access. A separate will-entry release flow matches specific gifts in the will to a single active beneficiary relationship by normalized full name. Duplicate or unmatched names and unsegmented residual-estate text are not released. The assigned active lawyer reviews the matched entries during a post-death verification case and, after case approval and confirmation from every accepted witness, explicitly authorizes access. Each release has a hashed, expiring claim token and notification outbox; account email verification and beneficiary identity verification are required before access. Failed delivery remains visible and retryable; it does not revoke the release. Run `python manage.py send_beneficiary_notifications` on a scheduler to deliver pending verification and release notifications and retry due failures.

Separate allocation-record writes and lawyer allocation review/release endpoints are retired. Existing allocation data is retained; no allocation records are created or used for the new will-entry workflow. The Django console email backend is intentionally not accepted as successful beneficiary-release delivery because it prints the raw claim link. Configure a non-console provider backend before enabling release notifications in a deployed environment.

Only the assigned active lawyer may authorize selected will entries on the approved case. Do not treat verification approval alone as release authorization.

## Module 4: Private documents

The document API is mounted under `/api/v1/wills/<will_id>/documents/`. Only an active authenticated owner of that specific will can access document content. Administrators have a separate metadata-only endpoint at `/api/v1/admin/documents/metadata/`. Beneficiary, witness, lawyer/verifier, and global roles do not grant content access.

Uploads accept PDF, JPEG, and PNG only, with a 10,000,000-byte (10 MB decimal) maximum. Files are validated server-side, assigned random internal names, and stored under `PRIVATE_DOCUMENT_ROOT`, which defaults to `backend/private_documents` and is not served by Django's `/media/` route. Production deployments must set this to durable private storage with restrictive access. The Docker Compose development stack mounts the named `willchain_private_documents` volume at `/app/private_documents`; do not mount this directory as public/static content.

Database updates and required audit records share a transaction. New files are staged before metadata changes and removed on ordinary transaction/audit failures. Filesystem and database transactions cannot be made atomic together, so rare process termination or cleanup I/O failure can leave an unreferenced file. Inspect candidates with `python manage.py reconcile_private_documents`; removal requires the explicit `--apply` option and files must be at least 24 hours old. The command never removes files referenced by document-version records. Soft-deleted and replaced files remain retained for history.

Integrity checks store their outcomes separately from document metadata. A mismatch preserves the accepted SHA-256 checksum; it is not evidence of who changed a file or when.

## Module 6: Blockchain integrity

Finalizing a will creates an encrypted, immutable versioned snapshot and random-salted commitment in the integrity outbox. The worker anchors the commitment asynchronously, records transaction and confirmation evidence, and anchors active supporting documents only after their actual private-file bytes pass the existing SHA-256 integrity check. Blockchain unavailability does not roll back finalization.

Owners can view and verify their own finalized-will and document commitments. Lawyers can view and verify evidence only for cases authorized by the existing assigned-lawyer permission; lawyer responses do not disclose document metadata. Administrators can monitor/retry operations without access to will content. There is no public identity lookup endpoint. A blockchain match indicates that data agrees with an anchored commitment; it is not a legal-validity or authorship determination.

## Module 7: Death-certificate OCR foundation

Death-certificate evidence remains in the existing private document store. The OCR record references that evidence and its SHA-256 checksum, and records status, attempts, timestamps, extracted fields, confidence, and sanitized errors. The service sends only the selected death-certificate evidence to the configured provider; it does not read or submit will contents. OCR output is advisory and cannot approve evidence, change a verification decision, or authorize beneficiary release.

The official `azure-ai-documentintelligence` Python SDK is used with the GA `2024-11-30` API. `prebuilt-layout` is the default because its page, line, and table structure helps associate death-certificate labels with values; `prebuilt-read` can be selected for text-only OCR. Neither model understands Sierra Leone death certificate semantics by itself, so only values adjacent to recognized field labels are extracted. Each field result contains its value (or `null`), confidence when supplied by Azure, extraction status, and a bounded source snippet/page reference. No missing value is inferred.

OCR is disabled by default. Configure `AI_OCR_PROVIDER=azure` and the `AZURE_DOCUMENT_INTELLIGENCE_*` settings only in the backend environment; never put the API key in frontend configuration. Use `AI_OCR_PROVIDER=mock` only in isolated development/tests because the mock returns fabricated data. The example environment intentionally leaves OCR disabled. The SDK client rejects request/poll URLs outside the configured HTTPS origin, does not follow redirects, uses the configured timeout and retry count, and does not emit HTTP body logging.

Evidence uploads create a durable database job. Run `python manage.py process_death_certificate_ocr --loop` as a separate worker process to process pending jobs and due retries; no Celery/Redis broker is configured or required for this database-polling foundation. The worker claims records under a database transaction lock; overlapping workers skip records already marked `PROCESSING`, and stale claims are recovered. Without a running worker, jobs remain pending. `/api/v1/ai/health/` is administrator-only.

For live testing, create an Azure AI Document Intelligence resource, then set the backend-only values `AI_OCR_PROVIDER=azure`, `AZURE_DOCUMENT_INTELLIGENCE_ENDPOINT`, `AZURE_DOCUMENT_INTELLIGENCE_KEY`, `AZURE_DOCUMENT_INTELLIGENCE_MODEL_ID=prebuilt-layout`, `AZURE_DOCUMENT_INTELLIGENCE_API_VERSION=2024-11-30`, `AZURE_DOCUMENT_INTELLIGENCE_TIMEOUT`, `AZURE_DOCUMENT_INTELLIGENCE_MAX_RETRIES`, and `AZURE_DOCUMENT_INTELLIGENCE_CONFIDENCE_THRESHOLD`. Apply the pending migrations, start the worker, upload an authorized death certificate, and inspect its OCR record. The automated test suite mocks SDK clients/responses; it does not verify Azure credentials or live service behavior.

Official references: [Python SDK](https://learn.microsoft.com/en-us/python/api/overview/azure/ai-documentintelligence-readme?view=azure-python), [Read model](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/prebuilt/read?view=doc-intel-4.0.0), and [Layout model](https://learn.microsoft.com/en-us/azure/ai-services/document-intelligence/prebuilt/layout?view=doc-intel-4.0.0).

### Optional local CPU OCR

The local provider reuses the same private evidence reference, SHA-256 verification, database job, retry history, and polling worker. It is not enabled by default. From the backend directory, install the optional Python packages into the backend virtual environment with `pip install -r requirements/local_ocr.txt`. On Windows, install Tesseract 5 separately and ensure its English language data (`eng.traineddata`) is available. Model weights are not installed or downloaded automatically by the application; download the PaddleOCR PP-OCRv6 medium detection and recognition inference models from Paddle's official model distribution and unpack each into a private, read-only model directory outside the repository.

Set `AI_OCR_PROVIDER=local` and backend-only `LOCAL_OCR_DETECTION_MODEL_DIR`, `LOCAL_OCR_RECOGNITION_MODEL_DIR`, and `LOCAL_OCR_TESSERACT_CMD` to those local paths. Optional settings are `LOCAL_OCR_TESSERACT_LANGUAGE` (default `eng`), `LOCAL_OCR_TESSERACT_TIMEOUT` (20 seconds), `LOCAL_OCR_CPU_THREADS` (2), `LOCAL_OCR_PDF_MAX_PAGES` (10), and `LOCAL_OCR_MAX_PIXELS` (40,000,000). `LOCAL_OCR_FIELD_LABEL_SYNONYMS` accepts a JSON object mapping existing output field names to additional label phrases. The local provider uses OpenCV for contrast enhancement and bounded deskewing, PaddleOCR on CPU for primary text/boxes/confidence, and a separate full-page Tesseract pass for independent checks of configured critical fields. Field association uses recognized labels, relative geometry, reading order, and field-specific validation rather than fixed certificate coordinates. Field results retain only the selected recognized snippet and normalized value/label box provenance, not the complete OCR text, portrait, or cause-of-death information. Ambiguous associations and engine conflicts are marked `needs_review`; agreement does not prove a correct association. OCR remains advisory and cannot affect legal decisions or release.

The configured models are initialized lazily once per worker process; start the existing worker with `python manage.py process_death_certificate_ocr --loop`. For local OCR, the worker sets PaddleX's `PADDLE_PDX_ENABLE_MKLDNN_BYDEFAULT=0` before importing PaddleOCR, avoiding the unsupported oneDNN CPU runtime while keeping `device='cpu'`. Stage timings are recorded in non-sensitive OCR metadata. The OCR HTTP request path does not run either engine. Local-provider unit tests mock engine results; the opt-in `LocalOCRWorkerIntegrationTests` uses an isolated Django test database and private temporary storage when explicitly enabled with two synthetic PDF paths. A synthetic pass is not evidence of general certificate compatibility or production readiness.

For layout debugging, `manage.py capture_local_ocr_layout <synthetic-pdf> --page <number> --output <path.json>` captures Paddle text and boxes from one page of the two named OCR verification specimens only. The command removes cause-related text before writing. Checked-in fixtures under `apps/ai_services/tests/fixtures/local_ocr/` are replayed through the matcher by `LocalOCRProviderTests.test_replay_saved_paddle_layout_fixture`; the replay does not initialize Paddle or Tesseract.
