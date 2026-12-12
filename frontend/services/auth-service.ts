import type { AuthResponse, Invitation, InvitationDetail, InvitationStatus, User, WalletStatus } from "@/types/auth";
import type { Will, WillPayload } from "@/types/wills";

const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000/api/v1";
let accessToken: string | null = null;

export class ApiRequestError extends Error {
  constructor(message: string, public readonly status: number, public readonly code?: string) {
    super(message);
    this.name = "ApiRequestError";
  }
}

export function getAccessToken(): string | null {
  return accessToken;
}

export function setAccessToken(token: string | null): void {
  accessToken = token;
}

function csrfToken(): string | undefined {
  if (typeof document === "undefined") return undefined;
  return document.cookie
    .split("; ")
    .find((cookie) => cookie.startsWith("csrftoken="))
    ?.split("=")[1];
}

async function parseResponse<T>(response: Response): Promise<T> {
  if (response.ok) return response.status === 204 ? (undefined as T) : response.json();
  const raw = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  const nestedError = raw.error && typeof raw.error === 'object' ? raw.error : null;
  let message = (nestedError && 'message' in nestedError ? nestedError.message : undefined) ?? raw.detail ?? raw.message;
  const code = nestedError && 'code' in nestedError && typeof nestedError.code === "string" ? nestedError.code : undefined;
  if (!message && typeof raw === "object") {
    const firstKey = Object.keys(raw)[0];
    if (firstKey) {
      const val = raw[firstKey];
      message = Array.isArray(val) ? val.join(" ") : String(val);
    }
  }
  throw new ApiRequestError(
    typeof message === 'string' && message ? message : "The request could not be completed.",
    response.status,
    code,
  );
}

async function request<T>(path: string, init: RequestInit = {}, retry = true): Promise<T> {
  const headers = new Headers(init.headers);
  if (!(init.body instanceof FormData)) headers.set("Content-Type", "application/json");
  if (accessToken) headers.set("Authorization", `Bearer ${accessToken}`);

  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      headers,
      credentials: "include",
    });
  } catch {
    throw new Error(`Unable to reach the WillChain server at ${API_BASE_URL}. Make sure the backend is running.`);
  }

  if (response.status === 401 && retry && !path.includes("/login") && !path.includes("/refresh")) {
    try {
      await refreshAccessToken();
      return request<T>(path, init, false);
    } catch {
      accessToken = null;
      throw new Error("Your session has expired. Please sign in again.");
    }
  }
  return parseResponse<T>(response);
}

export function apiRequest<T>(path: string, init: RequestInit = {}): Promise<T> {
  return request<T>(path, init);
}

async function requestBlob(path: string, retry = true): Promise<Blob> {
  const headers = new Headers();
  if (accessToken) headers.set('Authorization', `Bearer ${accessToken}`);

  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, { headers, credentials: 'include' });
  } catch {
    throw new Error(`Unable to reach the WillChain server at ${API_BASE_URL}. Make sure the backend is running.`);
  }

  if (response.status === 401 && retry) {
    try {
      await refreshAccessToken();
      return requestBlob(path, false);
    } catch {
      accessToken = null;
      throw new Error('Your session has expired. Please sign in again.');
    }
  }
  if (!response.ok) await parseResponse<never>(response);
  return response.blob();
}

export function apiDownload(path: string): Promise<Blob> {
  return requestBlob(path);
}

export async function register(payload: Record<string, string>): Promise<{ data: User; message: string }> {
  return request("/auth/register/", { method: "POST", body: JSON.stringify(payload) });
}

export async function login(email: string, password: string, invitationToken?: string): Promise<User> {
  const response = await request<AuthResponse>("/auth/login/", {
    method: "POST",
    body: JSON.stringify({ email, password, ...(invitationToken ? { invitation_token: invitationToken } : {}) }),
  });
  accessToken = response.data.access;
  return response.data.user;
}

export async function googleLogin(idToken: string): Promise<User> {
  const response = await request<AuthResponse>("/auth/google/login/", {
    method: "POST",
    body: JSON.stringify({ id_token: idToken }),
  });
  accessToken = response.data.access;
  return response.data.user;
}

export async function refreshAccessToken(): Promise<void> {
  const headers = new Headers();
  const token = csrfToken();
  if (token) headers.set("X-CSRFToken", token);
  const response = await fetch(`${API_BASE_URL}/auth/token/refresh/`, {
    method: "POST",
    headers,
    credentials: "include",
  });
  const result = await parseResponse<{ data: { access: string } }>(response);
  accessToken = result.data.access;
}

export async function logout(): Promise<void> {
  try {
    await request("/auth/logout/", { method: "POST" });
  } finally {
    accessToken = null;
  }
}

function normalizeUserResponse(response: User | { data: User }): { data: User } {
  return "data" in response ? response : { data: response };
}

export async function getProfile(): Promise<{ data: User }> {
  return normalizeUserResponse(await request<User | { data: User }>("/auth/me/"));
}

export async function updateProfile(payload: FormData | Pick<User, "first_name" | "last_name" | "phone_number">): Promise<{ data: User }> {
  return normalizeUserResponse(await request<User | { data: User }>("/auth/me/", {
    method: "PATCH",
    body: payload instanceof FormData ? payload : JSON.stringify(payload),
  }));
}

export async function changePassword(payload: { current_password: string; new_password: string; new_password_confirmation: string }): Promise<{ message: string }> {
  return request("/auth/change-password/", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export interface WalletChallenge {
  challenge_id: number;
  address: string;
  chain_id: number;
  purpose: "LINK" | "REPLACE" | "UNLINK";
  message: string;
  expires_at: string;
}

export async function getWalletStatus(): Promise<{ data: WalletStatus }> {
  return request("/auth/wallet/status/");
}

export async function createWalletChallenge(address: string, purpose: "LINK" | "REPLACE" | "UNLINK" = "LINK"): Promise<{ data: WalletChallenge }> {
  return request("/auth/wallet/challenge/", {
    method: "POST",
    body: JSON.stringify({ address, purpose }),
  });
}

export async function verifyWalletSignature(payload: { challenge_id: number; address: string; signature: string }): Promise<{ data: User; message: string }> {
  return request("/auth/wallet/verify/", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function requestWalletRecovery(requestedAddress: string, reason = ""): Promise<{ data: { id: number; status: string; requested_address: string; requested_at: string; eligible_at: string }; message: string }> {
  return request("/auth/wallet/recovery/request/", {
    method: "POST",
    body: JSON.stringify({ requested_address: requestedAddress, reason }),
  });
}

export async function forgotPassword(email: string): Promise<{ message: string }> {
  return request("/auth/forgot-password/", {
    method: "POST",
    body: JSON.stringify({ email }),
  });
}

export async function resetPassword(payload: { uid: string; token: string; new_password: string; new_password_confirmation: string }): Promise<{ message: string }> {
  return request("/auth/reset-password/", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function verifyEmail(payload: { uid: string; token: string }): Promise<{ data: User; message: string }> {
  return request("/auth/verify-email/", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getInvitations(): Promise<{ data: Invitation[] }> {
  return request("/auth/invitations/");
}

export async function sendInvitation(payload: { email: string; first_name?: string; last_name?: string; role: string; message?: string; will: number }): Promise<{ data: Invitation; message: string }> {
  return request("/auth/invitations/", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function getInvitationDetail(token: string): Promise<{ data: InvitationDetail }> {
  return request(`/auth/invitations/accept/?token=${encodeURIComponent(token)}`);
}

export async function getRoleInvitationDetail(role: "lawyer" | "witness", token: string): Promise<{ data: InvitationDetail }> {
  return request(`/auth/invitations/${role}/${encodeURIComponent(token)}/`);
}

export async function acceptInvitation(payload: { token: string; action?: "RESEND_VERIFICATION"; email?: string; first_name?: string; last_name?: string; phone_number?: string; password?: string; password_confirmation?: string }): Promise<{ data: User | null; message: string; verification_sent?: boolean }> {
  return request<{ data: User | null; message: string; verification_sent?: boolean }>("/auth/invitations/accept/", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function acceptRoleInvitation(role: "lawyer" | "witness", token: string, payload: Omit<Parameters<typeof acceptInvitation>[0], "token">): Promise<{ data: User | null; message: string; verification_sent?: boolean }> {
  return request(`/auth/invitations/${role}/${encodeURIComponent(token)}/`, {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function resendInvitation(id: number): Promise<{ data: Invitation; message: string }> {
  return request(`/auth/invitations/${id}/resend/`, { method: "POST" });
}

export async function revokeInvitation(id: number): Promise<{ data: { id: number; status: InvitationStatus }; message: string }> {
  return request(`/auth/invitations/${id}/revoke/`, { method: "POST" });
}

export async function getMyCollaborations(): Promise<{ data: Invitation[] }> {
  return request("/auth/my-collaborations/");
}

export interface WitnessAssignment {
  invitation_id: number;
  will_id: number;
  will_title: string;
  will_status: string;
  will_version: number;
  attestation_status: "NOT_READY" | "PENDING" | "ATTESTED" | "DECLINED";
  responded_at: string | null;
  attested_version: number | null;
}

export async function getMyWitnessAssignments(): Promise<{ data: WitnessAssignment[] }> {
  return request("/wills/my-witness-assignments/");
}

export async function recordWitnessAttestation(
  invitationId: number,
  decision: "ATTESTED" | "DECLINED",
  witnessedSigning = false,
): Promise<{ data: { invitation_id: number; will_id: number; status: string; will_version: number; responded_at: string }; message: string }> {
  return request(`/wills/witness-assignments/${invitationId}/attestation/`, {
    method: "POST",
    body: JSON.stringify({ decision, witnessed_signing: witnessedSigning }),
  });
}

export async function getWills(): Promise<{ data: Will[] }> {
  return request("/wills/");
}

export async function createWill(payload: WillPayload): Promise<{ data: Will; message: string }> {
  return request("/wills/", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateWill(id: number, payload: WillPayload): Promise<{ data: Will; message: string }> {
  return request(`/wills/${id}/`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function finalizeWill(id: number): Promise<{
  data: Will & {
    workflow_registration?: {
      status: string;
      typed_data: import("@/lib/workflow-wallet.mjs").WorkflowTypedData | null;
      transaction_hash?: string | null;
      confirmations?: number;
    };
  };
  message: string;
  workflow_error?: string;
}> {
  return request(`/wills/${id}/finalize/`, {
    method: "POST",
  });
}
