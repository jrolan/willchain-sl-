import { apiDownload, apiRequest } from '@/services/auth-service';
import type {
  CaseEvidence,
  CaseBeneficiaryWillEntry,
  CaseWitnessConfirmation,
  CreateCasePayload,
  Module8VerificationStatus,
  MyWitnessConfirmation,
  VerificationCase,
} from '@/types/verification';
import type { LawyerWillContent } from '@/types/wills';

const BASE = '/verification';

export const getCases = () =>
  apiRequest<{ data: VerificationCase[] }>(`${BASE}/cases/`);

export const getCase = (id: number) =>
  apiRequest<{ data: VerificationCase }>(`${BASE}/cases/${id}/`);

export const assignInvitedLawyer = (caseId: number, invitationId: number) =>
  apiRequest<{ data: VerificationCase; message: string }>(
    `${BASE}/cases/${caseId}/assign-invited-lawyer/`,
    { method: "POST", body: JSON.stringify({ invitation_id: invitationId }) },
  );

export const getLawyerWill = (willId: number) =>
  apiRequest<{ data: LawyerWillContent }>(`/wills/${willId}/lawyer-view/`);

export const getAssignedReviewWills = () =>
  apiRequest<{ data: LawyerWillContent[] }>('/wills/assigned-reviews/');

export const getCaseWitnessConfirmations = (caseId: number) =>
  apiRequest<{ data: CaseWitnessConfirmation[] }>(`${BASE}/cases/${caseId}/witness-confirmations/`);

export const getMyWitnessConfirmations = () =>
  apiRequest<{ data: MyWitnessConfirmation[] }>(`${BASE}/witness-confirmations/`);

export const respondToWitnessConfirmation = (
  confirmationId: number,
  decision: 'CONFIRMED' | 'DISPUTED',
  statement: string,
  approval?: { signature: string; nonce: number; deadline: number },
) =>
  apiRequest<{
    data: MyWitnessConfirmation;
    message: string;
    workflow?: {
      status: "PENDING" | "CONFIRMED" | "FAILED";
      transaction_hash: string | null;
      confirmations: number;
    };
  }>(
    `${BASE}/witness-confirmations/${confirmationId}/`,
    { method: 'POST', body: JSON.stringify({ decision, statement, ...approval }) },
  );

export const getCaseBeneficiaryWillEntries = (caseId: number) =>
  apiRequest<{ data: CaseBeneficiaryWillEntry[] }>(`${BASE}/cases/${caseId}/beneficiaries/`);

export const reviewCaseBeneficiaryWillEntry = (caseId: number, beneficiaryId: number, reviewStatus: "VERIFIED" | "WITHHELD") =>
  apiRequest<{ data: { beneficiary_id: number; review_status: string; reviewed_at: string } }>(
    `${BASE}/cases/${caseId}/beneficiaries/${beneficiaryId}/review/`,
    { method: "POST", body: JSON.stringify({ review_status: reviewStatus }) },
  );

export const authorizeCaseBeneficiaryWillContentReleases = (caseId: number, beneficiaryIds: number[]) =>
  apiRequest<{ data: { releases: Array<{ release_id: number; beneficiary_id: number; status: string }> }; message: string }>(
    `${BASE}/cases/${caseId}/authorize-will-content-release/`,
    { method: "POST", body: JSON.stringify({ beneficiary_ids: beneficiaryIds }) },
  );

export const createCase = (payload: CreateCasePayload) =>
  apiRequest<{ data: VerificationCase; message: string }>(`${BASE}/cases/`, {
    method: 'POST',
    body: JSON.stringify(payload),
  });

export const submitCase = (id: number) =>
  apiRequest<{ data: VerificationCase; message: string }>(`${BASE}/cases/${id}/submit/`, {
    method: 'POST',
  });

export const uploadEvidence = (
  caseId: number,
  file: File,
  evidenceType: string,
  description: string,
) => {
  const form = new FormData();
  form.append('file', file);
  form.append('evidence_type', evidenceType);
  if (description) {
    form.append('description', description);
  }
  return apiRequest<{ data: CaseEvidence; message: string }>(
    `${BASE}/cases/${caseId}/evidence/`,
    {
      method: 'POST',
      body: form,
    },
  );
};

export const downloadEvidence = (caseId: number, evidenceId: number): Promise<Blob> =>
  apiDownload(`${BASE}/cases/${caseId}/evidence/${evidenceId}/download/`);

export const setEvidenceSufficiency = (caseId: number, evidenceId: number, sufficiencyFlag: boolean) =>
  apiRequest<{ data: CaseEvidence; message: string }>(
    `${BASE}/cases/${caseId}/evidence/${evidenceId}/sufficiency/`,
    {
      method: 'POST',
      body: JSON.stringify({ sufficiency_flag: sufficiencyFlag }),
    },
  );

export const reviewCaseEvidence = (
  caseId: number,
  evidenceId: number,
  reviewStatus: CaseEvidence['review_status'],
  reason: string,
) =>
  apiRequest<{ data: CaseEvidence; message: string }>(
    `${BASE}/cases/${caseId}/evidence/${evidenceId}/review/`,
    {
      method: 'POST',
      body: JSON.stringify({ review_status: reviewStatus, reason }),
    },
  );

export const beginReview = (caseId: number) =>
  apiRequest<{ data: VerificationCase; message: string }>(`${BASE}/cases/${caseId}/begin-review/`, {
    method: 'POST',
  });

export const requestInformation = (caseId: number, notes: string) =>
  apiRequest<{ data: VerificationCase; message: string }>(
    `${BASE}/cases/${caseId}/request-information/`,
    {
      method: 'POST',
      body: JSON.stringify({ notes }),
    },
  );

export const resubmitCase = (caseId: number) =>
  apiRequest<{ data: VerificationCase; message: string }>(`${BASE}/cases/${caseId}/resubmit/`, {
    method: 'POST',
  });

export const recordDecision = (caseId: number, decision: 'APPROVED' | 'REJECTED', notes: string) =>
  apiRequest<{ data: VerificationCase; message: string }>(`${BASE}/cases/${caseId}/decision/`, {
    method: 'POST',
    body: JSON.stringify({ decision, notes }),
  });

export interface BeneficiaryReleaseStatus {
  release_id: number;
  allocation_id: number | null;
  allocation_type: string | null;
  beneficiary_id: number | null;
  status: "AUTHORIZED" | "REVOKED" | "ACKNOWLEDGED";
  notification_status: "PENDING" | "PROCESSING" | "DELIVERED" | "FAILED" | null;
  authorized_at: string;
}

export const getCaseBeneficiaryReleaseStatus = (caseId: number) =>
  apiRequest<{ data: BeneficiaryReleaseStatus[] }>(`${BASE}/cases/${caseId}/release-status/`);

export const retryBeneficiaryReleaseNotification = (releaseId: number) =>
  apiRequest<{ data: { release_id: number; notification_status: string } }>(
    `/verification/releases/${releaseId}/retry-notification/`,
    { method: 'POST' },
  );

export const assessEligibility = (caseId: number, isEligible: boolean, notes: string) =>
  apiRequest<{ data: unknown; message: string }>(
    `${BASE}/cases/${caseId}/assess-eligibility/`,
    {
      method: 'POST',
      body: JSON.stringify({ is_eligible: isEligible, notes }),
    },
  );

export const authorizeDisclosure = (caseId: number, file: File) => {
  const form = new FormData();
  form.append('file', file);
  return apiRequest<{ data: VerificationCase; message: string }>(
    `${BASE}/cases/${caseId}/authorize-disclosure/`,
    {
      method: 'POST',
      body: form,
    },
  );
};

export const revokeDisclosure = (caseId: number) =>
  apiRequest<{ message: string }>(`${BASE}/cases/${caseId}/revoke-disclosure/`, {
    method: 'POST',
  });

export const downloadDisclosure = (caseId: number): Promise<Blob> =>
  apiDownload(`${BASE}/cases/${caseId}/disclosure-download/`);

export const withdrawCase = (caseId: number) =>
  apiRequest<{ data: VerificationCase; message: string }>(`${BASE}/cases/${caseId}/withdraw/`, {
    method: 'POST',
  });

export const getWillVerificationStatus = (willId: number) =>
  apiRequest<{ data: Module8VerificationStatus }>(`${BASE}/status/${willId}/`);
