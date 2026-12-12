"use client";

import { useCallback, useEffect, useState } from "react";
import { Blocks, RefreshCw } from "lucide-react";

import { DashboardShell } from "@/components/layout/dashboard-shell";
import { useAuth } from "@/lib/auth-context";
import { getAdminBlockchainRecords } from "@/services/admin-dashboard-service";
import type { AdminBlockchainRecord, AdminBlockchainRecordKind } from "@/types/admin-dashboard";

const kindLabels: Record<AdminBlockchainRecordKind, string> = {
  WILL_INTEGRITY: "Will integrity",
  DOCUMENT_INTEGRITY: "Document integrity",
  WILL_REGISTRATION: "Workflow registration",
  LAWYER_APPROVAL: "Lawyer approval",
  WITNESS_CONFIRMATION: "Witness confirmation",
  BENEFICIARY_RELEASE: "Beneficiary release",
  RELEASE_REVOCATION: "Release revocation",
  WORKFLOW_ADMIN_CONTROL: "Workflow control",
};

function statusStyle(status: string) {
  if (status === "CONFIRMED") return "bg-emerald-50 text-emerald-800";
  if (status === "FAILED" || status === "REVOKED") return "bg-rose-50 text-rose-800";
  if (status === "PENDING" || status === "SUBMITTED" || status === "SUBMITTING") return "bg-amber-50 text-amber-800";
  return "bg-slate-100 text-slate-700";
}

function displayDate(value: string) {
  return new Date(value).toLocaleString();
}

function shortValue(value: string) {
  return value.length > 18 ? `${value.slice(0, 10)}…${value.slice(-6)}` : value;
}

export default function AdminBlockchainRecordsPage() {
  const { user, initialLoading } = useAuth();
  const [records, setRecords] = useState<AdminBlockchainRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadRecords = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const { data } = await getAdminBlockchainRecords();
      setRecords(data.records);
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to load blockchain records.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (user?.role !== "ADMINISTRATOR") return;
    let active = true;
    getAdminBlockchainRecords()
      .then(({ data }) => {
        if (active) {
          setRecords(data.records);
          setError("");
        }
      })
      .catch((requestError: unknown) => {
        if (active) setError(requestError instanceof Error ? requestError.message : "Unable to load blockchain records.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [user?.role]);

  if (initialLoading || (user?.role === "ADMINISTRATOR" && loading)) {
    return <main className="min-h-screen p-10 text-[#60776e]">Loading blockchain records...</main>;
  }

  return (
    <DashboardShell>
      <main className="dashboard-page mx-auto max-w-7xl px-5 py-8 sm:px-8 lg:px-12">
        <header className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <p className="text-xs font-bold uppercase tracking-wider text-[#aa7d34]">Administrator</p>
            <h1 className="mt-2 flex items-center gap-2 text-3xl font-semibold text-[#17372f]">
              <Blocks size={26} /> Blockchain records
            </h1>
            <p className="mt-2 max-w-3xl text-sm leading-6 text-[#60776e]">
              Transaction and commitment metadata only. Will contents, document details, and witness statements are not available here.
            </p>
          </div>
          <button
            type="button"
            onClick={() => void loadRecords()}
            disabled={loading || user?.role !== "ADMINISTRATOR"}
            className="inline-flex items-center gap-2 rounded-lg border border-[#dce4df] bg-white px-3 py-2 text-sm font-semibold text-[#17372f] disabled:opacity-50"
          >
            <RefreshCw size={15} /> Refresh
          </button>
        </header>

        {user?.role !== "ADMINISTRATOR" && (
          <p className="mt-6 rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800" role="alert">
            Blockchain records are available only to administrators.
          </p>
        )}
        {error && <p className="mt-6 rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800" role="alert">{error}</p>}

        {user?.role === "ADMINISTRATOR" && !error && (
          <section className="mt-6 rounded-xl border border-[#dce4df] bg-white p-5 shadow-sm" aria-label="Blockchain record list">
            <p className="mb-4 text-sm font-medium text-[#60776e]">{records.length} record{records.length === 1 ? "" : "s"} recorded</p>
            {records.length === 0 ? (
              <p className="rounded-lg bg-[#f7faf8] p-4 text-sm text-[#60776e]">No blockchain records yet.</p>
            ) : (
              <div className="space-y-3">
                {records.map((record) => (
                  <article key={record.record_id} className="rounded-lg border border-[#e5ebe7] p-4">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                      <div>
                        <div className="flex flex-wrap items-center gap-2">
                          <h2 className="text-sm font-semibold text-[#17372f]">{kindLabels[record.kind]}</h2>
                          <span className={`rounded-full px-2.5 py-1 text-[11px] font-bold ${statusStyle(record.status)}`}>
                            {record.status.replaceAll("_", " ").toLowerCase()}
                          </span>
                          {record.will_id !== null && <span className="text-xs text-[#819087]">Will #{record.will_id}</span>}
                        </div>
                        <p className="mt-2 break-all font-mono text-xs text-[#60776e]" title={record.reference}>
                          Reference: {shortValue(record.reference)}
                        </p>
                      </div>
                      <p className="text-xs text-[#819087]">{displayDate(record.created_at)}</p>
                    </div>

                    <div className="mt-4 grid gap-3 text-xs text-[#60776e] sm:grid-cols-2 xl:grid-cols-4">
                      <p>Chain {record.chain_id ?? "—"}{record.network ? ` · ${record.network}` : ""}</p>
                      <p>Block {record.block_number ?? "—"} · {record.confirmations} confirmation{record.confirmations === 1 ? "" : "s"}</p>
                      <p className="break-all" title={record.contract_address ?? undefined}>
                        Contract {record.contract_address ? shortValue(record.contract_address) : "—"}
                      </p>
                      <p>
                        Transaction{" "}
                        {record.transaction_hash ? (
                          record.chain_id === 11155111 ? (
                            <a
                              className="font-mono text-[#176b5b] underline"
                              href={`https://sepolia.etherscan.io/tx/${record.transaction_hash}`}
                              target="_blank"
                              rel="noopener noreferrer"
                              title={record.transaction_hash}
                            >
                              {shortValue(record.transaction_hash)}
                            </a>
                          ) : (
                            <span className="font-mono" title={record.transaction_hash}>{shortValue(record.transaction_hash)}</span>
                          )
                        ) : "Not submitted"}
                      </p>
                    </div>
                    {record.last_error_code && (
                      <p className="mt-3 text-xs font-medium text-rose-700">Status detail: {record.last_error_code.replaceAll("_", " ").toLowerCase()}</p>
                    )}
                  </article>
                ))}
              </div>
            )}
          </section>
        )}
      </main>
    </DashboardShell>
  );
}
