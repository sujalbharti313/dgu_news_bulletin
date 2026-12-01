/** Stage 4.5 admin monitoring: types and plain-language helpers (pure; unit tested with `npm test`). */

export type Severity = "critical" | "high" | "medium" | "low";

export interface MonitoringFinding {
  key: string;
  severity: Severity;
  component: string;
  title: string;
  detail: string;
  action: string;
  autoRetry: string;
  group: string;
  since: string | null;
}

export interface MonitoringJob {
  id: string;
  stage: string;
  jobType: string;
  sourceKey: string | null;
  status: string;
  state: string;
  startedAt: string | null;
  completedAt: string | null;
  durationSeconds: number | null;
  attempts: number;
  failureCategory: string | null;
  error: string | null;
  counts: Record<string, number>;
}

export interface MonitoringStage {
  key: string;
  label: string;
  lastRun: MonitoringJob | null;
  lastSuccessAt: string | null;
  lastFailureAt: string | null;
  consecutiveFailures: number;
  running: number;
  stuck: number;
  autoRetry: string;
  sources?: number;
  sourcesFailingNow?: number;
}

export interface MonitoringGemini {
  model: string;
  quotaDay: string;
  requests: number;
  requestsPerDayCap: number | null;
  inputTokens: number;
  outputTokens: number;
  rateLimited: number;
  failedRequests: number;
  quotaExhaustedUntil: string | null;
}

export interface MonitoringStatus {
  checkedAt: string;
  overall: "ok" | "degraded" | "down";
  databaseOk: boolean;
  findings: MonitoringFinding[];
  stages: MonitoringStage[];
  recentJobs: MonitoringJob[];
  gemini: MonitoringGemini[];
  database: { sizeBytes?: number; freePlanLimitBytes?: number; connections?: number; maxConnections?: number; jobRecords?: number };
  edition: { weekStart?: string; dueAt?: string; status?: string | null; attempts?: number; nextAttemptAt?: string | null };
  cleanup: Record<string, { count: number; maxRetries: number | null }>;
  schedule?: Record<string, string>;
}

const OVERALL: Record<string, string> = {
  ok: "All systems working",
  degraded: "Needs attention",
  down: "Not working",
};

const STATE: Record<string, string> = {
  PENDING: "Pending",
  RUNNING: "Running",
  COMPLETED: "Completed",
  FAILED: "Failed",
  RETRYING: "Retrying",
  CANCELLED: "Cancelled",
  SKIPPED: "Skipped",
  RECOVERY_REQUIRED: "Needs action",
  RESOLVED: "Fixed later",
};

const CATEGORY: Record<string, string> = {
  auth: "Sign-in refused",
  quota: "Free quota used up",
  rate_limit: "Rate limited",
  interrupted: "Interrupted",
  timeout: "Timed out",
  database: "Database problem",
  network: "Network or provider error",
  config: "Configuration problem",
  source: "Source problem",
  unknown: "Unknown",
};

export function overallLabel(overall: string): string {
  return OVERALL[overall] ?? overall;
}

export function stateLabel(state: string): string {
  return STATE[state] ?? state;
}

export function categoryLabel(category: string | null): string {
  return category ? CATEGORY[category] ?? category : "";
}

const RANK: Record<Severity, number> = { critical: 4, high: 3, medium: 2, low: 1 };

/** Most severe first; stable by key. */
export function sortFindings(findings: MonitoringFinding[]): MonitoringFinding[] {
  return [...findings].sort((a, b) => RANK[b.severity] - RANK[a.severity] || a.key.localeCompare(b.key));
}

export function formatDuration(seconds: number | null): string {
  if (seconds === null || seconds === undefined) return "—";
  if (seconds < 60) return `${Math.round(seconds)} s`;
  const minutes = Math.round(seconds / 60);
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

export function formatBytes(bytes: number | undefined): string {
  if (bytes === undefined) return "—";
  return `${(bytes / 1048576).toFixed(0)} MB`;
}

/** Share of a limit as a whole percentage, or null when the limit is unknown. */
export function percentOf(value: number | undefined, limit: number | null | undefined): number | null {
  if (value === undefined || !limit) return null;
  return Math.round((value / limit) * 100);
}
