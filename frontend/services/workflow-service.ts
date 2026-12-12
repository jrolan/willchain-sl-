import { apiRequest } from "@/services/auth-service";
import type { WorkflowTypedData } from "@/lib/workflow-wallet.mjs";

export interface WorkflowTransaction {
  status: "AWAITING_SIGNATURE" | "PREPARED" | "PENDING" | "CONFIRMED" | "FAILED" | "REVOKED" | "UNAVAILABLE";
  transaction_hash: string | null;
  block_number: number | null;
  confirmations: number;
  last_error_code: string | null;
  submitted_at: string | null;
  confirmed_at: string | null;
}

export interface WorkflowApproval extends WorkflowTransaction {
  typed_data: WorkflowTypedData | null;
}

export const getWillWorkflowRegistration = (willId: number) =>
  apiRequest<{ data: WorkflowApproval & { will_ref: string } }>(
    `/workflow/wills/${willId}/registration/`,
  );

export const submitWillWorkflowRegistration = (
  willId: number,
  signature: string,
  typedData: WorkflowTypedData,
) =>
  apiRequest<{ data: WorkflowTransaction }>(`/workflow/wills/${willId}/registration/`, {
    method: "POST",
    body: JSON.stringify({
      signature,
      nonce: Number(typedData.message.nonce),
      deadline: Number(typedData.message.deadline),
    }),
  });

export const prepareBeneficiaryReleaseRevocation = (
  caseId: number,
  beneficiaryId: number,
) =>
  apiRequest<{ data: WorkflowApproval }>(
    `/workflow/cases/${caseId}/releases/${beneficiaryId}/revoke/`,
  );

export const submitBeneficiaryReleaseRevocation = (
  caseId: number,
  beneficiaryId: number,
  signature: string,
  typedData: WorkflowTypedData,
) =>
  apiRequest<{ data: WorkflowTransaction }>(
    `/workflow/cases/${caseId}/releases/${beneficiaryId}/revoke/`,
    {
      method: "POST",
      body: JSON.stringify({
        signature,
        nonce: Number(typedData.message.nonce),
        deadline: Number(typedData.message.deadline),
      }),
    },
  );

export const getCaseWorkflowApproval = (caseId: number) =>
  apiRequest<{ data: WorkflowApproval & { case_ref: string; witness_count: number } }>(
    `/workflow/cases/${caseId}/approval/`,
  );

export const submitCaseWorkflowApproval = (
  caseId: number,
  signature: string,
  typedData: WorkflowTypedData,
) =>
  apiRequest<{ data: WorkflowTransaction }>(`/workflow/cases/${caseId}/approval/`, {
    method: "POST",
    body: JSON.stringify({
      signature,
      nonce: Number(typedData.message.nonce),
      deadline: Number(typedData.message.deadline),
    }),
  });

export const getWitnessWorkflowConfirmation = (confirmationId: number) =>
  apiRequest<{ data: WorkflowApproval }>(
    `/workflow/witness-confirmations/${confirmationId}/`,
  );

export const prepareBeneficiaryReleaseApprovals = (
  caseId: number,
  beneficiaryIds: number[],
) =>
  apiRequest<{
    data: {
      releases: Array<{
        beneficiary_id: number;
        beneficiary_ref: string;
        typed_data: WorkflowTypedData | null;
      }>;
    };
  }>(`/workflow/cases/${caseId}/releases/prepare/`, {
    method: "POST",
    body: JSON.stringify({ beneficiary_ids: beneficiaryIds }),
  });

export const submitBeneficiaryReleaseApproval = (
  caseId: number,
  beneficiaryId: number,
  signature: string,
  typedData: WorkflowTypedData,
) =>
  apiRequest<{ data: WorkflowTransaction; message?: string }>(
    `/workflow/cases/${caseId}/releases/${beneficiaryId}/`,
    {
      method: "POST",
      body: JSON.stringify({
        signature,
        nonce: Number(typedData.message.nonce),
        deadline: Number(typedData.message.deadline),
      }),
    },
  );

export const getCaseWorkflowStatus = (caseId: number) =>
  apiRequest<{
    data: WorkflowTransaction & {
      case_ref: string;
      witness_count: number;
      witnesses: Array<{
        confirmation_id: number;
        status: string;
        blockchain_status: WorkflowTransaction["status"] | "PREPARED";
        transaction_hash: string | null;
      }>;
      releases: Array<{
        workflow_id: number;
        beneficiary_id: number;
        status: WorkflowTransaction["status"];
        release_id: number | null;
        transaction_hash: string | null;
        confirmations: number;
      }>;
    };
  }>(`/workflow/cases/${caseId}/status/`);

export const getWorkflowPauseStatus = () =>
  apiRequest<{ data: { paused: boolean } }>("/workflow/admin/pause/");

export const setWorkflowPause = (paused: boolean) =>
  apiRequest<{ data: { paused: boolean; transaction_hash: string | null }; message: string }>(
    "/workflow/admin/pause/",
    { method: "POST", body: JSON.stringify({ paused }) },
  );

export const emergencyRevokeBeneficiaryRelease = (releaseWorkflowId: number) =>
  apiRequest<{ data: { status: "CONFIRMED" | "PENDING"; transaction_hash: string }; message: string }>(
    `/workflow/admin/releases/${releaseWorkflowId}/revoke/`,
    { method: "POST" },
  );
