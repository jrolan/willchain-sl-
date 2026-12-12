export const OCR_MAX_FILE_SIZE_BYTES: number;

export function getOCRFileValidationError(file: {
  name: string;
  size: number;
  type?: string;
} | null): string | null;

export function getOCRFieldDisplayState(field: {
  status?: string;
  value?: unknown;
  recognizedText?: string | null;
}): "needs_review" | "low_confidence" | "unavailable" | "normalized" | "extracted";

export function isOCRJobActive(status: string): boolean;

export function getDecisionEvidenceReadiness(
  evidence: Array<{
    evidence_type: string;
    review_status: "PENDING" | "ACCEPTED" | "REJECTED" | "ADDITIONAL_INFORMATION_REQUIRED";
  }> | null | undefined,
  submissionType: string,
): {
  canApprove: boolean;
  unresolvedCount: number;
  missingRequiredTypes: string[];
  rejectedCount: number;
};
