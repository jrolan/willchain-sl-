"use client";

import { useEffect, useState } from "react";
import { LockKeyhole, RefreshCw, ShieldCheck } from "lucide-react";
import { useRouter } from "next/navigation";

import { DashboardShell } from "@/components/layout/dashboard-shell";
import { useAuth } from "@/lib/auth-context";
import { getMyBeneficiaryWillContent } from "@/services/beneficiary-service";
import type { BeneficiaryWillContentAccess } from "@/types/beneficiaries";

export default function BeneficiaryAllocationsPage() {
  const router = useRouter();
  const { user, initialLoading } = useAuth();
  const [willEntries, setWillEntries] = useState<BeneficiaryWillContentAccess[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!initialLoading && !user) router.replace("/login");
  }, [initialLoading, user, router]);

  useEffect(() => {
    if (!user || initialLoading) return;
    let active = true;
    setLoading(true);
    getMyBeneficiaryWillContent()
      .then(({ data }) => {
        if (active) setWillEntries(data);
      })
      .catch((requestError: unknown) => {
        if (active) setError(requestError instanceof Error ? requestError.message : "Unable to load your released will entries.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [user, initialLoading]);

  return (
    <DashboardShell>
      <div className="space-y-7">
        <header className="flex flex-wrap items-end justify-between gap-4 border-b border-slate-200 pb-5 dark:border-slate-800">
          <div>
            <p className="text-sm font-semibold text-emerald-700 dark:text-emerald-400">Beneficiary workspace</p>
            <h1 className="mt-1 text-2xl font-bold text-slate-900 dark:text-white">My will information</h1>
          </div>
          <p className="flex items-center gap-2 text-sm text-slate-500"><ShieldCheck size={16} /> Private to your linked account</p>
        </header>

        {error && <div role="alert" className="border-l-4 border-rose-500 bg-rose-50 px-4 py-3 text-sm text-rose-800 dark:bg-rose-950/30 dark:text-rose-300">{error}</div>}

        {loading ? (
          <p className="py-10 text-sm text-slate-500">Loading your authorized will entries...</p>
        ) : willEntries.length === 0 ? (
          <div className="flex items-start gap-4 border-y border-slate-200 py-8 dark:border-slate-800">
            <LockKeyhole className="mt-1 text-slate-500" size={20} />
            <div>
              <h2 className="font-semibold text-slate-900 dark:text-white">No will entries are available yet</h2>
              <p className="mt-1 max-w-xl text-sm leading-6 text-slate-600 dark:text-slate-400">Your entries appear here only after case approval, required witness confirmations, explicit lawyer authorization, and identity verification.</p>
            </div>
          </div>
        ) : (
          <section aria-label="Released will entries" className="divide-y divide-slate-200 dark:divide-slate-800">
            {willEntries.map((record) => (
              <article key={record.release_id} className="grid gap-3 py-6 sm:grid-cols-[minmax(0,1fr)_auto] sm:items-start">
                <div>
                  <h2 className="mt-1 text-lg font-semibold text-slate-900 dark:text-white">
                    {record.beneficiary_name}
                  </h2>
                  {record.beneficiary_entries.map((entry, index) => (
                    <p key={`entry-${index}`} className="mt-2 whitespace-pre-wrap text-sm leading-6 text-slate-700 dark:text-slate-300">
                      {[entry.relationship, entry.notes].filter(Boolean).join(" · ")}
                    </p>
                  ))}
                  <ul className="mt-4 space-y-3">
                    {record.gifts.map((gift, index) => (
                      <li key={`gift-${index}`} className="rounded-lg border border-slate-200 p-4 dark:border-slate-800">
                        <p className="whitespace-pre-wrap text-sm leading-6 text-slate-800 dark:text-slate-200">{gift.description}</p>
                        {gift.conditions && <p className="mt-2 whitespace-pre-wrap text-xs leading-5 text-slate-500">Conditions: {gift.conditions}</p>}
                      </li>
                    ))}
                  </ul>
                </div>
                <div className="text-xs text-slate-500 sm:text-right">
                  <span className="inline-flex items-center gap-1.5 font-semibold text-emerald-700 dark:text-emerald-400"><ShieldCheck size={14} /> Authorized</span>
                  <p className="mt-2">Released {new Date(record.authorized_at).toLocaleDateString()}</p>
                </div>
              </article>
            ))}
          </section>
        )}

        <button type="button" onClick={() => router.refresh()} className="inline-flex items-center gap-2 border border-slate-300 px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 dark:border-slate-700 dark:text-slate-200 dark:hover:bg-slate-900">
          <RefreshCw size={15} /> Refresh
        </button>
      </div>
    </DashboardShell>
  );
}
