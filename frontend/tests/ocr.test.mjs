import test from "node:test";
import assert from "node:assert/strict";

import {
  OCR_MAX_FILE_SIZE_BYTES,
  getOCRFieldDisplayState,
  getOCRFileValidationError,
  getDecisionEvidenceReadiness,
  isOCRJobActive,
} from "../lib/ocr-rules.mjs";

test("OCR upload validation matches supported formats and backend size limit", () => {
  assert.equal(OCR_MAX_FILE_SIZE_BYTES, 10_000_000);
  assert.equal(getOCRFileValidationError({ name: "certificate.pdf", size: 100, type: "application/pdf" }), null);
  assert.equal(getOCRFileValidationError({ name: "certificate.jpeg", size: 100, type: "image/jpeg" }), null);
  assert.match(
    getOCRFileValidationError({ name: "certificate.exe", size: 100, type: "application/octet-stream" }) ?? "",
    /PDF, JPG, JPEG, or PNG/,
  );
  assert.match(
    getOCRFileValidationError({ name: "certificate.png", size: 10_000_001, type: "image/png" }) ?? "",
    /10 MB/,
  );
  assert.match(
    getOCRFileValidationError({ name: "certificate.jpg", size: 100, type: "application/pdf" }) ?? "",
    /does not match/,
  );
});

test("OCR fields distinguish extracted, normalized, withheld, and unavailable values", () => {
  assert.equal(getOCRFieldDisplayState({ status: "extracted", value: "FEMALE" }), "extracted");
  assert.equal(
    getOCRFieldDisplayState({
      status: "extracted",
      value: "07 November 2026",
      recognizedText: "7 November, 2026",
    }),
    "normalized",
  );
  assert.equal(getOCRFieldDisplayState({ status: "needs_review", value: null }), "needs_review");
  assert.equal(getOCRFieldDisplayState({ status: "unavailable", value: null }), "unavailable");
});

test("only pending and processing OCR jobs are treated as active", () => {
  assert.equal(isOCRJobActive("PENDING"), true);
  assert.equal(isOCRJobActive("PROCESSING"), true);
  assert.equal(isOCRJobActive("COMPLETED"), false);
  assert.equal(isOCRJobActive("FAILED"), false);
});

test("approval readiness follows required evidence review gates", () => {
  const pending = getDecisionEvidenceReadiness([
    { evidence_type: "DEATH_CERTIFICATE", review_status: "PENDING" },
  ], "LEGAL_VERIFIER_INITIATED");
  assert.equal(pending.canApprove, false);
  assert.equal(pending.unresolvedCount, 1);

  const accepted = getDecisionEvidenceReadiness([
    { evidence_type: "DEATH_CERTIFICATE", review_status: "ACCEPTED" },
  ], "LEGAL_VERIFIER_INITIATED");
  assert.equal(accepted.canApprove, true);

  const missingBeneficiaryType = getDecisionEvidenceReadiness([
    { evidence_type: "DEATH_CERTIFICATE", review_status: "ACCEPTED" },
  ], "BENEFICIARY_CLAIM");
  assert.equal(missingBeneficiaryType.canApprove, false);
  assert.deepEqual(missingBeneficiaryType.missingRequiredTypes, ["IDENTITY_DOCUMENT"]);
});
