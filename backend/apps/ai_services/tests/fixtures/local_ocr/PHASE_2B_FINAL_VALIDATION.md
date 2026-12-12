# Phase 2B OCR Accuracy and Final Validation

Report updated: **2026-11-22T02:43:54Z**

## Outcome

**Overall: PARTIAL PASS.** The targeted Layout C boundary correction, regressions, and
four-layout live run passed; Layout C's issuing authority now matches exactly. A genuine
provider-process crash and Django-worker persistence/retry after a real timeout remain
unverified. The synthetic layouts do not establish broad Sierra Leone certificate
compatibility, legal authenticity, or legal validity. OCR remains advisory; no Phase 2C
work was started.

## 1. Inspection and root cause

The local parser extracts recognized labels and extends long-text fields across nearby OCR
lines. Extension stops at a line recognized by `_find_label_matches`. `Issued at:` was not
in the field-label or non-extractable-label vocabulary, so the authority extension treated
that line as continuation text and appended `Issued at: Kenema`.

The existing Layout B serial/reference correction is present: the `SERIAL` prefix is
removed from the extracted identifier, leaving `771903`. The prior authoritative run
(723.518 seconds) had 28 exact matches, 1 normalized match, 1 incorrect value, 11 omitted
values, and 3 ambiguous values across 44 field classifications.

## 2. Boundary correction

`Issued at` is now recognized as a boundary-only label; it terminates adjacent long-text
extraction without being misinterpreted as a date or other supported field. `Date issued`
is now an `issue_date` synonym and can be extracted normally. Existing labels such as
`Issued on`, `Issue date`, place-of-death labels, and reference labels continue to act as
boundaries.

## 3. Regression coverage

Two synthetic parser tests cover:

- Authority followed by `Issued at`, `Issued on`, `Issue date`, `Date issued`, `Place of
  death`, and `Reference number`.
- Wrapped authority text, an issue date preceding the authority, and an `Issued at` line
  after the authority. The authority result and recognized source text exclude the adjacent
  label/value.

Focused command:

```powershell
.\.venv\Scripts\python.exe manage.py test apps.ai_services.tests.LocalOCRProviderTests.test_issuing_authority_stops_at_adjacent_field_labels apps.ai_services.tests.LocalOCRProviderTests.test_multiline_authority_stops_at_boundary_with_reordered_fields --verbosity 2
```

Result: **2 tests passed**, 0 failures.

## 4–6. Normalization, review and decision support

No broader normalization or decision-summary rewrite was justified. Existing behavior:

- Supported dates are parsed to canonical day-month-year values; source OCR text remains in
  `recognized_text`.
- Gender values are validated conservatively. `F` remains the extracted value; the ground
  truth comparator treats it as equivalent to `FEMALE`.
- Ages must be numeric and within the existing range. Approximate ages are withheld and
  marked for review rather than converted to confident values.
- Recognized serial/reference prefixes are stripped, while entry identifiers are validated.
- Candidates with invalid formatting, competing values, or cross-engine conflicts are
  withheld or marked `needs_review`. Missing fields remain `unavailable`; they are not made
  mandatory.
- `field_results`, confidence/status data, provenance, secondary-engine candidates, and the
  serializer's advisory notice provide field-level decision support. OCR confidence is an
  engine score, not a probability of authenticity or legal validity.

In the latest run, Layout B's approximate age and Layout D's approximate age and unclear
gender were withheld for review. Layout D's ambiguous issuing-authority ground truth had no
extracted candidate and remained `unavailable`; it was not included in the provider's
`needs_review` map. This remains a limitation when ambiguous evidence does not produce a
candidate.

## 7. Legal, security and workflow boundary

No verification, beneficiary, release, evidence-storage, permission, or audit code was
changed. Code and regression tests confirm:

- OCR processing does not mutate verification case status or evidence sufficiency.
- Final approval/rejection is recorded by the assigned lawyer with supporting notes and
  required evidence review.
- Beneficiary release requires an active assigned lawyer, an approved post-death case,
  linked will, and the existing witness confirmations.
- Evidence is checksum-verified before OCR; access remains permission-controlled, and the
  OCR API serializer does not expose storage keys.

OCR cannot approve or reject a case, release a will, or grant beneficiary access. The lawyer
retains legal review and final decision authority.

## 8. Test and validation evidence

Commands were run from `backend`:

```powershell
.\.venv\Scripts\python.exe manage.py test apps.ai_services.tests apps.verification.tests apps.beneficiaries.tests --verbosity 1
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
$env:RUN_LOCAL_OCR_EXTENDED_LAYOUT_INTEGRATION = '1'
.\.venv\Scripts\python.exe manage.py test apps.ai_services.tests.LocalOCRExtendedLayoutIntegrationTests --verbosity 1
```

Results:

- Combined AI-services, verification and beneficiary suite: **216 tests in 626.909 seconds;
  OK (2 skipped), 0 failures**. This updated run includes the two new boundary tests and
  supersedes the earlier 214-test result.
- Django check: **no issues**.
- Migration consistency: **no changes detected**.
- Live integration: **1 test in 575.769 seconds; OK, 0 skipped, 0 failures**. Real local
  PaddleOCR and Tesseract processed six pages across the four fixtures.
- `git diff --check`: exit code 0. No trailing whitespace was found in the edited OCR files.
  Git printed line-ending conversion warnings for existing dirty files.

The live command completed at **2026-11-21T16:33:48.9166510Z**. Its exact invocation start
was not captured because native output redirection replaced the prewritten start marker; no
start time is inferred. The source and fixture hashes and raw terminal logs are in the
session evidence directory `phase2b_final_evidence_20261121`, including
`post-boundary-run-manifest.txt`, `post-boundary-live-ocr.log`, and
`post-boundary-regression.log`.

## 9. Live OCR results and accuracy

Classification is against the 11 critical fields per layout and each fixture's ground truth.
`Exact` means identical value; `Normalized` means equivalent only under the existing
normalizer. “Eligible” below means expected present and not marked ambiguous by ground truth.

| Layout | Pages | Exact fields | Normalized | Incorrect | Intentionally omitted | Ambiguous / review |
|---|---:|---|---|---|---|---|
| A | 2 | All 11: name, DOB, death date, gender, age, entry number/date, place, issue date, authority, reference | — | — | — | None |
| B | 1 | Name, DOB, death date, gender, place, reference `771903` | — | — | Entry number/date, issue date, authority | Age (`approximately 51`) withheld |
| C | 2 | Name, DOB, death date, age, reference, issue date, authority, place | Gender `F` vs expected `FEMALE` | — | Entry number/date | None flagged by provider |
| D | 1 | Name, death date, place, reference | — | — | DOB, gender, entry number/date, issue date | Age (`approximately 35`) and authority ambiguous; gender text withheld for review |

Across all 44 classifications: **29 exact, 1 normalized, 0 incorrect, 11 intentionally
omitted, 3 ambiguous**. Among 30 eligible fields (expected present and unambiguous),
29 were exact and 1 was normalized; there were no incorrect eligible-field outputs.
This sample metric is limited to these synthetic fixtures and is not a general accuracy
claim.

Compared with the prior authoritative run, Layout C authority changed from the incorrect
`Office of Vital Records - Kenema Civil Registry Issued at: Kenema` to the exact
`Office of Vital Records - Kenema Civil Registry`. All other field classifications were
unchanged. Layout B's `771903` serial correction remains exact.

## 10. Runtime, memory and recovery limitations

| Layout | Total processing seconds | Paddle inference seconds/page | Tesseract seconds/page |
|---|---:|---|---|
| A | 192.3227 | 96.5129, 82.6407 | 1.1689, 0.7020 |
| B | 98.5770 | 97.5691 | 0.8165 |
| C | 188.2372 | 87.0544, 99.2915 | 0.8102, 0.7666 |
| D | 91.6388 | 90.6403 | 0.8030 |

Paddle model initialization took **10.2176 seconds** and the model was reused for B–D.
Peak memory was not measured.

Previously captured isolated worker interruption evidence demonstrated PID 22244 entering
persisted `PROCESSING` with attempt 1, actual OS termination, stale-worker recovery with
`WORKER_INTERRUPTED`, explicit retry, and successful completion on attempt 2. Final audit
counts were queued 1, started 2, failed 1, retry requested 1, completed 1. The original and
final evidence SHA-256 matched:
`86a90fbb5c7ced3b4de0c5f5f5f9bf42712b8feb16d085591febebeaa43cb253`.
The worker was terminated while Paddle model initialization was underway; inference itself
was not shown to have started before termination.

A real Tesseract subprocess timeout was previously observed at the provider-call level:
`OCRTimeoutError` / `LOCAL_TESSERACT_TIMEOUT`, elapsed 6.821 seconds with an experimental
one-second limit. **Worker-level persistence/retry after a real Tesseract timeout remains
NOT VERIFIED.** A genuine Paddle/Tesseract provider-process crash remains **NOT VERIFIED**;
the controlled helper-process exit test is not a real OCR-engine crash.

## 11. Scope and remaining limitations

No portrait extraction, face recognition, identity matching, biometric verification, legal
AI decision, beneficiary-release change, or unrelated UI/module change was made. Existing
uncommitted work was preserved; no commit was created.

The remaining risks are real-provider crash behavior, Django-worker timeout persistence and
retry, unmeasured memory, Layout D authority ambiguity not surfaced in `needs_review`, and
synthetic-only layout coverage. Do not infer broad certificate compatibility or legal
authenticity from these results.

## 12. Final live-test opt-in gate investigation

The class is decorated with:

```python
@unittest.skipUnless(
    os.environ.get('RUN_LOCAL_OCR_EXTENDED_LAYOUT_INTEGRATION') == '1',
    ...
)
```

The condition is evaluated as Django imports/discovers the test module. The exact variable
is `RUN_LOCAL_OCR_EXTENDED_LAYOUT_INTEGRATION`; no alternate variable or fixture-path
setting controls this four-layout class. The test is discovered under
`apps.ai_services.tests.LocalOCRExtendedLayoutIntegrationTests`.

No gate code change was necessary. The two instant skips are consistent with the variable
being absent or not exactly `1` in the Python process at discovery time. The exact commands
used in those earlier attempts were not available, so the specific shell/command-line
mistake cannot be identified. Inspection confirmed that the extended inventory and all
four PDFs exist. With opt-in enabled, a missing PDF fails its explicit `assertTrue`; a
missing inventory raises a visible file-read error, and provider/dependency failures do
not trigger a skip.

Normal opt-out was retested after clearing the variable:

```powershell
.\.venv\Scripts\python.exe manage.py test apps.ai_services.tests.LocalOCRExtendedLayoutIntegrationTests --verbosity 2
```

Output: `Ran 1 test in 0.000s`, `OK (skipped=1)`. This is the intended safe default.

Correct **Command Prompt** command; set the variable and launch Django in the same `cmd`
process:

```cmd
cd /d "C:\Users\Roland 116\Desktop\🏛️ WILLCHAIN SL\backend" && set "RUN_LOCAL_OCR_EXTENDED_LAYOUT_INTEGRATION=1" && .\.venv\Scripts\python.exe manage.py test apps.ai_services.tests.LocalOCRExtendedLayoutIntegrationTests --verbosity 1
```

Correct **PowerShell** form:

```powershell
Set-Location "C:\Users\Roland 116\Desktop\🏛️ WILLCHAIN SL\backend"
$env:RUN_LOCAL_OCR_EXTENDED_LAYOUT_INTEGRATION = '1'
.\.venv\Scripts\python.exe manage.py test apps.ai_services.tests.LocalOCRExtendedLayoutIntegrationTests --verbosity 1
```

The PowerShell live run started at **2026-11-22T02:02:21.0681157Z** and finished at
**2026-11-22T02:11:49.9871890Z** (wall time **568.919 seconds**). Test-runner output:
`Ran 1 test in 555.139s`, `OK`, exit code 0. Its JSON summary identifies each layout,
fixture filename, page count, provider timings, ground-truth values, observed values and
field classification. It ran with the real local OCR provider; nonzero Paddle inference
and Tesseract timings are recorded per page. All records completed, one attempt each, and
evidence checksums matched.

Latest rerun classifications:

| Layout | Result |
|---|---|
| A (`extended_layout_A.pdf`, 2 pages) | 11 exact |
| B (`extended_layout_B.pdf`, 1 page) | 6 exact; age ambiguous/withheld; 4 intentionally omitted; reference `771903` exact |
| C (`extended_layout_C.pdf`, 2 pages) | 8 exact; gender normalized (`F` vs `FEMALE`); 2 intentionally omitted; authority exact |
| D (`extended_layout_D.pdf`, 1 page) | 4 exact; age and authority ambiguous; 5 intentionally omitted; unclear gender withheld for review |

Across 44 classifications: **29 exact, 1 normalized, 0 incorrect, 11 omitted, 3 ambiguous**.
Layout C's authority is
`Office of Vital Records - Kenema Civil Registry`; Layout B's reference remains `771903`.
No incorrect field classification appeared. The integration test computes and prints these
ground-truth classifications but does not assert an aggregate accuracy threshold; its
assertions cover successful processing, attempt counts, and evidence integrity. Accuracy
claims here are therefore based on inspection of the captured JSON output, not a threshold
assertion in the test.

Evidence files are preserved alongside the earlier records in the session evidence
directory: `skip-investigation-live-ocr.log`, `skip-investigation-optout.log`, and
`skip-investigation-manifest.txt`. No code changes were made for the skip investigation.

## 13. Closure note: later user-reported live run

The Phase 2B closure request reports a later live run with **508.432 seconds**, 1 test
passed/0 skipped, 29 exact, 1 normalized, 0 incorrect, 11 omitted, and 3 ambiguous, with
Layout C authority and Layout B reference `771903` correct. This is later than the locally
captured 555.139-second run above and is recorded here as **user-reported**.

No raw terminal output, timestamp, manifest, or per-layout field breakdown for the
508.432-second run was present in the inspected repository or saved Phase 2B evidence
directory. Therefore the exact runtime and aggregate results for that run could not be
independently reconciled here. Do not combine its runtime with the per-layout breakdown or
timings from the locally captured 555.139-second run. The latter remains the latest
live-run record in the available execution logs; the 508.432-second result is the latest
run claimed by the closure request.
