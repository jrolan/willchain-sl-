import { apiRequest } from "@/services/auth-service";
import type { DeathCertificateOCRRecord } from "@/types/ocr";

const BASE = "/ai";

export const getCaseOCRRecords = (caseId: number) =>
  apiRequest<DeathCertificateOCRRecord[]>(`${BASE}/cases/${caseId}/ocr/`);

export const queueEvidenceOCR = (caseId: number, evidenceId: number) =>
  apiRequest<DeathCertificateOCRRecord>(
    `${BASE}/cases/${caseId}/evidence/${evidenceId}/ocr/process/`,
    { method: "POST" },
  );

export const retryEvidenceOCR = (caseId: number, evidenceId: number) =>
  apiRequest<DeathCertificateOCRRecord>(
    `${BASE}/cases/${caseId}/evidence/${evidenceId}/ocr/retry/`,
    { method: "POST" },
  );
