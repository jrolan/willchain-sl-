export type CaseType = 'PRE_DEATH_REVIEW' | 'POST_DEATH_VERIFY';

export type SubmissionType = 'OWNER_INITIATED' | 'BENEFICIARY_CLAIM' | 'CLAIMED_EXECUTOR' | 'LEGAL_VERIFIER_INITIATED';

export type CaseStatus =
  | 'PENDING_ELIGIBILITY'
  | 'OPEN'
  | 'INFORMATION_REQUIRED'
  | 'UNDER_REVIEW'
  | 'APPROVED'
  | 'REJECTED'
  | 'WITHDRAWN';

export type EvidenceType =
  | 'DEATH_CERTIFICATE'
  | 'IDENTITY_DOCUMENT'
  | 'PROBATE_DOCUMENT'
  | 'RELATIONSHIP_PROOF'
  | 'WILL_COPY'
  | 'OTHER';

export interface AssignedLawyerDisplay {
  display_name: string;
  assigned_at: string | null;
}

export interface CaseStatusHistoryItem {
  id: number;
  from_status: string;
  to_status: string;
  actor_role: string | null;
  notes: string;
  created_at: string;
}

export interface CaseEvidence {
  id: number;
  evidence_type: EvidenceType;
  description: string;
  original_filename: string;
  media_type: string;
  file_size: number;
  checksum_sha256: string;
  sufficiency_flag: boolean;
  review_status: "PENDING" | "ACCEPTED" | "REJECTED" | "ADDITIONAL_INFORMATION_REQUIRED";
  review_reason: string;
  reviewed_by: number | null;
  reviewed_at: string | null;
  uploaded_by_name: string | null;
  created_at: string;
}

export interface WitnessConfirmationSummary {
  assigned: number;
  confirmed: number;
  pending: number;
  disputed: number;
}

export interface CaseWitnessConfirmation {
  id: number;
  witness_name: string;
  status: "PENDING" | "CONFIRMED" | "DISPUTED";
  statement: string;
  requested_at: string;
  responded_at: string | null;
}

export interface MyWitnessConfirmation {
  id: number;
  case_id: number;
  will_title: string;
  owner_name: string;
  status: "PENDING" | "CONFIRMED" | "DISPUTED";
  statement: string;
  requested_at: string;
  responded_at: string | null;
}

export interface WillDisclosureAuthorization {
  id: number;
  original_filename: string;
  media_type: string;
  file_size: number;
  checksum_sha256: string;
  is_active: boolean;
  revoked_at: string | null;
  created_at: string;
}

export interface EligibilityAssessment {
  id: number;
  is_eligible: boolean;
  notes: string;
  assessed_at: string;
  assessed_by_name: string | null;
}

export interface VerificationCase {
  id: number;
  will: number | null;
  will_title: string | null;
  will_owner_display_name: string | null;
  initiator_id: number;
  assigned_lawyer_id: number | null;
  case_type: CaseType;
  submission_type: SubmissionType;
  status: CaseStatus;
  claimed_executor_basis: string;
  decision_notes: string;
  information_request_notes: string;
  submitted_at: string | null;
  witness_confirmation_summary: WitnessConfirmationSummary;
  assigned_lawyer_display: AssignedLawyerDisplay | null;
  evidence: CaseEvidence[];
  status_history: CaseStatusHistoryItem[];
  disclosure_authorization: WillDisclosureAuthorization | null;
  eligibility_assessment: EligibilityAssessment | null;
  linked_prior_case: number | null;
  created_at: string;
  updated_at: string;
}

export interface CaseBeneficiaryWillEntry {
  beneficiary_id: number;
  full_name: string;
  recipient_email: string;
  relationship_type: string;
  eligible: boolean;
  reason: string;
  beneficiary_entries: Array<Record<string, string>>;
  gifts: Array<Record<string, string>>;
  review_status: "PENDING" | "VERIFIED" | "WITHHELD";
  reviewed_at: string | null;
  release_id: number | null;
  release_status: "AUTHORIZED" | "REVOKED" | "ACKNOWLEDGED" | null;
  notification_status: "PENDING" | "PROCESSING" | "DELIVERED" | "FAILED" | null;
}

export interface CreateCasePayload {
  will?: number | null;
  case_type: CaseType;
  submission_type: SubmissionType;
  claimed_executor_basis?: string;
  linked_prior_case?: number | null;
}

export interface Module8VerificationStatus {
  case_id: number;
  will_id: number;
  case_type: CaseType;
  status: CaseStatus;
  approved_at: string | null;
}
