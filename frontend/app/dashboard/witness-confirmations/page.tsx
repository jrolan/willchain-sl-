"use client";

import { useEffect, useState } from "react";
import { CheckCircle2, Clock3, ShieldAlert, UserCheck } from "lucide-react";

import { DashboardShell } from "@/components/layout/dashboard-shell";
import { getMyWitnessConfirmations, respondToWitnessConfirmation } from "@/services/verification-service";
import type { MyWitnessConfirmation } from "@/types/verification";
import { signWorkflowApproval } from "@/lib/workflow-wallet.mjs";
import type { EthereumProvider } from "@/lib/wallet-provider.mjs";
import { getWitnessWorkflowConfirmation } from "@/services/workflow-service";

export default function WitnessConfirmationsPage() {
  const [confirmations, setConfirmations] = useState<MyWitnessConfirmation[]>([]);
  const [statements, setStatements] = useState<Record<number, string>>({});
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  const [workflowStates, setWorkflowStates] = useState<Record<number, string>>({});

  async function loadConfirmations() {
    setError(null);
    try {
      const { data } = await getMyWitnessConfirmations();
      setConfirmations(data);
      const pending = data.filter((confirmation) => confirmation.status === "PENDING");
      const workflowResults = await Promise.all(pending.map(async (confirmation) => {
        try {
          const response = await getWitnessWorkflowConfirmation(confirmation.id);
          return [confirmation.id, response.data.status] as const;
        } catch {
          return null;
        }
      }));
      setWorkflowStates((current) => ({
        ...current,
        ...Object.fromEntries(workflowResults.filter((item): item is NonNullable<typeof item> => item !== null)),
      }));
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to load your confirmation requests.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadConfirmations();
  }, []);

  async function respond(item: MyWitnessConfirmation, decision: "CONFIRMED" | "DISPUTED") {
    const statement = statements[item.id] ?? "";
    if (decision === "DISPUTED" && !statement.trim()) {
      setError("Enter a short statement explaining why you dispute this request.");
      return;
    }
    setBusyId(item.id);
    setError(null);
    setSuccess(null);
    try {
      let approval: { signature: string; nonce: number; deadline: number } | undefined;
      if (decision === "CONFIRMED") {
        const { data: prepared } = await getWitnessWorkflowConfirmation(item.id);
        if (prepared.status === "PENDING" || prepared.status === "CONFIRMED") {
          setWorkflowStates((current) => ({ ...current, [item.id]: prepared.status }));
          setSuccess(
            prepared.status === "CONFIRMED"
              ? "Witness confirmation is already confirmed on chain."
              : "Witness confirmation is awaiting blockchain confirmation.",
          );
          return;
        }
        if (!prepared.typed_data) {
          throw new Error("A fresh wallet approval is not available. Refresh and try again.");
        }
        const provider = (window as Window & { ethereum?: EthereumProvider }).ethereum;
        const signature = await signWorkflowApproval(provider, prepared.typed_data);
        approval = {
          signature,
          nonce: Number(prepared.typed_data.message.nonce),
          deadline: Number(prepared.typed_data.message.deadline),
        };
      }
      const response = await respondToWitnessConfirmation(item.id, decision, statement, approval);
      setConfirmations((current) => current.map((confirmation) => confirmation.id === item.id ? response.data : confirmation));
      if (response.workflow) {
        setWorkflowStates((current) => ({ ...current, [item.id]: response.workflow!.status }));
      }
      setSuccess(response.message);
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to record your response.");
    } finally {
      setBusyId(null);
    }
  }

  return (
    <DashboardShell>
      <div className="mx-auto max-w-5xl space-y-6">
        <header className="rounded-2xl border border-[#dce4df] bg-[#fffdf8] p-6">
          <div className="flex items-start gap-3">
            <UserCheck className="mt-1 text-emerald-800" />
            <div>
              <p className="text-xs font-semibold uppercase tracking-[0.18em] text-emerald-800">Post-death verification</p>
              <h1 className="mt-1 text-2xl font-bold text-[#17372f]">Witness confirmation requests</h1>
              <p className="mt-2 max-w-3xl text-sm leading-6 text-[#60776e]">
                Respond only to requests assigned to your account. This workspace does not show the will text, beneficiary details, or other witnesses&apos; private statements.
              </p>
            </div>
          </div>
        </header>

        {error && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">{error}</div>}
        {success && <div role="status" className="rounded-lg border border-emerald-200 bg-emerald-50 p-4 text-sm text-emerald-800">{success}</div>}
        {loading ? <p className="py-8 text-center text-sm text-slate-500">Loading confirmation requests...</p> : confirmations.length === 0 ? (
          <div className="rounded-xl border border-slate-200 bg-white p-8 text-center text-sm text-slate-500 dark:border-slate-800 dark:bg-slate-900">
            No post-death witness confirmation requests are assigned to your account.
          </div>
        ) : (
          <ul className="space-y-4">
            {confirmations.map((item) => (
              <li key={item.id} className="rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div>
                    <p className="text-xs font-semibold uppercase tracking-wider text-slate-500">Case #{item.case_id}</p>
                    <h2 className="mt-1 text-lg font-semibold text-slate-900 dark:text-white">{item.will_title}</h2>
                    <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">Will owner: {item.owner_name}</p>
                    <p className="mt-1 text-xs text-slate-500">Requested {new Date(item.requested_at).toLocaleString()}</p>
                  </div>
                  <span className={`inline-flex items-center gap-1 rounded-full px-3 py-1 text-xs font-semibold ${item.status === "CONFIRMED" ? "bg-blue-100 text-blue-800 dark:bg-emerald-100 dark:text-emerald-800" : item.status === "DISPUTED" ? "bg-rose-100 text-rose-800" : "bg-amber-100 text-amber-800"}`}>
                    {item.status === "CONFIRMED" ? <CheckCircle2 size={14} /> : item.status === "DISPUTED" ? <ShieldAlert size={14} /> : <Clock3 size={14} />}
                    {item.status.replaceAll("_", " ")}
                  </span>
                </div>

                {item.status === "PENDING" ? (
                  <div className="mt-5 border-t border-slate-200 pt-4 dark:border-slate-800">
                    <p className="text-sm leading-6 text-slate-700 dark:text-slate-300">
                      Confirm only if you personally witnessed this will owner sign the will. You may dispute the request and explain why.
                    </p>
                    <label className="mt-3 block text-xs font-medium text-slate-700 dark:text-slate-300" htmlFor={`statement-${item.id}`}>Statement (required when disputing)</label>
                    <textarea
                      id={`statement-${item.id}`}
                      value={statements[item.id] ?? ""}
                      onChange={(event) => setStatements((current) => ({ ...current, [item.id]: event.target.value }))}
                      maxLength={5000}
                      rows={3}
                      className="mt-1 w-full rounded-md border border-slate-300 bg-white p-2 text-sm dark:border-slate-700 dark:bg-slate-950 dark:text-white"
                    />
                    <div className="mt-3 flex flex-wrap gap-2">
                      <button type="button" disabled={busyId === item.id || workflowStates[item.id] === "PENDING" || workflowStates[item.id] === "CONFIRMED"} onClick={() => void respond(item, "CONFIRMED")} className="dashboard-primary-action rounded-md px-4 py-2 text-sm font-semibold disabled:opacity-50">
                        {busyId === item.id ? "Waiting for wallet..." : workflowStates[item.id] === "PENDING" ? "Awaiting confirmation" : "Confirm participation"}
                      </button>
                      <button type="button" disabled={busyId === item.id || workflowStates[item.id] === "PENDING" || workflowStates[item.id] === "CONFIRMED"} onClick={() => void respond(item, "DISPUTED")} className="rounded-md border border-rose-300 px-4 py-2 text-sm font-semibold text-rose-800 disabled:opacity-50 dark:border-rose-900 dark:text-rose-300">
                        Dispute request
                      </button>
                    </div>
                    {workflowStates[item.id] === "PENDING" && <p className="mt-3 text-xs font-medium text-amber-700">A blockchain transaction is pending. Do not submit another confirmation.</p>}
                  </div>
                ) : (
                  <div className="mt-4 border-t border-slate-200 pt-4 dark:border-slate-800">
                    <p className="text-xs text-slate-500">Responded {item.responded_at ? new Date(item.responded_at).toLocaleString() : "—"}</p>
                    {item.statement && <p className="mt-2 whitespace-pre-wrap text-sm text-slate-700 dark:text-slate-300">{item.statement}</p>}
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>
    </DashboardShell>
  );
}
