"use client";

import { useEffect, useState } from "react";
import { Download, FileText, ShieldCheck } from "lucide-react";

import { DashboardShell } from "@/components/layout/dashboard-shell";
import { StructuredWillPreview } from "@/components/wills/structured-will-preview";
import { downloadWillDocument, getWillDocuments } from "@/services/document-service";
import { getAssignedReviewWills } from "@/services/verification-service";
import type { WillDocument } from "@/types/documents";
import type { LawyerWillContent } from "@/types/wills";

export default function AssignedWillsPage() {
  const [wills, setWills] = useState<LawyerWillContent[]>([]);
  const [selectedWill, setSelectedWill] = useState<LawyerWillContent | null>(null);
  const [documents, setDocuments] = useState<WillDocument[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [documentError, setDocumentError] = useState<string | null>(null);
  const [downloadingId, setDownloadingId] = useState<number | null>(null);

  useEffect(() => {
    let active = true;
    getAssignedReviewWills()
      .then(({ data }) => {
        if (!active) return;
        setWills(data);
        setSelectedWill(data[0] ?? null);
      })
      .catch((requestError: unknown) => {
        if (active) setError(requestError instanceof Error ? requestError.message : "Unable to load assigned wills.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!selectedWill) {
      setDocuments([]);
      return;
    }
    let active = true;
    setDocumentError(null);
    getWillDocuments(selectedWill.id)
      .then(({ data }) => {
        if (active) setDocuments(data);
      })
      .catch((requestError: unknown) => {
        if (active) setDocumentError(requestError instanceof Error ? requestError.message : "Unable to load authorized will documents.");
      });
    return () => {
      active = false;
    };
  }, [selectedWill?.id]);

  async function handleDownload(documentInfo: WillDocument) {
    if (!selectedWill) return;
    setDownloadingId(documentInfo.id);
    setDocumentError(null);
    try {
      const blob = await downloadWillDocument(selectedWill.id, documentInfo.id);
      const url = window.URL.createObjectURL(blob);
      const anchor = window.document.createElement("a");
      anchor.href = url;
      anchor.download = documentInfo.original_filename;
      window.document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.URL.revokeObjectURL(url);
    } catch (requestError: unknown) {
      setDocumentError(requestError instanceof Error ? requestError.message : "Unable to download this document.");
    } finally {
      setDownloadingId(null);
    }
  }

  return (
    <DashboardShell>
      <div className="assigned-wills-page mx-auto space-y-6">
        <header className="rounded-2xl border border-[#dce4df] bg-[#fffdf8] p-6">
          <div className="flex items-start gap-3">
            <ShieldCheck className="mt-1 text-blue-700" />
            <div>
              <p className="text-xs font-semibold uppercase tracking-[0.18em] text-blue-700">Read-only workspace</p>
              <h1 className="mt-1 text-2xl font-bold text-[#17372f]">Assigned Wills</h1>
              <p className="mt-2 max-w-3xl text-sm leading-6 text-[#60776e]">
                Review only wills assigned to your account through an accepted legal-verifier invitation. This workspace cannot change the will or its allocations.
              </p>
            </div>
          </div>
        </header>

        {error && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">{error}</div>}
        {documentError && <div role="alert" className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800">{documentError}</div>}

        <div className="assigned-wills-grid">
          <aside className="rounded-xl border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900">
            <h2 className="font-semibold text-slate-900 dark:text-white">Assigned to me</h2>
            {loading ? <p className="py-6 text-sm text-slate-500">Loading assigned wills...</p> : wills.length === 0 ? (
              <p className="py-6 text-sm text-slate-500">No accepted will-review assignments are linked to this account.</p>
            ) : (
              <ul className="mt-3 space-y-2">
                {wills.map((will) => (
                  <li key={will.id}>
                    <button
                      type="button"
                      onClick={() => setSelectedWill(will)}
                      aria-current={selectedWill?.id === will.id ? "true" : undefined}
                      className={`assigned-will-select-button${selectedWill?.id === will.id ? " is-selected" : ""}`}
                    >
                      <span className="assigned-will-select-title">{will.title}</span>
                      <span className="assigned-will-select-meta">{will.owner_display_name} · {will.status}</span>
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </aside>

          <section className="min-w-0 rounded-xl border border-slate-200 bg-white p-5 dark:border-slate-800 dark:bg-slate-900">
            {!selectedWill ? (
              <p className="py-8 text-center text-sm text-slate-500">Select an assigned will to open the review workspace.</p>
            ) : (
              <div className="space-y-6">
                <div className="border-b border-slate-200 pb-4 dark:border-slate-800">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                      <p className="text-xs font-semibold uppercase tracking-wider text-blue-700">Will #{selectedWill.id}</p>
                      <h2 className="mt-1 text-xl font-bold text-slate-900 dark:text-white">{selectedWill.title}</h2>
                      <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">Will owner: {selectedWill.owner_display_name}</p>
                    </div>
                    <span className="rounded-full bg-slate-100 px-3 py-1 text-xs font-semibold text-slate-700 dark:bg-slate-800 dark:text-slate-200">{selectedWill.status} · v{selectedWill.version}</span>
                  </div>
                  <p className="mt-3 text-xs text-slate-500">
                    Created {new Date(selectedWill.created_at).toLocaleString()}
                    {selectedWill.finalized_at ? ` · Finalized ${new Date(selectedWill.finalized_at).toLocaleString()}` : ""}
                  </p>
                </div>

                <div>
                  <h3 className="text-sm font-semibold text-slate-900 dark:text-white">Formatted will preview</h3>
                  <p className="mt-1 text-xs text-slate-500">Read-only content structured for review; the source will remains unchanged.</p>
                  <div className="mt-3">
                    <StructuredWillPreview will={selectedWill} />
                  </div>
                </div>

                <div>
                  <h3 className="flex items-center gap-2 text-sm font-semibold text-slate-900 dark:text-white"><FileText size={16} /> Authorized attached documents</h3>
                  {documents.length === 0 ? (
                    <p className="mt-2 text-sm text-slate-500">No active attached documents are available.</p>
                  ) : (
                    <ul className="mt-2 divide-y divide-slate-200 rounded-lg border border-slate-200 dark:divide-slate-800 dark:border-slate-800">
                      {documents.map((item) => (
                        <li key={item.id} className="flex items-center justify-between gap-3 p-3">
                          <span className="min-w-0">
                            <strong className="block truncate text-sm text-slate-800 dark:text-slate-200">{item.original_filename}</strong>
                            <small className="text-xs text-slate-500">{item.document_type.replaceAll("_", " ")}{item.description ? ` · ${item.description}` : ""}</small>
                          </span>
                          <button type="button" onClick={() => handleDownload(item)} disabled={downloadingId === item.id} className="inline-flex shrink-0 items-center gap-1 rounded border border-slate-300 px-2.5 py-1.5 text-xs font-medium text-slate-700 disabled:opacity-50 dark:border-slate-700 dark:text-slate-200">
                            <Download size={14} /> {downloadingId === item.id ? "Downloading..." : "Download"}
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            )}
          </section>
        </div>
      </div>
    </DashboardShell>
  );
}
