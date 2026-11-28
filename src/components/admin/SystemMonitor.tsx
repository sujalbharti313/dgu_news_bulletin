"use client";

import { Activity, ArrowLeft, Loader2, RefreshCw } from "lucide-react";
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { relativeTime } from "@/lib/admin/cleanup";
import {
  categoryLabel,
  formatBytes,
  formatDuration,
  type MonitoringStatus,
  overallLabel,
  percentOf,
  type Severity,
  sortFindings,
  stateLabel,
} from "@/lib/admin/monitoring";
import { useAdmin } from "./AdminShell";

const SEVERITY_TONES: Record<Severity, string> = {
  critical: "bg-purple text-white",
  high: "bg-yellow text-ink",
  medium: "border border-purple text-purple",
  low: "bg-ink/5 text-ink-muted",
};

const STATE_TONES: Record<string, string> = {
  COMPLETED: "bg-ink text-white",
  RUNNING: "bg-purple text-white",
  FAILED: "border border-purple text-purple",
  RECOVERY_REQUIRED: "bg-yellow text-ink",
};

function Pill({ text, tone }: { text: string; tone?: string }) {
  return (
    <span className={`inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold ${tone ?? "bg-ink/5 text-ink"}`}>
      {text}
    </span>
  );
}

function when(iso: string | null | undefined): string {
  if (!iso) return "never";
  const local = new Intl.DateTimeFormat("en-IN", { timeZone: "Asia/Kolkata", dateStyle: "medium", timeStyle: "short" }).format(
    new Date(iso),
  );
  return `${local} IST (${relativeTime(iso, Date.now())})`;
}

/** Stage 4.5: read-only operational view. Re-running work stays in the existing protected places (GitHub Actions
 * "Run workflow", an edition's Regenerate, a cleanup job's Retry); nothing on this page changes data. */
export function SystemMonitor() {
  const { api } = useAdmin();
  const [status, setStatus] = useState<MonitoringStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setStatus(await api.monitoring.status());
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load the system status.");
    } finally {
      setLoading(false);
    }
  }, [api]);

  useEffect(() => {
    void load();
  }, [load]);

  const findings = status ? sortFindings(status.findings) : [];
  const db = status?.database ?? {};
  const dbPercent = percentOf(db.sizeBytes, db.freePlanLimitBytes);

  return (
    <div>
      <Link href="/admin" className="on-light inline-flex items-center gap-2 text-sm font-semibold text-purple">
        <ArrowLeft className="size-4" aria-hidden /> Weekly editions
      </Link>
      <div className="mt-4 flex flex-wrap items-end justify-between gap-6">
        <div>
          <h1 className="display text-[clamp(2.2rem,5vw,3.6rem)] text-ink">System status</h1>
          <p className="mt-3 max-w-2xl text-ink-muted">
            What the automatic pipeline did recently and anything that needs you. Problems marked critical, high or medium are
            also sent as GitHub alert issues (one per problem) and close automatically once fixed.
          </p>
        </div>
        <button type="button" className="btn-secondary" onClick={() => void load()} disabled={loading}>
          {loading ? <Loader2 className="size-4 animate-spin" aria-hidden /> : <RefreshCw className="size-4" aria-hidden />} Refresh
        </button>
      </div>

      {error && (
        <p role="alert" className="mt-6 text-sm font-medium text-purple">
          {error}
        </p>
      )}
      {!status && !error && (
        <p role="status" className="mt-10 flex items-center gap-3 text-ink-muted">
          <Loader2 className="size-5 animate-spin text-purple" aria-hidden /> Checking the system…
        </p>
      )}

      {status && (
        <>
          <section className="mt-8 rounded-[var(--radius-md)] border border-line bg-white p-5">
            <p className="flex flex-wrap items-center gap-3 font-semibold text-ink">
              <Activity className="size-5 text-purple" aria-hidden /> {overallLabel(status.overall)}
              <Pill text={status.databaseOk ? "Database reachable" : "Database unreachable"} tone={status.databaseOk ? undefined : SEVERITY_TONES.critical} />
            </p>
            <p className="mt-2 text-sm text-ink-muted">Checked {when(status.checkedAt)}.</p>
            {status.schedule && (
              <ul className="mt-3 list-disc space-y-1 pl-5 text-sm text-ink-muted">
                {Object.entries(status.schedule)
                  .filter(([k]) => k !== "timezone")
                  .map(([k, v]) => (
                    <li key={k}>{v}</li>
                  ))}
              </ul>
            )}
          </section>

          <h2 className="mt-10 text-xl font-semibold text-ink">Needs attention</h2>
          {findings.length === 0 ? (
            <p className="mt-3 rounded-[var(--radius-md)] border border-dashed border-purple/25 bg-white/60 px-6 py-6 text-ink-muted">
              No problems found.
            </p>
          ) : (
            <ul className="mt-3 divide-y divide-line overflow-hidden rounded-[var(--radius-md)] border border-line bg-white">
              {findings.map((f) => (
                <li key={f.key} className="px-5 py-4 text-sm">
                  <p className="flex flex-wrap items-center gap-3">
                    <Pill text={f.severity.toUpperCase()} tone={SEVERITY_TONES[f.severity]} />
                    <span className="font-semibold text-ink">{f.title}</span>
                    <span className="text-ink-muted">{f.component}</span>
                  </p>
                  <p className="mt-2 text-ink">{f.detail}</p>
                  <p className="mt-1 text-ink-muted">Automatic: {f.autoRetry}</p>
                  <p className="mt-1 text-ink">
                    <strong>What to do:</strong> {f.action}
                  </p>
                </li>
              ))}
            </ul>
          )}

          <h2 className="mt-10 text-xl font-semibold text-ink">Pipeline stages</h2>
          <div className="mt-3 overflow-x-auto rounded-[var(--radius-md)] border border-line bg-white">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead className="text-ink-muted">
                <tr>
                  <th className="px-4 py-2 font-medium">Stage</th>
                  <th className="px-4 py-2 font-medium">Last run</th>
                  <th className="px-4 py-2 font-medium">Last success</th>
                  <th className="px-4 py-2 font-medium">Last failure</th>
                </tr>
              </thead>
              <tbody>
                {status.stages.map((s) => (
                  <tr key={s.key} className="border-t border-line align-top">
                    <td className="px-4 py-3 font-semibold text-ink">
                      {s.label}
                      {s.sources !== undefined && (
                        <span className="block font-normal text-ink-muted">
                          {s.sources} feeds, {s.sourcesFailingNow ?? 0} failing on their latest run
                        </span>
                      )}
                      {s.consecutiveFailures > 1 && <span className="block font-normal text-purple">{s.consecutiveFailures} failures in a row</span>}
                    </td>
                    <td className="px-4 py-3">
                      {s.lastRun ? (
                        <>
                          <Pill text={stateLabel(s.lastRun.state)} tone={STATE_TONES[s.lastRun.state]} />
                          <span className="block text-ink-muted">
                            {when(s.lastRun.startedAt)} · {formatDuration(s.lastRun.durationSeconds)}
                          </span>
                        </>
                      ) : (
                        <span className="text-ink-muted">No run in the last 14 days</span>
                      )}
                    </td>
                    <td className="px-4 py-3 text-ink-muted">{when(s.lastSuccessAt)}</td>
                    <td className="px-4 py-3 text-ink-muted">{s.lastFailureAt ? when(s.lastFailureAt) : "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <div className="mt-10 grid gap-4 md:grid-cols-3">
            <section className="rounded-[var(--radius-md)] border border-line bg-white p-5 text-sm">
              <h3 className="font-semibold text-ink">Gemini today</h3>
              {status.gemini.length === 0 && <p className="mt-2 text-ink-muted">No requests yet this quota day.</p>}
              {status.gemini.map((g) => (
                <p key={g.model} className="mt-2 text-ink-muted">
                  <span className="text-ink">{g.model}</span>: {g.requests}
                  {g.requestsPerDayCap ? ` of ${g.requestsPerDayCap} requests (app cap)` : " requests"}
                  {g.failedRequests ? `, ${g.failedRequests} failed` : ""}
                  {g.rateLimited ? `, ${g.rateLimited} rate-limited` : ""}
                  {g.quotaExhaustedUntil ? `. Quota used up until ${when(g.quotaExhaustedUntil)}` : ""}
                </p>
              ))}
              <p className="mt-2 text-xs text-ink-muted">Google does not report the remaining free quota; this is the app’s own count.</p>
            </section>
            <section className="rounded-[var(--radius-md)] border border-line bg-white p-5 text-sm">
              <h3 className="font-semibold text-ink">Database</h3>
              <p className="mt-2 text-ink-muted">
                {formatBytes(db.sizeBytes)} of 500 MB (Supabase Free){dbPercent !== null ? `, ${dbPercent}%` : ""}
              </p>
              <p className="mt-1 text-ink-muted">
                {db.connections ?? "—"} of {db.maxConnections ?? "—"} connections · {db.jobRecords ?? "—"} job records
              </p>
            </section>
            <section className="rounded-[var(--radius-md)] border border-line bg-white p-5 text-sm">
              <h3 className="font-semibold text-ink">This week’s edition</h3>
              <p className="mt-2 text-ink-muted">
                Week of {status.edition.weekStart ?? "—"}: {status.edition.status ? status.edition.status.replaceAll("_", " ") : "not generated yet"}
              </p>
              <p className="mt-1 text-ink-muted">Due {when(status.edition.dueAt)}</p>
              <p className="mt-1 text-ink-muted">
                Cleanup jobs: {Object.entries(status.cleanup).map(([k, v]) => `${v.count} ${k}`).join(", ") || "none"}
              </p>
            </section>
          </div>

          <h2 className="mt-10 text-xl font-semibold text-ink">Recent jobs</h2>
          <div className="mt-3 overflow-x-auto rounded-[var(--radius-md)] border border-line bg-white">
            <table className="w-full min-w-[640px] text-left text-sm">
              <thead className="text-ink-muted">
                <tr>
                  <th className="px-4 py-2 font-medium">Job</th>
                  <th className="px-4 py-2 font-medium">State</th>
                  <th className="px-4 py-2 font-medium">Started</th>
                  <th className="px-4 py-2 font-medium">Duration</th>
                  <th className="px-4 py-2 font-medium">Problem</th>
                </tr>
              </thead>
              <tbody>
                {status.recentJobs.map((j) => (
                  <tr key={j.id} className="border-t border-line align-top">
                    <td className="px-4 py-2 text-ink">
                      {j.stage}
                      {j.sourceKey && !j.sourceKey.startsWith("stage-") ? ` · ${j.sourceKey}` : ""}
                    </td>
                    <td className="px-4 py-2">
                      <Pill text={stateLabel(j.state)} tone={STATE_TONES[j.state]} />
                    </td>
                    <td className="px-4 py-2 text-ink-muted">{when(j.startedAt)}</td>
                    <td className="px-4 py-2 text-ink-muted">{formatDuration(j.durationSeconds)}</td>
                    <td className="px-4 py-2 text-ink-muted">
                      {j.failureCategory ? <strong className="text-ink">{categoryLabel(j.failureCategory)}: </strong> : null}
                      {j.error ?? ""}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>

          <section className="mt-10 rounded-[var(--radius-md)] border border-line bg-white p-5 text-sm text-ink-muted">
            <h3 className="font-semibold text-ink">Re-running a failed job safely</h3>
            <ul className="mt-2 list-disc space-y-1 pl-5">
              <li>
                News stages: GitHub → Actions → “AI//CAMPUS pipeline” → Run workflow. Every stage skips work already done, so a
                re-run never duplicates stories, embeddings or rankings.
              </li>
              <li>Weekly edition: open the edition and use Regenerate, or “Generate last week’s edition”. Nothing is published without you.</li>
              <li>Cleanup: Data cleanup → Retry on the failed job. Published editions are never deleted.</li>
            </ul>
          </section>
        </>
      )}
    </div>
  );
}
