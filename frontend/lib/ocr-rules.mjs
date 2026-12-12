export const OCR_MAX_FILE_SIZE_BYTES = 10_000_000;

const ALLOWED_FILE_TYPES = {
  ".pdf": "application/pdf",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".png": "image/png",
};

export function getOCRFileValidationError(file) {
  if (!file || typeof file.name !== "string" || typeof file.size !== "number") {
    return "Choose a certificate file to upload.";
  }
  if (file.size <= 0) return "Empty files cannot be uploaded.";
  if (file.size > OCR_MAX_FILE_SIZE_BYTES) {
    return "The file must not exceed 10 MB.";
  }

  const extension = file.name.slice(file.name.lastIndexOf(".")).toLowerCase();
  const expectedType = ALLOWED_FILE_TYPES[extension];
  if (!expectedType) return "Choose a PDF, JPG, JPEG, or PNG file.";
  if (file.type && file.type !== "application/octet-stream" && file.type !== expectedType) {
    return "The file type does not match its filename.";
  }
  return null;
}

export function getOCRFieldDisplayState({ status, value, recognizedText }) {
  if (status === "needs_review") return "needs_review";
  if (status === "low_confidence") return "low_confidence";
  if (status === "unavailable" || value == null) return "unavailable";
  if (
    typeof value === "string"
    && typeof recognizedText === "string"
    && recognizedText.trim() !== value.trim()
  ) {
    return "normalized";
  }
  return "extracted";
}

export function isOCRJobActive(status) {
  return status === "PENDING" || status === "PROCESSING";
}

export function getDecisionEvidenceReadiness(evidence, submissionType) {
  const items = Array.isArray(evidence) ? evidence : [];
  const unresolved = items.filter((item) =>
    item?.review_status === "PENDING"
    || item?.review_status === "ADDITIONAL_INFORMATION_REQUIRED",
  );
  if (items.length === 0) {
    return {
      canApprove: false,
      unresolvedCount: 0,
      missingRequiredTypes: getRequiredEvidenceTypes(submissionType),
      rejectedCount: 0,
    };
  }

  const requiredTypes = getRequiredEvidenceTypes(submissionType);
  const acceptedTypes = new Set(
    items
      .filter((item) => item?.review_status === "ACCEPTED")
      .map((item) => item?.evidence_type),
  );
  const missingRequiredTypes = requiredTypes.filter((type) => !acceptedTypes.has(type));
  const rejectedCount = items.filter((item) => item?.review_status === "REJECTED").length;
  return {
    canApprove: unresolved.length === 0 && missingRequiredTypes.length === 0,
    unresolvedCount: unresolved.length,
    missingRequiredTypes,
    rejectedCount,
  };
}

function getRequiredEvidenceTypes(submissionType) {
  if (submissionType === "BENEFICIARY_CLAIM") {
    return ["DEATH_CERTIFICATE", "IDENTITY_DOCUMENT"];
  }
  if (submissionType === "CLAIMED_EXECUTOR") {
    return ["IDENTITY_DOCUMENT", "PROBATE_DOCUMENT"];
  }
  if (submissionType === "LEGAL_VERIFIER_INITIATED") {
    return ["DEATH_CERTIFICATE"];
  }
  return [];
}
