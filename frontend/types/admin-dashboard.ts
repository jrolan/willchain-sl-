export interface AdminAssignment {
  name: string;
  status: string;
  attestation_status?: string | null;
}

export interface AdminWillRecord {
  will_id: number;
  status: string;
  owner_name: string;
  assigned_lawyers: AdminAssignment[];
  assigned_witnesses: AdminAssignment[];
  created_at: string;
  finalized_at: string | null;
}

export type AdminBlockchainRecordKind =
  | "WILL_INTEGRITY"
  | "DOCUMENT_INTEGRITY"
  | "WILL_REGISTRATION"
  | "LAWYER_APPROVAL"
  | "WITNESS_CONFIRMATION"
  | "BENEFICIARY_RELEASE"
  | "RELEASE_REVOCATION"
  | "WORKFLOW_ADMIN_CONTROL";

export interface AdminBlockchainRecord {
  record_id: string;
  kind: AdminBlockchainRecordKind;
  reference: string;
  will_id: number | null;
  status: string;
  network: string | null;
  chain_id: number | null;
  contract_address: string | null;
  transaction_hash: string | null;
  block_number: number | null;
  confirmations: number;
  last_error_code: string | null;
  created_at: string;
  confirmed_at: string | null;
}
