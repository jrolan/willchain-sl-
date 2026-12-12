"use client";

import { useCallback, useEffect, useState } from "react";
import {
  AlertCircle,
  CheckCircle2,
  Clock,
  Download,
  Eye,
  FileCheck,
  Gavel,
  Loader2,
  PlusCircle,
  RefreshCw,
  RotateCcw,
  Send,
  Upload,
} from "lucide-react";
import Image from "next/image";

import { DashboardShell } from "@/components/layout/dashboard-shell";
import { useAuth } from "@/lib/auth-context";
import { signWorkflowApproval } from "@/lib/workflow-wallet.mjs";
import type { EthereumProvider } from "@/lib/wallet-provider.mjs";
import {
  getDecisionEvidenceReadiness,
  getOCRFieldDisplayState,
  getOCRFileValidationError,
  isOCRJobActive,
} from "@/lib/ocr-rules.mjs";
import { getInvitations } from "@/services/auth-service";
import {
  getCaseOCRRecords,
  queueEvidenceOCR,
  retryEvidenceOCR,
} from "@/services/ocr-service";
import {
  assignInvitedLawyer,
  assessEligibility,
  authorizeDisclosure,
  beginReview,
  createCase,
  downloadDisclosure,
  downloadEvidence,
  getCaseBeneficiaryReleaseStatus,
  getAssignedReviewWills,
  getCases,
  getCaseBeneficiaryWillEntries,
  getCaseWitnessConfirmations,
  recordDecision,
  reviewCaseEvidence,
  reviewCaseBeneficiaryWillEntry,
  requestInformation,
  resubmitCase,
  revokeDisclosure,
  submitCase,
  uploadEvidence,
  withdrawCase,
  retryBeneficiaryReleaseNotification,
} from "@/services/verification-service";
import type { Invitation } from "@/types/auth";
import type { BeneficiaryReleaseStatus } from "@/services/verification-service";
import type {
  CaseEvidence,
  CaseBeneficiaryWillEntry,
  CaseWitnessConfirmation,
  CaseStatus,
  EvidenceType,
  VerificationCase,
} from "@/types/verification";
import type { DeathCertificateOCRRecord, OCRFieldResult, OCRJsonValue } from "@/types/ocr";
import type { LawyerWillContent } from "@/types/wills";
import {
  getCaseWorkflowApproval,
  getCaseWorkflowStatus,
  prepareBeneficiaryReleaseApprovals,
  prepareBeneficiaryReleaseRevocation,
  emergencyRevokeBeneficiaryRelease,
  submitBeneficiaryReleaseApproval,
  submitBeneficiaryReleaseRevocation,
  submitCaseWorkflowApproval,
} from "@/services/workflow-service";

const STATUS_BADGE_CLASSES: Record<CaseStatus, string> = {
  PENDING_ELIGIBILITY: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300",
  OPEN: "bg-blue-100 text-blue-800 dark:bg-blue-950 dark:text-blue-300",
  INFORMATION_REQUIRED: "bg-purple-100 text-purple-800 dark:bg-purple-950 dark:text-purple-300",
  UNDER_REVIEW: "bg-indigo-100 text-indigo-800 dark:bg-indigo-950 dark:text-indigo-300",
  APPROVED: "bg-blue-100 text-blue-800 dark:bg-emerald-950 dark:text-emerald-300",
  REJECTED: "bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-300",
  WITHDRAWN: "bg-slate-100 text-slate-800 dark:bg-slate-900 dark:text-slate-300",
};

const OCR_STATUS_CLASSES: Record<DeathCertificateOCRRecord["status"], string> = {
  PENDING: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300",
  PROCESSING: "bg-blue-100 text-blue-800 dark:bg-blue-950 dark:text-blue-300",
  COMPLETED: "bg-blue-100 text-blue-800 dark:bg-emerald-950 dark:text-emerald-300",
  FAILED: "bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-300",
};

const OCR_FIELD_STATUS_LABELS = {
  needs_review: "Needs review",
  low_confidence: "Low confidence",
  unavailable: "Not extracted",
  normalized: "Normalized",
  extracted: "Extracted",
} as const;

const OCR_FIELD_STATUS_CLASSES = {
  needs_review: "bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300",
  low_confidence: "bg-orange-100 text-orange-800 dark:bg-orange-950 dark:text-orange-300",
  unavailable: "bg-slate-100 text-slate-700 dark:bg-slate-800 dark:text-slate-300",
  normalized: "bg-indigo-100 text-indigo-800 dark:bg-indigo-950 dark:text-indigo-300",
  extracted: "bg-blue-100 text-blue-800 dark:bg-emerald-950 dark:text-emerald-300",
} as const;

function getVerificationStep(status: CaseStatus): number {
  if (status === "PENDING_ELIGIBILITY") return 1;
  if (status === "OPEN") return 2;
  if (status === "INFORMATION_REQUIRED") return 2;
  if (status === "UNDER_REVIEW") return 3;
  if (status === "APPROVED" || status === "REJECTED" || status === "WITHDRAWN") return 4;
  return 1;
}

const VERIFICATION_STEPS = [
  "Eligibility",
  "Evidence",
  "Legal Review",
  "Decision",
] as const;

function formatOCRValue(value: OCRJsonValue): string {
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  if (Array.isArray(value)) return value.map((item) => formatOCRValue(item)).join(", ");
  if (value && typeof value === "object") {
    return Object.entries(value)
      .map(([key, item]) => `${key.replaceAll("_", " ")}: ${formatOCRValue(item)}`)
      .join(" · ");
  }
  return "—";
}

function getOCRFieldLabel(name: string): string {
  return name.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function OCRExtractedFields({ record }: { record: DeathCertificateOCRRecord }) {
  const fieldNames = new Set([
    ...Object.entries(record.extracted_data)
      .filter(([, value]) => value !== null)
      .map(([name]) => name),
    ...Object.entries(record.field_results)
      .filter(([, result]) => result.status !== "unavailable" || result.value != null)
      .map(([name]) => name),
  ]);
  const fields = [...fieldNames].sort();

  if (fields.length === 0) {
    return <p className="mt-3 text-sm text-slate-500">The OCR worker returned no field suggestions.</p>;
  }

  return (
    <dl className="mt-3 grid gap-2 sm:grid-cols-2">
      {fields.map((name) => {
        const result: OCRFieldResult | undefined = record.field_results[name];
        const value = record.extracted_data[name] ?? result?.value ?? null;
        const state = getOCRFieldDisplayState({
          status: result?.status,
          value,
          recognizedText: result?.recognized_text,
        });
        return (
          <div key={name} className="min-w-0 rounded-md border border-slate-200 bg-white p-3 dark:border-slate-800 dark:bg-slate-950">
            <dt className="flex flex-wrap items-center justify-between gap-2 text-xs font-semibold text-slate-700 dark:text-slate-200">
              <span>{getOCRFieldLabel(name)}</span>
              <span className={`rounded-full px-2 py-0.5 text-[10px] ${OCR_FIELD_STATUS_CLASSES[state]}`}>
                {OCR_FIELD_STATUS_LABELS[state]}
              </span>
            </dt>
            <dd className="mt-2 break-words text-sm text-slate-900 dark:text-white">
              {value == null ? "No value returned" : formatOCRValue(value)}
            </dd>
            {result?.recognized_text && result.recognized_text !== value && (
              <p className="mt-2 break-words text-xs text-slate-500">
                OCR text: {result.recognized_text}
              </p>
            )}
            {result?.candidate_values && result.candidate_values.length > 0 && (
              <p className="mt-2 break-words text-xs text-amber-800 dark:text-amber-300">
                Candidates: {result.candidate_values.join(" · ")}
              </p>
            )}
            {result?.source && (
              <p className="mt-2 text-[11px] text-slate-500">
                {result.source.engine ? `${result.source.engine} engine` : "OCR source"}
                {result.source.page_number ? ` · page ${result.source.page_number}` : ""}
                {typeof result.confidence === "number" ? ` · ${Math.round(result.confidence * 100)}% engine confidence` : ""}
              </p>
            )}
            {result?.secondary?.value != null && result.secondary.value !== value && (
              <p className="mt-2 break-words text-xs text-indigo-700 dark:text-indigo-300">
                Secondary OCR suggestion: {formatOCRValue(result.secondary.value)}
              </p>
            )}
          </div>
        );
      })}
    </dl>
  );
}

export default function VerificationDashboardPage() {
  const { user } = useAuth();
  const [cases, setCases] = useState<VerificationCase[]>([]);
  const [assignedWills, setAssignedWills] = useState<LawyerWillContent[]>([]);
  const [lawyerInvitations, setLawyerInvitations] = useState<Invitation[]>([]);
  const [selectedInvitationId, setSelectedInvitationId] = useState("");
  const [selectedCase, setSelectedCase] = useState<VerificationCase | null>(null);
  const [caseBeneficiaries, setCaseBeneficiaries] = useState<CaseBeneficiaryWillEntry[]>([]);
  const [releaseStatuses, setReleaseStatuses] = useState<BeneficiaryReleaseStatus[]>([]);
  const [workflowStatusRecord, setWorkflowStatusRecord] = useState<{
    caseId: number;
    data: Awaited<ReturnType<typeof getCaseWorkflowStatus>>["data"];
  } | null>(null);
  const [witnessConfirmations, setWitnessConfirmations] = useState<CaseWitnessConfirmation[]>([]);
  const [witnessCaseId, setWitnessCaseId] = useState<number | null>(null);
  const [evidenceReviewReasons, setEvidenceReviewReasons] = useState<Record<number, string>>({});
  const [evidenceReviewStatuses, setEvidenceReviewStatuses] = useState<Record<number, CaseEvidence["review_status"]>>({});
  const [beneficiaryCaseId, setBeneficiaryCaseId] = useState<number | null>(null);
  const [selectedReleaseIds, setSelectedReleaseIds] = useState<number[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  const [selectedWillId, setSelectedWillId] = useState("");

  // Form states for evidence upload
  const [evidenceType, setEvidenceType] = useState<EvidenceType>("DEATH_CERTIFICATE");
  const [evidenceDescription, setEvidenceDescription] = useState("");
  const [evidenceFile, setEvidenceFile] = useState<File | null>(null);
  const [ocrRecords, setOcrRecords] = useState<DeathCertificateOCRRecord[]>([]);
  const [ocrLoadedKey, setOcrLoadedKey] = useState<string | null>(null);
  const [ocrBusyEvidenceId, setOcrBusyEvidenceId] = useState<number | null>(null);
  const [ocrReloadVersion, setOcrReloadVersion] = useState(0);
  const [previewEvidenceId, setPreviewEvidenceId] = useState<number | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [previewBusyEvidenceId, setPreviewBusyEvidenceId] = useState<number | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);

  // Form states for lawyer review actions
  const [requestNotes, setRequestNotes] = useState("");
  const [decisionNotes, setDecisionNotes] = useState("");
  const [eligibilityNotes, setEligibilityNotes] = useState("");

  // Will copy disclosure file
  const [disclosureFile, setDisclosureFile] = useState<File | null>(null);
  const selectedCaseId = selectedCase?.id;
  const selectedCaseAssignedLawyerId = selectedCase?.assigned_lawyer_id;
  const selectedCaseType = selectedCase?.case_type;
  const selectedCaseStatus = selectedCase?.status;
  const workflowStatus = workflowStatusRecord && workflowStatusRecord.caseId === selectedCaseId
    ? workflowStatusRecord.data
    : null;

  const cacheWorkflowStatus = useCallback((
    caseId: number,
    data: Awaited<ReturnType<typeof getCaseWorkflowStatus>>["data"],
  ) => setWorkflowStatusRecord({ caseId, data }), []);

  const fetchCases = async () => {
    try {
      setLoading(true);
      setError(null);
      const res = await getCases();
      setCases(res.data);
      if (selectedCase) {
        const refreshed = res.data.find((c) => c.id === selectedCase.id);
        if (refreshed) setSelectedCase(refreshed);
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to load verification cases.";
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    let active = true;
    getCases()
      .then(({ data }) => {
        if (active) setCases(data);
      })
      .catch((requestError: unknown) => {
        if (active) setError(requestError instanceof Error ? requestError.message : "Failed to load verification cases.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    getAssignedReviewWills()
      .then(({ data }) => {
        if (active) setAssignedWills(data);
      })
      .catch((requestError: unknown) => {
        if (active) setError(requestError instanceof Error ? requestError.message : "Unable to load wills assigned to your lawyer account.");
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (user?.role !== "OWNER") return;
    let active = true;
    getInvitations()
      .then(({ data }) => {
        if (active) setLawyerInvitations(data.filter((invitation) => invitation.role === "LAWYER_VERIFIER" && invitation.status === "ACCEPTED"));
      })
      .catch((requestError: unknown) => {
        if (active) setError(requestError instanceof Error ? requestError.message : "Unable to load accepted legal verifier invitations.");
      });
    return () => {
      active = false;
    };
  }, [user?.role]);

  useEffect(() => {
    const canReviewBeneficiaryEntries = selectedCaseAssignedLawyerId === user?.id;
    const canMonitorReleaseStatus = user?.role === "ADMINISTRATOR" || canReviewBeneficiaryEntries;
    if (!selectedCaseId || selectedCaseType !== "POST_DEATH_VERIFY" || !["UNDER_REVIEW", "APPROVED"].includes(selectedCaseStatus ?? "")) {
      return;
    }
    let active = true;
    if (canReviewBeneficiaryEntries) {
      getCaseBeneficiaryWillEntries(selectedCaseId)
        .then(({ data }) => {
          if (active) {
            setCaseBeneficiaries(data);
            setBeneficiaryCaseId(selectedCaseId);
          }
        })
        .catch((requestError: unknown) => {
          if (active) setError(requestError instanceof Error ? requestError.message : "Unable to load will entries for beneficiary review.");
        });
    }
    if (selectedCaseStatus === "APPROVED" && canMonitorReleaseStatus) {
      getCaseBeneficiaryReleaseStatus(selectedCaseId)
        .then(({ data }) => {
          if (active) setReleaseStatuses(data);
        })
        .catch((requestError: unknown) => {
          if (active) setError(requestError instanceof Error ? requestError.message : "Unable to load beneficiary release notification status.");
        });
    }
    return () => {
      active = false;
    };
  }, [selectedCaseAssignedLawyerId, selectedCaseId, selectedCaseType, selectedCaseStatus, user?.id, user?.role]);

  useEffect(() => {
    if (!selectedCaseId || selectedCaseType !== "POST_DEATH_VERIFY" || selectedCaseStatus !== "APPROVED") {
      return;
    }
    let active = true;
    const refreshWorkflowStatus = () => {
      getCaseWorkflowStatus(selectedCaseId)
        .then(({ data }) => {
          if (active) cacheWorkflowStatus(selectedCaseId, data);
        })
        .catch((requestError: unknown) => {
          if (active) {
            setError(requestError instanceof Error ? requestError.message : "Blockchain workflow status is unavailable.");
          }
        });
    };
    refreshWorkflowStatus();
    const timer = window.setInterval(refreshWorkflowStatus, 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [selectedCaseId, selectedCaseType, selectedCaseStatus, cacheWorkflowStatus]);

  useEffect(() => {
    if (
      !user
      || selectedCaseAssignedLawyerId !== user.id
      || !selectedCaseId
      || selectedCaseType !== "POST_DEATH_VERIFY"
    ) {
      setWitnessConfirmations([]);
      setWitnessCaseId(null);
      return;
    }
    let active = true;
    getCaseWitnessConfirmations(selectedCaseId)
      .then(({ data }) => {
        if (active) {
          setWitnessConfirmations(data);
          setWitnessCaseId(selectedCaseId);
        }
      })
      .catch((requestError: unknown) => {
        if (active) setError(requestError instanceof Error ? requestError.message : "Unable to load witness confirmation statuses.");
      });
    return () => {
      active = false;
    };
  }, [selectedCaseAssignedLawyerId, selectedCaseId, selectedCaseType, user]);

  function selectCase(caseItem: VerificationCase) {
    if (selectedCase?.id !== caseItem.id) {
      setPreviewEvidenceId(null);
      setPreviewError(null);
      setPreviewUrl(null);
    }
    setSelectedCase(caseItem);
    setSelectedReleaseIds([]);
    setReleaseStatuses([]);
    setCaseBeneficiaries([]);
    setBeneficiaryCaseId(null);
    setWitnessConfirmations([]);
    setWitnessCaseId(null);
  }

  const handleAssignInvitedLawyer = async () => {
    if (!selectedCase || !selectedInvitationId) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);
    try {
      const response = await assignInvitedLawyer(selectedCase.id, Number(selectedInvitationId));
      setSelectedCase(response.data);
      setSuccessMessage(response.message);
      await fetchCases();
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to assign this invited legal verifier.");
    } finally {
      setBusy(false);
    }
  };

  const handleCreateCase = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    setSuccessMessage(null);

    try {
      const payload = {
        case_type: "POST_DEATH_VERIFY" as const,
        submission_type: "LEGAL_VERIFIER_INITIATED" as const,
        will: Number(selectedWillId),
      };
      const res = await createCase(payload);
      setSuccessMessage(res.message || "Verification case created.");
      await fetchCases();
      selectCase(res.data);
      setSelectedWillId("");
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to create verification case.";
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleUploadEvidence = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedCase || !evidenceFile) return;
    if (evidenceType === "DEATH_CERTIFICATE") {
      const fileError = getOCRFileValidationError(evidenceFile);
      if (fileError) {
        setError(fileError);
        return;
      }
    }

    setBusy(true);
    setError(null);
    setSuccessMessage(null);

    try {
      const res = await uploadEvidence(
        selectedCase.id,
        evidenceFile,
        evidenceType,
        evidenceDescription,
      );
      const uploadMessage = res.message || "Evidence file uploaded.";
      setSuccessMessage(
        evidenceType === "DEATH_CERTIFICATE" && selectedCase.case_type === "POST_DEATH_VERIFY"
          ? `${uploadMessage} OCR is queued for the backend worker; this page does not start the worker.`
          : uploadMessage,
      );
      setEvidenceFile(null);
      setEvidenceDescription("");
      await fetchCases();
      if (evidenceType === "DEATH_CERTIFICATE" && selectedCase.case_type === "POST_DEATH_VERIFY") {
        setOcrReloadVersion((version) => version + 1);
      }
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to upload evidence.";
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleDownloadEvidence = async (evidence: CaseEvidence) => {
    if (!selectedCase) return;
    try {
      const blob = await downloadEvidence(selectedCase.id, evidence.id);
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = evidence.original_filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to download evidence.";
      setError(msg);
    }
  };

  const handlePreviewEvidence = async (evidence: CaseEvidence) => {
    if (!selectedCase) return;
    setPreviewBusyEvidenceId(evidence.id);
    setPreviewError(null);
    try {
      const blob = await downloadEvidence(selectedCase.id, evidence.id);
      setPreviewUrl((currentUrl) => {
        if (currentUrl) window.URL.revokeObjectURL(currentUrl);
        return window.URL.createObjectURL(blob);
      });
      setPreviewEvidenceId(evidence.id);
    } catch (requestError: unknown) {
      setPreviewError(requestError instanceof Error ? requestError.message : "Unable to preview this private evidence file.");
    } finally {
      setPreviewBusyEvidenceId(null);
    }
  };

  const handleQueueOCR = async (evidence: CaseEvidence, retry = false) => {
    if (!selectedCase || !canAccessOCR) return;
    setOcrBusyEvidenceId(evidence.id);
    setError(null);
    setSuccessMessage(null);
    try {
      const record = retry
        ? await retryEvidenceOCR(selectedCase.id, evidence.id)
        : await queueEvidenceOCR(selectedCase.id, evidence.id);
      setOcrRecords((records) => [
        record,
        ...records.filter((record) => record.evidence_id !== evidence.id),
      ]);
      setSuccessMessage(
        retry
          ? "OCR retry queued. Results will update when the backend worker processes it."
          : "OCR job queued. Results will update when the backend worker processes it.",
      );
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to queue OCR for this certificate.");
    } finally {
      setOcrBusyEvidenceId(null);
    }
  };

  const handleAuthorizeDisclosure = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedCase || !disclosureFile) return;

    setBusy(true);
    setError(null);
    setSuccessMessage(null);

    try {
      const res = await authorizeDisclosure(selectedCase.id, disclosureFile);
      setSuccessMessage(res.message || "Will disclosure authorized.");
      setDisclosureFile(null);
      await fetchCases();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to authorize disclosure.";
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleRevokeDisclosure = async () => {
    if (!selectedCase) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);

    try {
      const res = await revokeDisclosure(selectedCase.id);
      setSuccessMessage(res.message || "Will disclosure revoked.");
      await fetchCases();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to revoke disclosure.";
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleDownloadDisclosure = async () => {
    if (!selectedCase) return;
    try {
      const blob = await downloadDisclosure(selectedCase.id);
      const url = window.URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = selectedCase.disclosure_authorization?.original_filename || "will_copy.pdf";
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.URL.revokeObjectURL(url);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to download disclosed will copy.";
      setError(msg);
    }
  };

  const handleSubmitCase = async () => {
    if (!selectedCase) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);

    try {
      const res = await submitCase(selectedCase.id);
      setSuccessMessage(res.message || "Case submitted for review.");
      await fetchCases();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to submit case.";
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleResubmit = async () => {
    if (!selectedCase) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);

    try {
      const res = await resubmitCase(selectedCase.id);
      setSuccessMessage(res.message || "Additional information submitted.");
      await fetchCases();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to resubmit case.";
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleWithdraw = async () => {
    if (!selectedCase) return;
    if (!window.confirm("Withdraw this verification case? This action cannot be reversed.")) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);

    try {
      const res = await withdrawCase(selectedCase.id);
      setSuccessMessage(res.message || "Case withdrawn.");
      await fetchCases();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to withdraw case.";
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleAssessEligibility = async (eligible: boolean) => {
    if (!selectedCase) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);

    try {
      const res = await assessEligibility(selectedCase.id, eligible, eligibilityNotes);
      setSuccessMessage(res.message || "Eligibility assessment recorded.");
      setEligibilityNotes("");
      await fetchCases();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to assess eligibility.";
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleBeginReview = async () => {
    if (!selectedCase) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);

    try {
      const res = await beginReview(selectedCase.id);
      setSuccessMessage(res.message || "Review started.");
      await fetchCases();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to begin review.";
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleRequestInformation = async () => {
    if (!selectedCase || !requestNotes.trim()) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);

    try {
      const res = await requestInformation(selectedCase.id, requestNotes);
      setSuccessMessage(res.message || "Information requested.");
      setRequestNotes("");
      await fetchCases();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to request information.";
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const signAndSubmitCaseWorkflowApproval = async (): Promise<boolean> => {
    if (!selectedCase) return false;
    const { data: prepared } = await getCaseWorkflowApproval(selectedCase.id);
    if (prepared.status === "CONFIRMED") {
      const { data } = await getCaseWorkflowStatus(selectedCase.id);
      cacheWorkflowStatus(selectedCase.id, data);
      return true;
    } else if (prepared.typed_data) {
      const provider = (window as Window & { ethereum?: EthereumProvider }).ethereum;
      const signature = await signWorkflowApproval(provider, prepared.typed_data);
      const { data: workflow } = await submitCaseWorkflowApproval(
        selectedCase.id,
        signature,
        prepared.typed_data,
      );
      const { data: refreshed } = await getCaseWorkflowStatus(selectedCase.id);
      cacheWorkflowStatus(selectedCase.id, refreshed);
      return workflow.status === "CONFIRMED";
    } else {
      return false;
    }
  };

  const handleDecision = async (decision: "APPROVED" | "REJECTED") => {
    if (!selectedCase) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);

    let decisionRecorded = false;
    try {
      const res = await recordDecision(selectedCase.id, decision, decisionNotes);
      decisionRecorded = true;
      if (decision === "APPROVED" && selectedCase.case_type === "POST_DEATH_VERIFY" && selectedCase.will) {
        const confirmed = await signAndSubmitCaseWorkflowApproval();
        if (confirmed) {
          setSuccessMessage("Case decision recorded and blockchain case approval confirmed.");
        } else {
          setSuccessMessage(res.message || "Case decision recorded; blockchain approval is not yet confirmed.");
        }
      } else {
        setSuccessMessage(res.message || `Decision recorded as ${decision}.`);
      }
      setDecisionNotes("");
      await fetchCases();
    } catch (err: unknown) {
      const detail = err instanceof Error ? err.message : "Failed to record decision.";
      const msg = decisionRecorded
        ? `Case decision was recorded, but blockchain approval was not completed: ${detail}`
        : detail;
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleEvidenceReview = async (
    evidence: CaseEvidence,
  ) => {
    if (!selectedCase) return;
    const reason = evidenceReviewReasons[evidence.id] ?? "";
    const reviewStatus = evidenceReviewStatuses[evidence.id] ?? evidence.review_status;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);
    try {
      await reviewCaseEvidence(selectedCase.id, evidence.id, reviewStatus, reason);
      setSuccessMessage("Evidence review recorded.");
      await fetchCases();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Failed to review evidence.";
      setError(msg);
    } finally {
      setBusy(false);
    }
  };

  const handleBeneficiaryWillEntryReview = async (beneficiary: CaseBeneficiaryWillEntry, reviewStatus: "VERIFIED" | "WITHHELD") => {
    if (!selectedCase) return;
    setBusy(true);
    setError(null);
    try {
      await reviewCaseBeneficiaryWillEntry(selectedCase.id, beneficiary.beneficiary_id, reviewStatus);
      const { data } = await getCaseBeneficiaryWillEntries(selectedCase.id);
      setCaseBeneficiaries(data);
      setSuccessMessage(`Will entries for ${beneficiary.full_name || "beneficiary"} marked ${reviewStatus.toLowerCase()}.`);
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to update beneficiary will-entry review.");
    } finally {
      setBusy(false);
    }
  };

  const handleAuthorizeReleases = async () => {
    if (!selectedCase || selectedReleaseIds.length === 0) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);
    let completedIds: number[] = [];
    try {
      let pendingMessage = "";
      for (const beneficiaryId of selectedReleaseIds) {
        const { data: prepared } = await prepareBeneficiaryReleaseApprovals(
          selectedCase.id,
          [beneficiaryId],
        );
        const approval = prepared.releases[0]?.typed_data;
        if (!approval) {
          pendingMessage = "A release transaction is pending or already confirmed. Refresh status before authorizing another beneficiary.";
          break;
        }
        const provider = (window as Window & { ethereum?: EthereumProvider }).ethereum;
        const signature = await signWorkflowApproval(provider, approval);
        const { data: submitted } = await submitBeneficiaryReleaseApproval(
          selectedCase.id,
          beneficiaryId,
          signature,
          approval,
        );
        if (submitted.status !== "CONFIRMED") {
          pendingMessage = "Release submitted; blockchain confirmation is pending. Other releases were not submitted to avoid nonce conflicts.";
          break;
        }
        completedIds = [...completedIds, beneficiaryId];
      }
      if (completedIds.length > 0) {
        setSuccessMessage(
          pendingMessage
            ? `${completedIds.length} release${completedIds.length === 1 ? "" : "s"} confirmed. ${pendingMessage}`
            : `${completedIds.length} beneficiary release${completedIds.length === 1 ? "" : "s"} confirmed on chain.`,
        );
        setSelectedReleaseIds((current) => current.filter((id) => !completedIds.includes(id)));
      } else if (pendingMessage) {
        setSuccessMessage(pendingMessage);
      }
      const [releaseResponse, workflowResponse] = await Promise.all([
        getCaseBeneficiaryReleaseStatus(selectedCase.id),
        getCaseWorkflowStatus(selectedCase.id),
      ]);
      setReleaseStatuses(releaseResponse.data);
      cacheWorkflowStatus(selectedCase.id, workflowResponse.data);
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to authorize these releases.");
      if (completedIds.length > 0) {
        setSelectedReleaseIds((current) => current.filter((id) => !completedIds.includes(id)));
        try {
          const [releaseResponse, workflowResponse] = await Promise.all([
            getCaseBeneficiaryReleaseStatus(selectedCase.id),
            getCaseWorkflowStatus(selectedCase.id),
          ]);
          setReleaseStatuses(releaseResponse.data);
          cacheWorkflowStatus(selectedCase.id, workflowResponse.data);
        } catch {
          setError("Some releases were confirmed, but the latest workflow status could not be refreshed.");
        }
      }
    } finally {
      setBusy(false);
    }
  };

  const handleRevokeBeneficiaryRelease = async (beneficiaryId: number) => {
    if (!selectedCase) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);
    try {
      const { data: prepared } = await prepareBeneficiaryReleaseRevocation(selectedCase.id, beneficiaryId);
      if (!prepared.typed_data) {
        setSuccessMessage(
          prepared.status === "CONFIRMED"
            ? "Release revocation is confirmed on chain."
            : "Release revocation is already pending or unavailable.",
        );
        return;
      }
      const provider = (window as Window & { ethereum?: EthereumProvider }).ethereum;
      const signature = await signWorkflowApproval(provider, prepared.typed_data);
      const { data } = await submitBeneficiaryReleaseRevocation(
        selectedCase.id,
        beneficiaryId,
        signature,
        prepared.typed_data,
      );
      setSuccessMessage(
        data.status === "CONFIRMED"
          ? "Beneficiary release revoked on chain."
          : "Release revocation submitted; awaiting blockchain confirmation.",
      );
      const [workflowResponse, releaseResponse] = await Promise.all([
        getCaseWorkflowStatus(selectedCase.id),
        getCaseBeneficiaryReleaseStatus(selectedCase.id),
      ]);
      cacheWorkflowStatus(selectedCase.id, workflowResponse.data);
      setReleaseStatuses(releaseResponse.data);
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to revoke this beneficiary release.");
    } finally {
      setBusy(false);
    }
  };

  const handleEmergencyRevoke = async (workflowId: number) => {
    if (!selectedCase) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);
    try {
      const { data } = await emergencyRevokeBeneficiaryRelease(workflowId);
      setSuccessMessage(
        data.status === "CONFIRMED"
          ? `Emergency revocation confirmed on chain (${data.transaction_hash}).`
          : `Emergency revocation pending confirmation (${data.transaction_hash}).`,
      );
      const [workflowResponse, releaseResponse] = await Promise.all([
        getCaseWorkflowStatus(selectedCase.id),
        getCaseBeneficiaryReleaseStatus(selectedCase.id),
      ]);
      cacheWorkflowStatus(selectedCase.id, workflowResponse.data);
      setReleaseStatuses(releaseResponse.data);
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to emergency-revoke this release.");
    } finally {
      setBusy(false);
    }
  };

  const handleRetryBeneficiaryNotification = async (releaseId: number) => {
    if (!selectedCase) return;
    setBusy(true);
    setError(null);
    setSuccessMessage(null);
    try {
      await retryBeneficiaryReleaseNotification(releaseId);
      const { data } = await getCaseBeneficiaryReleaseStatus(selectedCase.id);
      setReleaseStatuses(data);
      setSuccessMessage("Beneficiary release notification queued for delivery.");
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to retry the beneficiary notification.");
    } finally {
      setBusy(false);
    }
  };

  const isLawyer = Boolean(
    user
    && selectedCase
    && selectedCase.assigned_lawyer_id === user.id
    && (
      selectedCase.submission_type !== "LEGAL_VERIFIER_INITIATED"
      || assignedWills.some((will) => will.id === selectedCase.will)
    ),
  );
  const isLawyerAccount = user?.role === "LAWYER_VERIFIER" || assignedWills.length > 0;
  const isCaseInitiator = Boolean(user && selectedCase?.initiator_id === user.id);
  const canAccessOCR = Boolean(
    isLawyer
    && selectedCase?.case_type === "POST_DEATH_VERIFY"
    && ["OPEN", "INFORMATION_REQUIRED", "UNDER_REVIEW", "APPROVED"].includes(selectedCase.status),
  );
  const ocrLoadKey = `${selectedCaseId ?? ""}:${ocrReloadVersion}`;
  const ocrLoading = canAccessOCR && ocrLoadedKey !== ocrLoadKey;
  const selectedCaseOCRRecords = ocrRecords.filter((record) => record.case_id === selectedCaseId);
  const hasActiveOCRJobs = selectedCaseOCRRecords.some((record) => isOCRJobActive(record.status));
  const finalizedAssignedWills = assignedWills.filter((will) => will.status === "FINALIZED");
  const approvedWillIds = new Set(
    cases
      .filter((caseItem) => caseItem.case_type === "POST_DEATH_VERIFY" && caseItem.status === "APPROVED")
      .map((caseItem) => caseItem.will),
  );
  const availableFinalizedWills = finalizedAssignedWills.filter((will) => !approvedWillIds.has(will.id));
  const activeCases = cases.filter((caseItem) => !["APPROVED", "REJECTED", "WITHDRAWN"].includes(caseItem.status));
  const completedCases = cases
    .filter((caseItem) => ["APPROVED", "REJECTED", "WITHDRAWN"].includes(caseItem.status))
    .sort((left, right) => Date.parse(right.updated_at) - Date.parse(left.updated_at))
    .filter((caseItem, index, items) => {
      if (caseItem.status !== "APPROVED") return true;
      return items.findIndex((candidate) =>
        candidate.status === "APPROVED" && candidate.will === caseItem.will
      ) === index;
    });
  const availableLawyerInvitations = lawyerInvitations.filter((invitation) => invitation.will === selectedCase?.will);
  const decisionEvidenceReadiness = getDecisionEvidenceReadiness(
    selectedCase?.evidence,
    selectedCase?.submission_type ?? "",
  );

  useEffect(() => {
    if (!canAccessOCR || !selectedCaseId) {
      return;
    }
    let active = true;
    getCaseOCRRecords(selectedCaseId)
      .then((records) => {
        if (active) setOcrRecords(records);
      })
      .catch((requestError: unknown) => {
        if (active) setError(requestError instanceof Error ? requestError.message : "Unable to load certificate OCR results.");
      })
      .finally(() => {
        if (active) setOcrLoadedKey(ocrLoadKey);
      });
    return () => {
      active = false;
    };
  }, [canAccessOCR, ocrLoadKey, selectedCaseId]);

  useEffect(() => {
    if (!canAccessOCR || !selectedCaseId || !hasActiveOCRJobs) return;
    let active = true;
    const timer = window.setInterval(() => {
      getCaseOCRRecords(selectedCaseId)
        .then((records) => {
          if (active) setOcrRecords(records);
        })
        .catch((requestError: unknown) => {
          if (active) setError(requestError instanceof Error ? requestError.message : "Unable to refresh certificate OCR status.");
        });
    }, 5000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [canAccessOCR, hasActiveOCRJobs, selectedCaseId]);

  useEffect(() => () => {
    if (previewUrl) window.URL.revokeObjectURL(previewUrl);
  }, [previewUrl]);

  return (
    <DashboardShell>
      <main className="verification-workspace space-y-6">
        <header className="verification-page-header">
          <div>
            <p className="verification-eyebrow">Post-Death Verification</p>
            <h1 className="verification-title">
            {isLawyerAccount ? "Verify Will" : "Verification Status"}
            </h1>
          </div>
          <p className="verification-header-description">
            {isLawyerAccount
              ? "Review the case, compare evidence, and record a legally controlled decision."
              : "Track the evidence and review stages of post-death verification."}
          </p>
        </header>

        {error && (
          <div role="alert" className="flex items-center gap-2 rounded-lg bg-rose-50 p-4 text-sm text-rose-800 dark:bg-rose-950/50 dark:text-rose-300">
            <AlertCircle className="h-5 w-5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {successMessage && (
          <div role="status" className="flex items-center gap-2 rounded-lg bg-blue-50 p-4 text-sm text-blue-800 dark:bg-emerald-950/50 dark:text-emerald-300">
            <CheckCircle2 className="h-5 w-5 shrink-0" />
            <span>{successMessage}</span>
          </div>
        )}

        {isLawyerAccount && (
          <div className="verification-start-card">
            <h2 className="text-lg font-semibold text-slate-900 dark:text-white">Start Post-Death Verification</h2>
            <p className="mt-1 text-sm text-slate-600 dark:text-slate-400">Choose a finalized will assigned to you. You must upload a death certificate before submitting the case for legal review.</p>
            {availableFinalizedWills.length === 0 ? (
              <p className="mt-4 rounded-lg border border-dashed border-slate-300 p-4 text-sm text-slate-500 dark:border-slate-700">
                No finalized wills require verification. Already approved wills remain in review history.
              </p>
            ) : (
              <form onSubmit={handleCreateCase} className="mt-4 flex flex-wrap items-end gap-3">
                <div className="min-w-[16rem] flex-1">
                  <label htmlFor="verification-will" className="block text-sm font-medium text-slate-700 dark:text-slate-300">Assigned will</label>
                  <select
                    id="verification-will"
                    value={selectedWillId}
                    onChange={(event) => setSelectedWillId(event.target.value)}
                    required
                    className="mt-1 block w-full rounded-md border border-slate-300 bg-white px-3 py-2 text-sm shadow-sm dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                  >
                    <option value="">Select a finalized will</option>
                    {availableFinalizedWills.map((will) => <option key={will.id} value={will.id}>{will.title} · {will.owner_display_name}</option>)}
                  </select>
                </div>
                <button type="submit" disabled={busy || !selectedWillId} className="inline-flex items-center gap-2 rounded-md bg-blue-600 px-4 py-2 text-sm font-medium text-white shadow hover:bg-blue-700 disabled:opacity-50">
                  <PlusCircle className="h-4 w-4" />
                  {busy ? "Starting..." : "Start Verification"}
                </button>
            </form>
            )}
          </div>
        )}

        {/* Case List & Detail Grid */}
        <div className="verification-layout">
          {/* List Column */}
          <aside className="verification-case-list">
            <div className="flex items-center justify-between pb-3">
              <h2 className="text-base font-semibold text-slate-900 dark:text-white">
                Verification Cases
              </h2>
              <button
                onClick={fetchCases}
                disabled={loading}
                aria-label="Refresh verification cases"
                title="Refresh verification cases"
                className="rounded border border-blue-200 bg-white p-1 text-blue-700 hover:bg-blue-50 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-200 dark:hover:bg-slate-800"
              >
                <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
              </button>
            </div>

            {loading ? (
              <p className="py-6 text-center text-sm text-slate-500">Loading cases...</p>
            ) : activeCases.length === 0 && completedCases.length === 0 ? (
              <p className="py-6 text-center text-sm text-slate-500">
                {isLawyerAccount ? "No verification cases found. Start one for an assigned finalized will above." : "No verification cases found. Your assigned lawyer will start post-death verification when needed."}
              </p>
            ) : (
              <div className="space-y-4">
                {activeCases.length > 0 && (
                  <div>
                    <p className="mb-2 text-[11px] font-bold uppercase tracking-wide text-slate-500">Active cases</p>
                    <ul className="space-y-2">
                      {activeCases.map((c) => (
                        <li key={c.id}>
                          <button
                            type="button"
                            onClick={() => selectCase(c)}
                            aria-current={selectedCase?.id === c.id ? "true" : undefined}
                            className={`w-full rounded-lg p-3 text-left transition ${
                              selectedCase?.id === c.id
                                ? "bg-blue-50 border border-blue-200 dark:bg-blue-950/40 dark:border-blue-900"
                                : "bg-white border border-transparent hover:bg-slate-50 dark:bg-slate-900 dark:hover:bg-slate-800/60"
                            }`}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-sm font-medium text-slate-900 dark:text-white">Case #{c.id}</span>
                              <span className={`rounded px-2 py-0.5 text-xs font-medium ${STATUS_BADGE_CLASSES[c.status]}`}>{c.status.replaceAll("_", " ")}</span>
                            </div>
                            <div className="mt-1 text-xs text-slate-500">{c.will_title || `Will #${c.will || "N/A"}`}</div>
                          </button>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {completedCases.length > 0 && (
                  <div className="border-t border-slate-200 pt-3 dark:border-slate-800">
                    <p className="mb-2 text-[11px] font-bold uppercase tracking-wide text-slate-500">Completed history</p>
                    <ul className="space-y-2">
                      {completedCases.map((c) => (
                        <li key={c.id}>
                          <button
                            type="button"
                            onClick={() => selectCase(c)}
                            aria-current={selectedCase?.id === c.id ? "true" : undefined}
                            className={`w-full rounded-lg border p-3 text-left transition ${
                              selectedCase?.id === c.id
                                ? "border-slate-400 bg-slate-50 dark:border-slate-600 dark:bg-slate-800"
                                : "border-transparent bg-white hover:bg-slate-50 dark:bg-slate-900 dark:hover:bg-slate-800/60"
                            }`}
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-sm font-medium text-slate-900 dark:text-white">Case #{c.id}</span>
                              <span className={`rounded px-2 py-0.5 text-xs font-medium ${STATUS_BADGE_CLASSES[c.status]}`}>{c.status.replaceAll("_", " ")}</span>
                            </div>
                            <div className="mt-1 text-xs text-slate-500">{c.will_title || `Will #${c.will || "N/A"}`}</div>
                          </button>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </aside>

          {/* Details Column */}
          <section className="verification-detail">
            {selectedCase ? (
              <div className="space-y-6">
                <div className="verification-case-heading">
                  <div>
                    <h2 className="text-xl font-bold text-slate-900 dark:text-white">
                      Case #{selectedCase.id}: {selectedCase.case_type}
                    </h2>
                    <p className="mt-1 text-xs text-slate-500">
                      {selectedCase.will_title || `Will #${selectedCase.will || "None"}`} · Owner: {selectedCase.will_owner_display_name || "Not linked"} · Created {new Date(selectedCase.created_at).toLocaleString()}
                    </p>
                  </div>
                  <span
                    className={`rounded-md px-3 py-1 text-sm font-semibold ${
                      STATUS_BADGE_CLASSES[selectedCase.status]
                    }`}
                  >
                    {selectedCase.status.replace("_", " ")}
                  </span>
                </div>

                <ol className="verification-progress" aria-label="Verification workflow progress">
                  {VERIFICATION_STEPS.map((step, index) => {
                    const stepNumber = index + 1;
                    const currentStep = getVerificationStep(selectedCase.status);
                    const state = stepNumber < currentStep ? "complete" : stepNumber === currentStep ? "current" : "pending";
                    return (
                      <li key={step} className={`verification-progress-step ${state}`} aria-current={state === "current" ? "step" : undefined}>
                        <span className="verification-progress-marker">
                          {state === "complete" ? <CheckCircle2 aria-hidden="true" /> : stepNumber}
                        </span>
                        <span>
                          <strong>{step}</strong>
                          <small>{state === "complete" ? "Completed" : state === "current" ? "Current stage" : "Upcoming"}</small>
                        </span>
                      </li>
                    );
                  })}
                </ol>

                {/* Assigned Verifier Information (OD-5 Privacy: display name and assigned_at only) */}
                <div className="rounded-lg bg-slate-50 p-4 dark:bg-slate-800/50">
                  <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
                    Assigned Legal Verifier
                  </h3>
                  {selectedCase.assigned_lawyer_display ? (
                    <div className="mt-2 text-sm text-slate-600 dark:text-slate-300">
                      <p className="font-medium text-slate-900 dark:text-white">
                        {selectedCase.assigned_lawyer_display.display_name}
                      </p>
                      <p className="text-xs text-slate-500">
                        Assigned on:{" "}
                        {selectedCase.assigned_lawyer_display.assigned_at
                          ? new Date(selectedCase.assigned_lawyer_display.assigned_at).toLocaleString()
                          : "Pending"}
                      </p>
                    </div>
                  ) : (
                    <p className="mt-1 text-xs text-slate-500">
                      No legal verifier has been assigned to this case yet.
                    </p>
                  )}
                  {selectedCase.initiator_id === user?.id && selectedCase.will && !selectedCase.assigned_lawyer_id && (
                    <div className="mt-4 border-t border-slate-200 pt-4 dark:border-slate-700">
                      <label className="block text-xs font-medium text-slate-700 dark:text-slate-300" htmlFor="invited-lawyer">Assign an accepted legal verifier invited to this will</label>
                      {availableLawyerInvitations.length === 0 ? (
                        <p className="mt-2 text-xs text-slate-500">No accepted lawyer invitation exists for this will yet.</p>
                      ) : (
                        <div className="mt-2 flex flex-wrap gap-2">
                          <select id="invited-lawyer" value={selectedInvitationId} onChange={(event) => setSelectedInvitationId(event.target.value)} className="min-w-0 flex-1 rounded-md border border-slate-300 bg-white px-3 py-2 text-sm dark:border-slate-700 dark:bg-slate-800 dark:text-white">
                            <option value="">Select an invited lawyer</option>
                            {availableLawyerInvitations.map((invitation) => <option key={invitation.id} value={invitation.id}>{invitation.first_name || invitation.email} · {invitation.status}</option>)}
                          </select>
                          <button type="button" onClick={handleAssignInvitedLawyer} disabled={busy || !selectedInvitationId} className="rounded-md bg-blue-600 px-3 py-2 text-sm font-medium text-white disabled:opacity-50">
                            {busy ? "Assigning..." : "Assign"}
                          </button>
                        </div>
                      )}
                    </div>
                  )}
                </div>

                {/* Claimed Executor Basis */}
                {selectedCase.submission_type === "CLAIMED_EXECUTOR" && (
                  <div className="rounded-lg border border-amber-200 bg-amber-50/50 p-4 dark:border-amber-900 dark:bg-amber-950/20">
                    <h3 className="text-sm font-semibold text-amber-900 dark:text-amber-200">
                      Claimed Executor Basis
                    </h3>
                    <p className="mt-1 text-sm text-amber-800 dark:text-amber-300">
                      {selectedCase.claimed_executor_basis || "No basis provided."}
                    </p>
                  </div>
                )}

                {isLawyer && selectedCase.case_type === "POST_DEATH_VERIFY" && ["UNDER_REVIEW", "APPROVED"].includes(selectedCase.status) && (
                  <section aria-label="Review beneficiary entries in the will" className="border-y border-slate-200 py-5 dark:border-slate-800">
                    <h3 className="text-base font-semibold text-slate-900 dark:text-white">Review will entries for beneficiaries</h3>
                    <p className="mt-1 text-xs leading-5 text-slate-500">The will is the only source of gift details. Entries are matched to beneficiary records by exact full name; ambiguous or unmatched entries cannot be released. Verification alone does not notify beneficiaries.</p>
                    {beneficiaryCaseId !== selectedCase.id ? (
                      <p className="mt-4 text-sm text-slate-500">Loading named beneficiary entries...</p>
                    ) : caseBeneficiaries.length === 0 ? (
                      <p className="mt-4 text-sm text-slate-500">No active beneficiary relationships are available for this will.</p>
                    ) : (
                      <ul className="mt-4 divide-y divide-slate-200 dark:divide-slate-800">
                        {caseBeneficiaries.map((beneficiary) => (
                          <li key={beneficiary.beneficiary_id} className="py-4">
                            <div className="flex flex-wrap items-start justify-between gap-3">
                              <div>
                                <p className="text-sm font-semibold text-slate-900 dark:text-white">{beneficiary.full_name || "Beneficiary name missing"}</p>
                                <p className="mt-1 text-xs text-slate-500">{beneficiary.recipient_email} · {beneficiary.relationship_type} · Review: {beneficiary.review_status}</p>
                              </div>
                              {beneficiary.eligible ? (
                                <div className="flex gap-2">
                                  <button type="button" disabled={busy || beneficiary.review_status === "VERIFIED"} onClick={() => handleBeneficiaryWillEntryReview(beneficiary, "VERIFIED")} className="border border-blue-700 px-3 py-2 text-xs font-semibold text-blue-800 hover:bg-blue-50 disabled:opacity-50 dark:border-blue-700 dark:text-blue-300 dark:hover:bg-blue-950/30">Verify will entries</button>
                                  <button type="button" disabled={busy || beneficiary.review_status === "WITHHELD"} onClick={() => handleBeneficiaryWillEntryReview(beneficiary, "WITHHELD")} className="border border-slate-400 px-3 py-2 text-xs font-semibold text-slate-700 hover:bg-slate-50 disabled:opacity-50 dark:border-slate-700 dark:text-slate-300 dark:hover:bg-slate-900">Withhold</button>
                                </div>
                              ) : (
                                <p className="max-w-md text-xs font-medium text-amber-800 dark:text-amber-300">{beneficiary.reason}</p>
                              )}
                            </div>
                            {beneficiary.beneficiary_entries.length > 0 && (
                              <div className="mt-3 rounded-lg bg-slate-50 p-3 dark:bg-slate-900/50">
                                <p className="text-xs font-semibold uppercase tracking-wide text-slate-500">Named in the will</p>
                                {beneficiary.beneficiary_entries.map((entry, index) => (
                                  <p key={`${beneficiary.beneficiary_id}-entry-${index}`} className="mt-1 text-sm text-slate-700 dark:text-slate-300">
                                    {[entry.full_name, entry.relationship, entry.notes].filter(Boolean).join(" · ")}
                                  </p>
                                ))}
                              </div>
                            )}
                            <div className="mt-3 space-y-2">
                              {beneficiary.gifts.map((gift, index) => (
                                <div key={`${beneficiary.beneficiary_id}-gift-${index}`} className="rounded-lg border border-slate-200 p-3 dark:border-slate-800">
                                  <p className="text-sm font-medium text-slate-800 dark:text-slate-200">{gift.description || "Gift description missing"}</p>
                                  {gift.conditions && <p className="mt-1 text-xs text-slate-500">Conditions: {gift.conditions}</p>}
                                </div>
                              ))}
                            </div>
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>
                )}

                {isLawyer && selectedCase.case_type === "POST_DEATH_VERIFY" && selectedCase.status === "APPROVED" && (
                  <section aria-label="Authorize beneficiary will-content releases" className="border-y border-blue-200 py-5 dark:border-blue-900">
                    <h3 className="text-base font-semibold text-slate-900 dark:text-white">Authorize private will-entry access</h3>
                    <p className="mt-1 text-xs leading-5 text-slate-500">Select beneficiaries whose will entries you verified. The case must be approved and every accepted witness must confirm. This sends a secure account-access notice; beneficiaries can view only their own matched entries after identity checks.</p>
                    <ul className="mt-3 divide-y divide-slate-200 dark:divide-slate-800">
                      {caseBeneficiaries.filter((beneficiary) => beneficiaryCaseId === selectedCase.id && beneficiary.eligible && beneficiary.review_status === "VERIFIED").map((beneficiary) => {
                        const releaseStatus = releaseStatuses.find((item) => item.beneficiary_id === beneficiary.beneficiary_id);
                            const chainRelease = workflowStatus?.releases.find((item) => item.beneficiary_id === beneficiary.beneficiary_id);
                        return (
                          <li key={beneficiary.beneficiary_id} className="flex flex-wrap items-center gap-3 py-3">
                            <input
                              type="checkbox"
                              aria-label={`Select will entries for ${beneficiary.full_name || "beneficiary"}`}
                              checked={selectedReleaseIds.includes(beneficiary.beneficiary_id)}
                              disabled={Boolean(beneficiary.release_id)}
                              onChange={(event) => setSelectedReleaseIds((current) => event.target.checked ? [...current, beneficiary.beneficiary_id] : current.filter((id) => id !== beneficiary.beneficiary_id))}
                              className="h-4 w-4 accent-blue-700 dark:accent-emerald-700"
                            />
                            <span className="min-w-0 flex-1 text-sm text-slate-700 dark:text-slate-300">
                              <strong>{beneficiary.full_name || "Named beneficiary"}</strong> · {beneficiary.gifts.map((gift) => gift.description).filter(Boolean).join("; ")}
                            </span>
                            {releaseStatus && (
                              <span className="flex flex-wrap items-center gap-2 text-xs">
                                <span className="rounded-full bg-slate-100 px-2 py-1 font-semibold text-slate-700 dark:bg-slate-800 dark:text-slate-300">
                                  Notice: {releaseStatus.notification_status ?? "Not queued"}
                                </span>
                                {releaseStatus.notification_status === "FAILED" && (
                                  <button
                                    type="button"
                                    onClick={() => void handleRetryBeneficiaryNotification(releaseStatus.release_id)}
                                    disabled={busy}
                                    className="rounded border border-rose-300 px-2 py-1 font-semibold text-rose-700 disabled:opacity-50 dark:border-rose-800 dark:text-rose-300"
                                  >
                                    Retry notice
                                  </button>
                                )}
                              </span>
                            )}
                            {releaseStatus?.status === "AUTHORIZED" && (
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => void handleRevokeBeneficiaryRelease(beneficiary.beneficiary_id)}
                                className="rounded border border-rose-300 px-2 py-1 text-xs font-semibold text-rose-700 disabled:opacity-50 dark:border-rose-800 dark:text-rose-300"
                              >
                                Revoke release
                              </button>
                            )}
                            {chainRelease && (
                              <span className="text-xs font-medium text-slate-500">
                                Chain: {chainRelease.status.replaceAll("_", " ")}
                                {chainRelease.confirmations ? ` · ${chainRelease.confirmations} confirmation(s)` : ""}
                              </span>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                    {caseBeneficiaries.filter((beneficiary) => beneficiaryCaseId === selectedCase.id && beneficiary.eligible && beneficiary.review_status === "VERIFIED" && !beneficiary.release_id).length === 0 && <p className="mt-3 text-sm text-slate-500">No verified will entries are ready for authorization.</p>}
                    {(selectedCase.witness_confirmation_summary.assigned === 0 || selectedCase.witness_confirmation_summary.pending > 0 || selectedCase.witness_confirmation_summary.disputed > 0) && (
                      <p className="mt-3 text-sm font-medium text-amber-800 dark:text-amber-300">Release is blocked until at least one accepted witness is assigned and every accepted witness has confirmed.</p>
                    )}
                    <button
                      type="button"
                      onClick={handleAuthorizeReleases}
                      disabled={busy || selectedReleaseIds.length === 0 || selectedCase.witness_confirmation_summary.assigned === 0 || selectedCase.witness_confirmation_summary.pending > 0 || selectedCase.witness_confirmation_summary.disputed > 0}
                      className="mt-4 inline-flex items-center gap-2 bg-blue-700 px-4 py-2.5 text-sm font-semibold text-white hover:bg-blue-800 disabled:opacity-50 dark:bg-blue-800 dark:hover:bg-blue-900"
                    >
                      {busy ? "Authorizing..." : `Authorize ${selectedReleaseIds.length || "selected"} release${selectedReleaseIds.length === 1 ? "" : "s"}`}
                    </button>
                  </section>
                )}

                {/* Notes and Request Info */}
                {selectedCase.information_request_notes && (
                  <div className="rounded-lg border border-purple-200 bg-purple-50 p-4 dark:border-purple-900 dark:bg-purple-950/30">
                    <h3 className="text-sm font-semibold text-purple-900 dark:text-purple-200">
                      Information Requested by Verifier
                    </h3>
                    <p className="mt-1 text-sm text-purple-800 dark:text-purple-300">
                      {selectedCase.information_request_notes}
                    </p>
                  </div>
                )}

                {selectedCase.decision_notes && (
                  <div className="rounded-lg bg-slate-50 p-4 dark:bg-slate-800/40">
                    <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
                      Verifier Decision Notes
                    </h3>
                    <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">
                      {selectedCase.decision_notes}
                    </p>
                  </div>
                )}

                {isLawyer && selectedCase.case_type === "POST_DEATH_VERIFY" && selectedCase.status === "APPROVED" && (
                  <section aria-label="Witness confirmation status" className="rounded-lg border border-amber-200 bg-amber-50/60 p-4 dark:border-amber-900 dark:bg-amber-950/20">
                    <h3 className="text-sm font-semibold text-slate-900 dark:text-white">Required witness confirmations</h3>
                    <p className="mt-1 text-xs leading-5 text-slate-600 dark:text-slate-300">
                      At least one accepted witness must be assigned, and every accepted witness for this will must confirm before any beneficiary will entries can be released.
                    </p>
                    {selectedCase.witness_confirmation_summary.assigned === 0 ? (
                      <p className="mt-3 text-sm font-medium text-rose-800 dark:text-rose-300">No active accepted witness assignments are available for this will.</p>
                    ) : witnessCaseId !== selectedCase.id ? (
                      <p className="mt-3 text-sm text-slate-500">Loading witness responses...</p>
                    ) : (
                      <ul className="mt-3 divide-y divide-amber-200 dark:divide-amber-900">
                        {witnessConfirmations.map((confirmation) => (
                          <li key={confirmation.id} className="py-3">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <span className="text-sm font-medium text-slate-800 dark:text-slate-200">{confirmation.witness_name}</span>
                              <span className={`rounded-full px-2.5 py-1 text-xs font-semibold ${confirmation.status === "CONFIRMED" ? "bg-blue-100 text-blue-800 dark:bg-emerald-100 dark:text-emerald-800" : confirmation.status === "DISPUTED" ? "bg-rose-100 text-rose-800" : "bg-amber-100 text-amber-800"}`}>{confirmation.status}</span>
                            </div>
                            {confirmation.statement && <p className="mt-2 whitespace-pre-wrap text-xs text-slate-600 dark:text-slate-300">{confirmation.statement}</p>}
                            {confirmation.responded_at && <p className="mt-1 text-xs text-slate-500">Responded {new Date(confirmation.responded_at).toLocaleString()}</p>}
                          </li>
                        ))}
                        {witnessConfirmations.length === 0 && <li className="py-3 text-sm text-slate-500">Witness requests have not been created for this case.</li>}
                      </ul>
                    )}
                  </section>
                )}

                {selectedCase.case_type === "POST_DEATH_VERIFY" && selectedCase.status === "APPROVED" && (
                  <section aria-label="Blockchain workflow status" className="rounded-lg border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <div>
                        <h3 className="text-sm font-semibold text-slate-900 dark:text-white">Blockchain workflow</h3>
                        <p className="mt-1 text-xs text-slate-600 dark:text-slate-400">
                          Case approval: {workflowStatus?.status.replaceAll("_", " ") ?? "Status unavailable"}.
                          {workflowStatus?.transaction_hash ? ` ${workflowStatus.confirmations} confirmation(s).` : ""}
                        </p>
                      </div>
                      {isLawyer && workflowStatus?.status !== "CONFIRMED" && workflowStatus?.status !== "PENDING" && (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => {
                            setBusy(true);
                            void signAndSubmitCaseWorkflowApproval()
                              .then((confirmed) => setSuccessMessage(
                                confirmed
                                  ? "Blockchain case approval confirmed."
                                  : "Blockchain case approval is awaiting confirmation.",
                              ))
                              .catch((requestError: unknown) => setError(requestError instanceof Error ? requestError.message : "Unable to submit blockchain case approval."))
                              .finally(() => setBusy(false));
                          }}
                          className="rounded border border-blue-700 px-3 py-2 text-xs font-semibold text-blue-800 disabled:opacity-50 dark:border-emerald-700 dark:text-emerald-300"
                        >
                          Sign case approval
                        </button>
                      )}
                    </div>
                    {workflowStatus && (
                      <ul className="mt-3 space-y-2 border-t border-slate-200 pt-3 text-xs dark:border-slate-800">
                        {workflowStatus.witnesses.map((witness) => (
                          <li key={witness.confirmation_id} className="flex flex-wrap justify-between gap-2">
                            <span>Witness confirmation #{witness.confirmation_id}: {witness.status}</span>
                            <span>Chain: {witness.blockchain_status.replaceAll("_", " ")}</span>
                          </li>
                        ))}
                        {workflowStatus.releases.map((release) => (
                          <li key={release.workflow_id} className="flex flex-wrap items-center justify-between gap-2">
                            <span>Beneficiary release #{release.beneficiary_id}: {release.status.replaceAll("_", " ")}</span>
                            {user?.role === "ADMINISTRATOR" && release.status === "CONFIRMED" && (
                              <button
                                type="button"
                                disabled={busy}
                                onClick={() => void handleEmergencyRevoke(release.workflow_id)}
                                className="rounded border border-rose-300 px-2 py-1 font-semibold text-rose-700 disabled:opacity-50 dark:border-rose-800 dark:text-rose-300"
                              >
                                Emergency revoke
                              </button>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>
                )}

                {/* Evidence Files (OD-3) */}
                <div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
                      Supporting Evidence ({selectedCase.evidence.length})
                    </h3>
                    {canAccessOCR && (
                      <button
                        type="button"
                        onClick={() => setOcrReloadVersion((version) => version + 1)}
                        disabled={ocrLoading}
                        className="inline-flex items-center gap-1.5 rounded border border-slate-300 px-2.5 py-1.5 text-xs font-medium text-slate-700 disabled:opacity-50 dark:border-slate-700 dark:text-slate-200"
                      >
                        <RefreshCw className={`h-3.5 w-3.5 ${ocrLoading ? "animate-spin motion-reduce:animate-none" : ""}`} />
                        {ocrLoading ? "Refreshing..." : "Refresh OCR"}
                      </button>
                    )}
                  </div>
                  {selectedCase.evidence.length === 0 ? (
                    <p className="mt-1 text-xs text-slate-500">No evidence uploaded yet.</p>
                  ) : (
                    <ul className="mt-2 divide-y divide-slate-100 rounded-md border border-slate-200 dark:divide-slate-800 dark:border-slate-800">
                      {selectedCase.evidence.map((ev) => {
                        const reviewStatus = evidenceReviewStatuses[ev.id] ?? ev.review_status;
                        const reviewReason = evidenceReviewReasons[ev.id] ?? ev.review_reason;
                        const reasonRequired = reviewStatus === "REJECTED" || reviewStatus === "ADDITIONAL_INFORMATION_REQUIRED";
                        const ocrRecord = ocrRecords.find((record) => record.evidence_id === ev.id);
                        return (
                        <li key={ev.id} className="verification-evidence-item">
                          <div className="min-w-0">
                            <span className="font-medium text-slate-900 dark:text-white">
                              {ev.original_filename}
                            </span>
                            <span className="ml-2 rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-600 dark:bg-slate-800 dark:text-slate-300">
                              {ev.evidence_type}
                            </span>
                            <span className="ml-2 rounded bg-slate-100 px-2 py-0.5 text-xs text-slate-700 dark:bg-slate-800 dark:text-slate-300">{ev.review_status.replaceAll("_", " ")}</span>
                            {ev.description && (
                              <p className="text-xs text-slate-500">{ev.description}</p>
                            )}
                            <p className="mt-1 text-xs text-slate-500">Uploaded by {ev.uploaded_by_name || "Authorized user"} · {new Date(ev.created_at).toLocaleString()}</p>
                            {ev.review_reason && <p className="mt-2 text-xs text-rose-700 dark:text-rose-300">Review note: {ev.review_reason}</p>}
                            {canAccessOCR && ev.evidence_type === "DEATH_CERTIFICATE" && (
                              <section aria-label={`OCR analysis for ${ev.original_filename}`} className="verification-ocr-panel">
                                <div className="flex flex-wrap items-center gap-2">
                                  <span className="text-xs font-semibold text-indigo-950 dark:text-indigo-100">Advisory OCR</span>
                                  {ocrRecord && (
                                    <span className={`rounded-full px-2 py-0.5 text-[10px] font-semibold ${OCR_STATUS_CLASSES[ocrRecord.status]}`}>
                                      {ocrRecord.status.replaceAll("_", " ")}
                                    </span>
                                  )}
                                  {ocrLoading && <span className="text-xs text-slate-500">Loading OCR status...</span>}
                                </div>
                                {!ocrLoading && !ocrRecord && (
                                  <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                                    <p className="text-xs leading-5 text-slate-600 dark:text-slate-300">
                                      No OCR job is recorded for this certificate yet.
                                    </p>
                                    <button
                                      type="button"
                                      onClick={() => void handleQueueOCR(ev)}
                                      disabled={ocrBusyEvidenceId === ev.id}
                                      className="inline-flex items-center gap-1.5 rounded bg-indigo-700 px-2.5 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
                                    >
                                      {ocrBusyEvidenceId === ev.id ? <Loader2 className="h-3.5 w-3.5 animate-spin motion-reduce:animate-none" /> : <RefreshCw className="h-3.5 w-3.5" />}
                                      Queue OCR
                                    </button>
                                  </div>
                                )}
                                {ocrRecord?.status === "PENDING" && (
                                  <p className="mt-2 text-xs leading-5 text-slate-600 dark:text-slate-300">
                                    Queued and waiting for the backend OCR worker. This page does not start the worker or estimate progress.
                                  </p>
                                )}
                                {ocrRecord?.status === "PROCESSING" && (
                                  <p className="mt-2 text-xs leading-5 text-slate-600 dark:text-slate-300">
                                    The backend worker is processing this certificate. Status refreshes every five seconds; no percentage is estimated.
                                  </p>
                                )}
                                {ocrRecord?.status === "FAILED" && (
                                  <div className="mt-2 rounded-md border border-rose-200 bg-rose-50 p-2.5 text-xs text-rose-800 dark:border-rose-900 dark:bg-rose-950/30 dark:text-rose-200">
                                    <p>{ocrRecord.error_message || "The OCR worker could not process this certificate."}</p>
                                    {ocrRecord.is_retryable && (
                                      <button
                                        type="button"
                                        onClick={() => void handleQueueOCR(ev, true)}
                                        disabled={ocrBusyEvidenceId === ev.id}
                                        className="mt-2 inline-flex items-center gap-1.5 rounded bg-rose-700 px-2.5 py-1.5 font-semibold text-white disabled:opacity-50"
                                      >
                                        {ocrBusyEvidenceId === ev.id ? <Loader2 className="h-3.5 w-3.5 animate-spin motion-reduce:animate-none" /> : <RotateCcw className="h-3.5 w-3.5" />}
                                        Retry OCR
                                      </button>
                                    )}
                                  </div>
                                )}
                                {ocrRecord?.status === "COMPLETED" && (
                                  <div className="mt-2">
                                    <div className="flex flex-wrap items-center justify-between gap-2">
                                      <p className="text-xs text-slate-600 dark:text-slate-300">
                                        {ocrRecord.attempt_count} attempt{ocrRecord.attempt_count === 1 ? "" : "s"}
                                        {ocrRecord.attempts.at(-1)?.duration_seconds != null
                                          ? ` · latest attempt ${ocrRecord.attempts.at(-1)?.duration_seconds} seconds`
                                          : ""}
                                      </p>
                                      <button
                                        type="button"
                                        onClick={() => void handlePreviewEvidence(ev)}
                                        disabled={previewBusyEvidenceId === ev.id}
                                        className="inline-flex items-center gap-1.5 rounded border border-indigo-300 bg-white px-2.5 py-1.5 text-xs font-semibold text-indigo-800 disabled:opacity-50 dark:border-indigo-800 dark:bg-slate-900 dark:text-indigo-200"
                                      >
                                        {previewBusyEvidenceId === ev.id ? <Loader2 className="h-3.5 w-3.5 animate-spin motion-reduce:animate-none" /> : <Eye className="h-3.5 w-3.5" />}
                                        {previewEvidenceId === ev.id ? "Preview open" : "Preview certificate"}
                                      </button>
                                    </div>
                                    <OCRExtractedFields record={ocrRecord} />
                                    <p className="mt-3 border-t border-indigo-200 pt-2 text-xs leading-5 text-slate-600 dark:border-indigo-900 dark:text-slate-300">
                                      {ocrRecord.advisory_notice}
                                    </p>
                                  </div>
                                )}
                                <p className="mt-2 text-[11px] leading-4 text-slate-500">
                                  OCR suggestions assist your review only; they do not determine document sufficiency, case approval or rejection, will release, or beneficiary authorization.
                                </p>
                              </section>
                            )}
                          </div>
                          <div className="flex shrink-0 flex-wrap items-center gap-2">
                            {isLawyer && selectedCase.status === "UNDER_REVIEW" && (
                              <div className="flex min-w-[220px] flex-col gap-2">
                                <select
                                  aria-label={`Review status for ${ev.original_filename}`}
                                  value={reviewStatus}
                                  onChange={(event) => setEvidenceReviewStatuses((current) => ({ ...current, [ev.id]: event.target.value as CaseEvidence["review_status"] }))}
                                  className="rounded border border-slate-300 bg-white px-2 py-1.5 text-xs dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                                >
                                  <option value="PENDING">Pending</option>
                                  <option value="ACCEPTED">Accepted</option>
                                  <option value="REJECTED">Rejected</option>
                                  <option value="ADDITIONAL_INFORMATION_REQUIRED">Additional information required</option>
                                </select>
                                {reasonRequired && (
                                  <textarea
                                    aria-label={`Reason for ${ev.original_filename}`}
                                    value={reviewReason}
                                    onChange={(event) => setEvidenceReviewReasons((current) => ({ ...current, [ev.id]: event.target.value }))}
                                    placeholder="Explain the rejection or additional information required"
                                    rows={2}
                                    className="rounded border border-slate-300 bg-white p-2 text-xs dark:border-slate-700 dark:bg-slate-900 dark:text-white"
                                  />
                                )}
                                <button
                                  type="button"
                                  onClick={() => void handleEvidenceReview(ev)}
                                  disabled={busy || (reasonRequired && !reviewReason.trim())}
                                  className="rounded bg-blue-700 px-2.5 py-1.5 text-xs font-semibold text-white disabled:opacity-50 dark:bg-emerald-700"
                                >
                                  Record document review
                                </button>
                              </div>
                            )}
                            {canAccessOCR && ev.evidence_type === "DEATH_CERTIFICATE" && (
                              <button
                                type="button"
                                onClick={() => void handlePreviewEvidence(ev)}
                                disabled={previewBusyEvidenceId === ev.id}
                                aria-label={`Preview ${ev.original_filename}`}
                                className="inline-flex items-center gap-1 rounded border border-slate-300 px-2 py-1.5 text-xs text-slate-700 disabled:opacity-50 dark:border-slate-700 dark:text-slate-200"
                              >
                                {previewBusyEvidenceId === ev.id ? <Loader2 className="h-3.5 w-3.5 animate-spin motion-reduce:animate-none" /> : <Eye className="h-3.5 w-3.5" />}
                                Preview
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={() => handleDownloadEvidence(ev)}
                              aria-label={`Download ${ev.original_filename}`}
                              title={`Download ${ev.original_filename}`}
                              className="verification-download-button"
                            >
                              <Download className="h-4 w-4" />
                              <span>Download</span>
                            </button>
                          </div>
                        </li>
                      );})}
                    </ul>
                  )}
                  {canAccessOCR && previewError && (
                    <p role="alert" className="mt-3 rounded-md border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800 dark:border-rose-900 dark:bg-rose-950/30 dark:text-rose-200">
                      {previewError}
                    </p>
                  )}
                  {canAccessOCR && previewUrl && previewEvidenceId != null && (() => {
                    const previewEvidence = selectedCase.evidence.find((item) => item.id === previewEvidenceId);
                    if (!previewEvidence) return null;
                    return (
                      <section aria-label={`Private preview of ${previewEvidence.original_filename}`} className="mt-4 rounded-lg border border-slate-200 p-3 dark:border-slate-800">
                        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                          <h4 className="min-w-0 truncate text-sm font-semibold text-slate-900 dark:text-white">{previewEvidence.original_filename}</h4>
                          <button
                            type="button"
                            onClick={() => {
                              setPreviewUrl(null);
                              setPreviewEvidenceId(null);
                            }}
                            className="rounded border border-slate-300 px-2.5 py-1.5 text-xs font-medium text-slate-700 dark:border-slate-700 dark:text-slate-200"
                          >
                            Close preview
                          </button>
                        </div>
                        {previewEvidence.media_type === "application/pdf" ? (
                          <iframe
                            src={previewUrl}
                            title={`Private PDF preview: ${previewEvidence.original_filename}`}
                            className="h-[65vh] min-h-96 w-full rounded border border-slate-200 dark:border-slate-800"
                          />
                        ) : previewEvidence.media_type === "image/jpeg" || previewEvidence.media_type === "image/png" ? (
                          <Image
                            src={previewUrl}
                            alt={`Private preview of ${previewEvidence.original_filename}`}
                            width={1200}
                            height={1600}
                            unoptimized
                            className="mx-auto max-h-[65vh] max-w-full rounded object-contain"
                          />
                        ) : (
                          <p className="text-sm text-slate-600 dark:text-slate-300">Inline preview is unavailable for this file type.</p>
                        )}
                      </section>
                    );
                  })()}

                  {/* Upload Evidence Form (if case not terminal) */}
                  {(isLawyer || isCaseInitiator) && !["APPROVED", "REJECTED", "WITHDRAWN"].includes(selectedCase.status) && (
                    <form onSubmit={handleUploadEvidence} className="mt-4 rounded-lg border border-slate-200 p-4 dark:border-slate-800">
                      <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-500">
                        Upload Evidence File
                      </h4>
                      {selectedCase.submission_type === "LEGAL_VERIFIER_INITIATED" && (
                        <p className="mt-2 text-xs text-amber-700 dark:text-amber-300">A death certificate is required before you submit this case for legal review.</p>
                      )}
                      <div className="mt-3 grid gap-3 sm:grid-cols-2">
                        <div>
                          <label className="block text-xs font-medium text-slate-700 dark:text-slate-300">
                            Type
                          </label>
                          <select
                            value={evidenceType}
                            onChange={(e) => setEvidenceType(e.target.value as EvidenceType)}
                            className="mt-1 block w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-xs shadow-sm dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                          >
                            <option value="IDENTITY_DOCUMENT">Identity Document</option>
                            <option value="DEATH_CERTIFICATE">Death Certificate</option>
                            <option value="PROBATE_DOCUMENT">Probate Document</option>
                            <option value="RELATIONSHIP_PROOF">Relationship Proof</option>
                            <option value="OTHER">Other Evidence</option>
                          </select>
                        </div>
                        <div>
                          <label className="block text-xs font-medium text-slate-700 dark:text-slate-300">
                            Description
                          </label>
                          <input
                            type="text"
                            value={evidenceDescription}
                            onChange={(e) => setEvidenceDescription(e.target.value)}
                            placeholder="Brief description..."
                            className="mt-1 block w-full rounded-md border border-slate-300 px-2.5 py-1.5 text-xs shadow-sm dark:border-slate-700 dark:bg-slate-800 dark:text-white"
                          />
                        </div>
                        <div className="sm:col-span-2">
                          <input
                            type="file"
                            onChange={(e) => setEvidenceFile(e.target.files?.[0] || null)}
                            accept={evidenceType === "DEATH_CERTIFICATE" ? ".pdf,.jpg,.jpeg,.png,application/pdf,image/jpeg,image/png" : undefined}
                            required
                            className="block w-full text-xs text-slate-500 file:mr-2 file:rounded-md file:border-0 file:bg-slate-100 file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-slate-700 hover:file:bg-slate-200 dark:file:bg-slate-800 dark:file:text-slate-300"
                          />
                          {evidenceType === "DEATH_CERTIFICATE" && (
                            <p className="mt-2 text-xs leading-5 text-slate-500">
                              OCR-supported formats: PDF, JPEG, or PNG, up to 10 MB. Uploading a death certificate creates a queued OCR job; a backend worker must be running to process it.
                            </p>
                          )}
                        </div>
                        <div className="sm:col-span-2">
                          <button
                            type="submit"
                            disabled={busy || !evidenceFile}
                            className="inline-flex items-center gap-1.5 rounded-md bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
                          >
                            <Upload className="h-3.5 w-3.5" />
                            {busy ? "Uploading..." : "Upload File"}
                          </button>
                        </div>
                      </div>
                    </form>
                  )}
                </div>

                {/* Will Disclosure Section (OD-2: Pre-death only) */}
                {selectedCase.case_type === "PRE_DEATH_REVIEW" && (
                  <div className="rounded-lg border border-slate-200 p-4 dark:border-slate-800">
                    <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
                      Will Copy Disclosure Authorization
                    </h3>
                    <p className="mt-1 text-xs text-slate-500">
                      Disclosing a will copy allows your assigned legal verifier to inspect the document text. You may revoke disclosure at any time.
                    </p>

                    {selectedCase.disclosure_authorization?.is_active ? (
                      <div className="mt-3 flex items-center justify-between rounded-md bg-blue-50 p-3 text-xs text-blue-800 dark:bg-emerald-950/40 dark:text-emerald-300">
                        <div className="flex items-center gap-2">
                          <FileCheck className="h-4 w-4" />
                          <span>
                            Disclosure Active: {selectedCase.disclosure_authorization.original_filename}
                          </span>
                        </div>
                        <div className="flex items-center gap-2">
                          {isLawyer && (
                            <button
                              onClick={handleDownloadDisclosure}
                              className="rounded bg-blue-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-blue-700 dark:bg-emerald-600 dark:hover:bg-emerald-700"
                            >
                              Download Copy
                            </button>
                          )}
                          {!isLawyer && (
                            <button
                              onClick={handleRevokeDisclosure}
                              disabled={busy}
                              className="rounded bg-rose-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-rose-700 disabled:opacity-50"
                            >
                              Revoke Disclosure
                            </button>
                          )}
                        </div>
                      </div>
                    ) : (
                      <form onSubmit={handleAuthorizeDisclosure} className="mt-3 flex items-center gap-3">
                        <input
                          type="file"
                          onChange={(e) => setDisclosureFile(e.target.files?.[0] || null)}
                          required
                          className="block text-xs text-slate-500 file:mr-2 file:rounded-md file:border-0 file:bg-slate-100 file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-slate-700 hover:file:bg-slate-200 dark:file:bg-slate-800 dark:file:text-slate-300"
                        />
                        <button
                          type="submit"
                          disabled={busy || !disclosureFile}
                          className="rounded-md bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-700 disabled:opacity-50"
                        >
                          Authorize Disclosure
                        </button>
                      </form>
                    )}
                  </div>
                )}

                {/* Workflow Actions */}
                <div className="verification-actions">
                  <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
                    Workflow Actions
                  </h3>
                  {selectedCase.case_type === "POST_DEATH_VERIFY" && (
                    <div className="mt-2 rounded-md bg-slate-50 p-3 text-xs text-slate-600 dark:bg-slate-800/60 dark:text-slate-300">
                      Death report: {selectedCase.submitted_at ? `submitted ${new Date(selectedCase.submitted_at).toLocaleString()}` : "not submitted"} · Witnesses: {selectedCase.witness_confirmation_summary.confirmed}/{selectedCase.witness_confirmation_summary.assigned} confirmed
                    </div>
                  )}
                  <div className="mt-3 flex flex-wrap gap-2">
                    {/* Initiator Submit */}
                    {["OPEN", "PENDING_ELIGIBILITY"].includes(selectedCase.status) && isCaseInitiator && !selectedCase.submitted_at && (
                      <button
                        onClick={handleSubmitCase}
                        disabled={busy || (
                          selectedCase.submission_type === "LEGAL_VERIFIER_INITIATED"
                          && !selectedCase.evidence.some((evidence) => evidence.evidence_type === "DEATH_CERTIFICATE")
                        )}
                        className="inline-flex items-center gap-1.5 rounded-md bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 disabled:opacity-50"
                      >
                        <Send className="h-3.5 w-3.5" />
                        Submit Required Evidence
                      </button>
                    )}

                    {/* Resubmit when INFORMATION_REQUIRED */}
                    {selectedCase.status === "INFORMATION_REQUIRED" && isCaseInitiator && (
                      <button
                        onClick={handleResubmit}
                        disabled={busy}
                        className="inline-flex items-center gap-1.5 rounded-md bg-purple-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-purple-700 disabled:opacity-50"
                      >
                        <Send className="h-3.5 w-3.5" />
                        Resubmit Information
                      </button>
                    )}

                    {/* Lawyer Actions */}
                    {isLawyer && selectedCase.status === "PENDING_ELIGIBILITY" && (
                      <div className="w-full space-y-2 rounded-lg bg-slate-50 p-3 dark:bg-slate-800/60">
                        <input
                          type="text"
                          value={eligibilityNotes}
                          onChange={(e) => setEligibilityNotes(e.target.value)}
                          placeholder="Eligibility assessment notes..."
                          className="w-full rounded border border-slate-300 p-1.5 text-xs dark:border-slate-700 dark:bg-slate-900"
                        />
                        <div className="flex gap-2">
                          <button
                            onClick={() => handleAssessEligibility(true)}
                            disabled={busy}
                            className="rounded bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 dark:bg-emerald-600 dark:hover:bg-emerald-700"
                          >
                            Approve Executor Authority
                          </button>
                          <button
                            onClick={() => handleAssessEligibility(false)}
                            disabled={busy}
                            className="rounded bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-700"
                          >
                            Reject Executor Claim
                          </button>
                        </div>
                      </div>
                    )}

                    {isLawyer && selectedCase.status === "OPEN" && (
                      selectedCase.case_type === "POST_DEATH_VERIFY" && !selectedCase.submitted_at ? (
                        <p className="w-full text-xs text-amber-800 dark:text-amber-300">Legal review cannot begin until the initiator submits the death report and required supporting evidence.</p>
                      ) : (
                        <button
                          onClick={handleBeginReview}
                          disabled={busy}
                          className="rounded bg-indigo-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-indigo-700"
                        >
                          Begin Legal Review
                        </button>
                      )
                    )}

                    {isLawyer && ["OPEN", "UNDER_REVIEW"].includes(selectedCase.status) && (
                      <div className="w-full space-y-2 rounded-lg bg-slate-50 p-3 dark:bg-slate-800/60">
                        <label htmlFor="request-information-notes" className="block text-xs font-semibold text-slate-700 dark:text-slate-300">
                          Information requested
                        </label>
                        <textarea
                          id="request-information-notes"
                          value={requestNotes}
                          onChange={(e) => setRequestNotes(e.target.value)}
                          placeholder="Describe additional evidence required..."
                          className="w-full rounded border border-slate-300 p-1.5 text-xs dark:border-slate-700 dark:bg-slate-900"
                          rows={2}
                        />
                        <button
                          onClick={handleRequestInformation}
                          disabled={busy || !requestNotes.trim()}
                          className="rounded bg-purple-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-purple-700 disabled:opacity-50"
                        >
                          Request Information
                        </button>
                      </div>
                    )}

                    {isLawyer && selectedCase.status === "UNDER_REVIEW" && (
                      <div className="verification-decision-panel">
                        {!decisionEvidenceReadiness.canApprove && (
                          <div className="rounded-md border border-amber-200 bg-amber-50 p-3 text-xs leading-5 text-amber-900 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-200">
                            <p className="font-semibold">Approval prerequisites are not complete.</p>
                            {decisionEvidenceReadiness.unresolvedCount > 0 && (
                              <p>
                                {decisionEvidenceReadiness.unresolvedCount} submitted evidence item
                                {decisionEvidenceReadiness.unresolvedCount === 1 ? "" : "s"} still
                                {" "}needs review.
                              </p>
                            )}
                            {decisionEvidenceReadiness.missingRequiredTypes.length > 0 && (
                              <p>
                                Accepted evidence required: {decisionEvidenceReadiness.missingRequiredTypes
                                  .map((type) => type.replaceAll("_", " "))
                                  .join(", ")}.
                              </p>
                            )}
                          </div>
                        )}
                        <label htmlFor="formal-decision-notes" className="block text-xs font-semibold text-slate-700 dark:text-slate-300">
                          Formal decision findings
                        </label>
                        <textarea
                          id="formal-decision-notes"
                          value={decisionNotes}
                          onChange={(e) => setDecisionNotes(e.target.value)}
                          placeholder="Formal decision notes..."
                          className="w-full rounded border border-slate-300 p-1.5 text-xs dark:border-slate-700 dark:bg-slate-900"
                          rows={2}
                        />
                        <div className="flex gap-2">
                          <button
                            onClick={() => handleDecision("APPROVED")}
                            disabled={busy || !decisionNotes.trim() || !decisionEvidenceReadiness.canApprove}
                            className="rounded bg-blue-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-700 dark:bg-emerald-600 dark:hover:bg-emerald-700"
                          >
                            Approve Case
                          </button>
                          <button
                            onClick={() => handleDecision("REJECTED")}
                            disabled={busy || !decisionNotes.trim()}
                            className="rounded bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-700"
                          >
                            Reject Case
                          </button>
                        </div>
                      </div>
                    )}

                    {/* Withdraw (non-terminal) */}
                    {!["APPROVED", "REJECTED", "WITHDRAWN"].includes(selectedCase.status) && (
                      <button
                        onClick={handleWithdraw}
                        disabled={busy}
                        className="rounded border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50 dark:border-slate-700 dark:bg-slate-800 dark:text-slate-300"
                      >
                        Withdraw Case
                      </button>
                    )}
                  </div>
                </div>

                {/* Audit & Status History Timeline */}
                <div className="border-t border-slate-200 pt-4 dark:border-slate-800">
                  <h3 className="text-sm font-semibold text-slate-900 dark:text-white">
                    Review History (Append-Only)
                  </h3>
                  <div className="mt-3 flow-root">
                    <ul className="-mb-8">
                      {selectedCase.status_history.map((item, idx) => (
                        <li key={item.id}>
                          <div className="relative pb-8">
                            {idx !== selectedCase.status_history.length - 1 && (
                              <span
                                className="absolute left-4 top-4 -ml-px h-full w-0.5 bg-slate-200 dark:bg-slate-800"
                                aria-hidden="true"
                              />
                            )}
                            <div className="relative flex space-x-3">
                              <div>
                                <span className="flex h-8 w-8 items-center justify-center rounded-full bg-blue-100 text-blue-600 dark:bg-blue-950 dark:text-blue-400">
                                  <Clock className="h-4 w-4" />
                                </span>
                              </div>
                              <div className="flex min-w-0 flex-1 justify-between space-x-4 pt-1.5">
                                <div>
                                  <p className="text-xs text-slate-700 dark:text-slate-300">
                                    <span className="font-semibold text-slate-900 dark:text-white">
                                      {item.from_status ? `${item.from_status} → ` : "Initial state: "}
                                      {item.to_status}
                                    </span>{" "}
                                    {item.actor_role && `by ${item.actor_role}`}
                                  </p>
                                  {item.notes && (
                                    <p className="mt-0.5 text-xs text-slate-500">
                                      {item.notes}
                                    </p>
                                  )}
                                </div>
                                <div className="whitespace-nowrap text-right text-xs text-slate-400">
                                  {new Date(item.created_at).toLocaleTimeString([], {
                                    hour: "2-digit",
                                    minute: "2-digit",
                                  })}
                                </div>
                              </div>
                            </div>
                          </div>
                        </li>
                      ))}
                    </ul>
                  </div>
                </div>
              </div>
            ) : (
              <div className="flex h-64 flex-col items-center justify-center text-center text-slate-500">
                <Gavel className="h-10 w-10 text-slate-400" />
                <p className="mt-2 text-sm font-medium">Select a verification case</p>
                <p className="text-xs">Choose a case from the left panel to view details and review status.</p>
              </div>
            )}
          </section>
        </div>
      </main>
    </DashboardShell>
  );
}
