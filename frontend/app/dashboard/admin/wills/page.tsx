"use client";

import { useCallback, useEffect, useState } from "react";
import { FileText, RefreshCw } from "lucide-react";

import { DashboardShell } from "@/components/layout/dashboard-shell";
import { useAuth } from "@/lib/auth-context";
import { getAdminWills } from "@/services/admin-dashboard-service";
import type { AdminAssignment, AdminWillRecord } from "@/types/admin-dashboard";

function displayDate(value: string | null) {
  return value ? new Date(value).toLocaleDateString() : "—";
}

function AssignmentList({ assignments, emptyLabel, witnesses = false }: {
  assignments: AdminAssignment[];
  emptyLabel: string;
  witnesses?: boolean;
}) {
  if (assignments.length === 0) {
    return <span className="text-sm text-[#819087]">{emptyLabel}</span>;
  }

  return (
    <ul className="space-y-1">
      {assignments.map((assignment, index) => (
        <li key={`${assignment.name}-${index}`} className="text-sm text-[#17372f]">
          <span>{assignment.name}</span>
          <span className="ml-2 text-xs text-[#819087]">{assignment.status.toLowerCase()}</span>
          {witnesses && assignment.attestation_status && (
            <span className="ml-2 text-xs text-[#819087]">· {assignment.attestation_status.toLowerCase()}</span>
          )}
        </li>
      ))}
    </ul>
  );
}

export default function AdminWillsPage() {
  const { user, initialLoading } = useAuth();
  const [wills, setWills] = useState<AdminWillRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const loadWills = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const { data } = await getAdminWills();
      setWills(data.wills);
    } catch (requestError: unknown) {
      setError(requestError instanceof Error ? requestError.message : "Unable to load the will directory.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (user?.role !== "ADMINISTRATOR") return;
    let active = true;
    getAdminWills()
      .then(({ data }) => {
        if (active) {
          setWills(data.wills);
          setError("");
        }
      })
      .catch((requestError: unknown) => {
        if (active) setError(requestError instanceof Error ? requestError.message : "Unable to load the will directory.");
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [user?.role]);

  if (initialLoading || (user?.role === "ADMINISTRATOR" && loading)) {
    return <main className="min-h-screen p-10 text-[#60776e]">Loading will directory...</main>;
  }

  return (
    <DashboardShell>
      <main className="dashboard-page mx-auto max-w-7xl px-5 py-8 sm:px-8 lg:px-12">
        <header className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <p className="text-xs font-bold uppercase tracking-wider text-[#aa7d34]">Administrator</p>
            <h1 className="mt-2 flex items-center gap-2 text-3xl font-semibold text-[#17372f]">
              <FileText size={26} /> All wills
            </h1>
            <p className="mt-2 max-w-3xl text-sm leading-6 text-[#60776e]">
              View will ownership and assigned professionals. Private will and document contents are not shown.
            </p>
          </div>
          <button
            type="button"
            onClick={() => void loadWills()}
            disabled={loading || user?.role !== "ADMINISTRATOR"}
            className="inline-flex items-center gap-2 rounded-lg border border-[#dce4df] bg-white px-3 py-2 text-sm font-semibold text-[#17372f] disabled:opacity-50"
          >
            <RefreshCw size={15} /> Refresh
          </button>
        </header>

        {user?.role !== "ADMINISTRATOR" && (
          <p className="mt-6 rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800" role="alert">
            This directory is available only to administrators.
          </p>
        )}
        {error && <p className="mt-6 rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-800" role="alert">{error}</p>}

        {user?.role === "ADMINISTRATOR" && !error && (
          <section className="mt-6 rounded-xl border border-[#dce4df] bg-white p-5 shadow-sm" aria-label="Will directory">
            <p className="mb-4 text-sm font-medium text-[#60776e]">{wills.length} will{wills.length === 1 ? "" : "s"} recorded</p>
            {wills.length === 0 ? (
              <p className="rounded-lg bg-[#f7faf8] p-4 text-sm text-[#60776e]">No wills have been created.</p>
            ) : (
              <div className="space-y-3">
                {wills.map((will) => (
                  <article key={will.will_id} className="grid gap-4 rounded-lg border border-[#e5ebe7] p-4 md:grid-cols-2 xl:grid-cols-4">
                    <div>
                      <p className="text-xs font-semibold uppercase tracking-wide text-[#819087]">Will</p>
                      <p className="mt-1 font-semibold text-[#17372f]">Will #{will.will_id}</p>
                      <span className="mt-2 inline-flex rounded-full bg-[#edf5f1] px-2.5 py-1 text-xs font-semibold text-[#176b5b]">
                        {will.status.toLowerCase()}
                      </span>
                      <p className="mt-2 text-xs text-[#819087]">Created {displayDate(will.created_at)}</p>
                    </div>
                    <div>
                      <p className="text-xs font-semibold uppercase tracking-wide text-[#819087]">Owner</p>
                      <p className="mt-1 text-sm font-medium text-[#17372f]">{will.owner_name}</p>
                    </div>
                    <div>
                      <p className="text-xs font-semibold uppercase tracking-wide text-[#819087]">Assigned lawyer</p>
                      <div className="mt-1">
                        <AssignmentList assignments={will.assigned_lawyers} emptyLabel="Not assigned" />
                      </div>
                    </div>
                    <div>
                      <p className="text-xs font-semibold uppercase tracking-wide text-[#819087]">Assigned witnesses</p>
                      <div className="mt-1">
                        <AssignmentList assignments={will.assigned_witnesses} emptyLabel="Not assigned" witnesses />
                      </div>
                    </div>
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
