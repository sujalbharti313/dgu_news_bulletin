"""Stage 4.5 system status: read-only checks over the records every pipeline stage already writes.

Every stage (3.1 collection, 3.2 processing, 3.3 analysis, 3.4 embeddings/verification/ranking, 3.5 edition
generation, 3.6 cleanup) records each run in `ingestion_jobs` (type, status, start/end, attempts, safe error line,
counts in `details`). Editions, cleanup jobs and Gemini usage have their own tables. This module reads those rows
and turns them into:

- `findings`: problems with a severity, a stable `key` (used to de-duplicate alerts), what happened, whether the
  system retries by itself and what a person should do;
- `stages`: the last run, last success, last failure, consecutive failures and stuck runs of each stage;
- free-tier usage: Gemini requests against the configured daily cap, database size against the Supabase Free
  limit, connections against `max_connections`.

It never writes. It is used by `scripts.monitor` (GitHub Actions watchdog, which adds website/API/GitHub checks)
and by the admin monitoring endpoint. Nothing here is public: the admin API requires an editorial admin.

Verification is independent of a workflow reporting its own success: a scheduled run that never started, a run
killed by a timeout or a job left `running` by a dead worker all show up here as missing or stale records.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select, text

from app.db.session import Database
from app.models.cleanup import CleanupJob
from app.models.edition import Edition
from app.models.enums import CleanupJobStatus, EditionStatus, IngestionJobStatus, IngestionJobType
from app.models.ingestion import IngestionJob
from app.models.intelligence import AiUsageDaily
from app.monitoring.failures import NEEDS_PERSON, TRANSIENT, FailureCategory, classify_failure, redact

# Supabase Free plan database size limit (supabase.com/pricing: "500 MB database size" per project).
SUPABASE_FREE_DB_BYTES = 500 * 1024 * 1024


class Severity(StrEnum):
    CRITICAL = "critical"  # the public site or the whole system is not working
    HIGH = "high"  # the weekly edition is at risk or a person must act (sign-in, repeated failure, stuck job)
    MEDIUM = "medium"  # a failure the system normally retries by itself; watch it
    LOW = "low"  # information: shown on the admin page and in the run summary, never sent as an alert

    @property
    def rank(self) -> int:
        return {"critical": 4, "high": 3, "medium": 2, "low": 1}[self.value]


@dataclass(frozen=True)
class Thresholds:
    # GitHub starts the 06:00 IST schedule up to ~21 hours late (observed Nov 2026), so a day without a run is
    # normal; two days is not.
    pipeline_stale_hours: int = 48
    # Longer than the workflow's 90-minute timeout and the 60-minute stale-job sweep: the worker is surely gone.
    stuck_job_minutes: int = 120
    edition_stuck_minutes: int = 120
    # An edition is due Monday 06:00 IST; the pipeline force-builds it by Wednesday's run. Alert after that.
    edition_missing_after_due_hours: int = 54
    # Waiting for review/approval/publication this long after it was due: a reminder (LOW).
    edition_unpublished_after_due_hours: int = 72
    repeated_failures: int = 2  # consecutive failed runs of a stage that make it HIGH
    source_failing_runs: int = 3  # consecutive failed runs of one feed before it is listed
    gmail_no_success_hours: int = 72
    gemini_usage_warn_ratio: float = 0.9
    gemini_failed_requests_warn: int = 20
    db_size_warn_ratio: float = 0.7
    db_size_high_ratio: float = 0.9
    connections_warn_ratio: float = 0.8
    lookback_days: int = 14


@dataclass
class Finding:
    key: str  # stable identity for de-duplication ("gmail-auth", "stage-failed:ranking", ...)
    severity: Severity
    component: str
    title: str
    detail: str
    action: str
    auto_retry: str  # what the system does by itself
    group: str = "db"  # which check produced it: db | http | github (an alert is closed only if re-checked)
    since: datetime | None = None

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["severity"] = self.severity.value
        out["since"] = self.since.isoformat() if self.since else None
        out["autoRetry"] = out.pop("auto_retry")  # camelCase like every other API response
        return out


# Stage key -> (label, job types). Ranking covers embeddings, semantic retrieval/verification and scoring.
STAGES: list[tuple[str, str, tuple[str, ...]]] = [
    ("collection", "News collection (RSS/Atom feeds)", (IngestionJobType.SOURCE_FETCH,)),
    ("newsletter", "TLDR newsletter (Gmail)", (IngestionJobType.NEWSLETTER_IMPORT,)),
    ("processing", "Processing, deduplication and clustering", (IngestionJobType.STORY_PROCESSING,)),
    ("analysis", "AI analysis (Gemini)", (IngestionJobType.SUMMARISATION,)),
    ("ranking", "Embeddings, semantic verification and ranking", (IngestionJobType.VERIFICATION,)),
    ("edition", "Weekly edition generation", (IngestionJobType.EDITION_GENERATION,)),
    ("cleanup", "Post-publication cleanup", (IngestionJobType.CLEANUP,)),
]

# What each stage does by itself after a failure (shown in alerts and on the admin page).
AUTO_RETRY = {
    "collection": "Each feed is collected again on the next daily run; one failing feed never stops the others.",
    "newsletter": "Retried on the next daily run, but a refused Gmail sign-in never fixes itself.",
    "processing": "Pending items stay queued and are processed on the next run (idempotent).",
    "analysis": "Unfinished stories are retried on later runs (up to AI_MAX_ATTEMPTS_PER_STORY each).",
    "ranking": "The week is ranked again incrementally on the next run (same inputs update the same row).",
    "edition": "The scheduler retries generation with backoff (edition.toml max_attempts); nothing is published.",
    "cleanup": "Failed cleanup jobs are retried with backoff (retention.toml max_retries); published data is never "
    "deleted.",
}


def job_state(status: str, started_at: datetime | None, now: datetime, error: str | None, th: Thresholds) -> str:
    """Execution state shown to people (PENDING, RUNNING, COMPLETED, FAILED, CANCELLED, SKIPPED,
    RECOVERY_REQUIRED). A job is never shown as completed because its record stopped updating."""
    if status == IngestionJobStatus.QUEUED:
        return "PENDING"
    if status == IngestionJobStatus.RUNNING:
        if started_at and now - started_at > timedelta(minutes=th.stuck_job_minutes):
            return "RECOVERY_REQUIRED"
        return "RUNNING"
    if status == IngestionJobStatus.SUCCEEDED:
        return "COMPLETED"
    if status == IngestionJobStatus.FAILED:
        return "RECOVERY_REQUIRED" if classify_failure(error) in NEEDS_PERSON else "FAILED"
    if status == IngestionJobStatus.CANCELLED:
        return "CANCELLED"
    return "SKIPPED"


@dataclass
class Report:
    checked_at: datetime
    database_ok: bool
    findings: list[Finding] = field(default_factory=list)
    stages: list[dict] = field(default_factory=list)
    recent_jobs: list[dict] = field(default_factory=list)
    gemini: list[dict] = field(default_factory=list)
    database: dict = field(default_factory=dict)
    edition: dict = field(default_factory=dict)
    cleanup: dict = field(default_factory=dict)

    @property
    def overall(self) -> str:
        worst = max((f.severity.rank for f in self.findings), default=0)
        if worst >= Severity.CRITICAL.rank:
            return "down"
        if worst >= Severity.MEDIUM.rank:
            return "degraded"
        return "ok"

    def as_dict(self) -> dict[str, Any]:
        order = sorted(self.findings, key=lambda f: (-f.severity.rank, f.key))
        return {
            "checkedAt": self.checked_at.isoformat(),
            "overall": self.overall,
            "databaseOk": self.database_ok,
            "findings": [f.as_dict() for f in order],
            "stages": self.stages,
            "recentJobs": self.recent_jobs,
            "gemini": self.gemini,
            "database": self.database,
            "edition": self.edition,
            "cleanup": self.cleanup,
        }


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _ago(now: datetime, value: datetime | None) -> str:
    if value is None:
        return "never"
    hours = (now - value).total_seconds() / 3600
    return f"{hours:.0f} hours ago" if hours >= 2 else f"{max(hours * 60, 0):.0f} minutes ago"


def _job_row(job: IngestionJob, stage: str, now: datetime, th: Thresholds) -> dict:
    duration = None
    if job.started_at and job.completed_at:
        duration = round((job.completed_at - job.started_at).total_seconds())
    details = job.details if isinstance(job.details, dict) else {}
    source = details.get("counts") if isinstance(details.get("counts"), dict) else details
    counts = {k: v for k, v in source.items() if isinstance(v, int | float) and not isinstance(v, bool)}
    category = classify_failure(job.error_summary) if job.status == IngestionJobStatus.FAILED else None
    return {
        "id": str(job.id),
        "stage": stage,
        "jobType": job.job_type,
        "sourceKey": job.source_key,
        "status": job.status,
        "state": job_state(job.status, job.started_at, now, job.error_summary, th),
        "startedAt": _iso(job.started_at),
        "completedAt": _iso(job.completed_at),
        "durationSeconds": duration,
        "attempts": job.attempt_count,
        "failureCategory": category.value if category else None,
        "error": redact(job.error_summary, limit=300),
        "counts": dict(list(counts.items())[:8]),
    }


def _mark_resolved(rows: list[dict], jobs: list[IngestionJob]) -> None:
    """A failed run that a later run of the same job and source completed is history, not an open problem:
    show it as RESOLVED ("Fixed later") so the jobs table does not keep asking for action that is no longer
    needed. A failure with no later success keeps its FAILED / RECOVERY_REQUIRED state."""
    last_success: dict[tuple[str, str | None], datetime] = {}
    for j in jobs:
        if j.status == IngestionJobStatus.SUCCEEDED and j.created_at is not None:
            key = (j.job_type, j.source_key)
            if key not in last_success or j.created_at > last_success[key]:
                last_success[key] = j.created_at
    created = {str(j.id): j.created_at for j in jobs}
    for row in rows:
        if row["status"] != IngestionJobStatus.FAILED:
            continue
        done = last_success.get((row["jobType"], row["sourceKey"]))
        at = created.get(row["id"])
        if done is not None and at is not None and done > at:
            row["state"] = "RESOLVED"


def collect_db_status(
    db: Database,
    now: datetime | None = None,
    *,
    ai_model: str | None = None,
    ai_requests_per_day: int = 0,
    edition_schedule: Any = None,
    cleanup_max_retries: int | None = None,
    thresholds: Thresholds | None = None,
) -> Report:
    """All database-backed checks. A database that cannot be reached is itself a CRITICAL finding."""
    now = now or datetime.now(UTC)
    th = thresholds or Thresholds()
    report = Report(checked_at=now, database_ok=False)
    try:
        db.ping()
    except Exception as exc:  # noqa: BLE001 - any failure means "unreachable"; only the type is reported
        report.findings.append(
            Finding(
                key="database-unreachable",
                severity=Severity.CRITICAL,
                component="Database (Supabase)",
                title="The database cannot be reached",
                detail=f"A simple query failed ({type(exc).__name__}). Every pipeline stage and the public site "
                "need the database.",
                action="Open the Supabase dashboard: check the project is not paused (free projects pause after a "
                "week without activity; click Restore) and that the DATABASE_URL secret is still correct.",
                auto_retry="Every stage retries its connection a few times, and the next scheduled run tries again.",
            )
        )
        return report
    report.database_ok = True

    # write_session is the context-manager unit of work; this block only runs SELECTs (it never writes).
    with db.write_session() as s:
        since = now - timedelta(days=th.lookback_days)
        jobs = list(
            s.scalars(
                select(IngestionJob)
                .where(IngestionJob.created_at >= since)
                .order_by(IngestionJob.created_at.desc())
                .limit(1000)
            )
        )
        _stage_checks(report, jobs, now, th)
        _gemini_checks(report, s, now, th, ai_model, ai_requests_per_day)
        _database_checks(report, s, th)
        if edition_schedule is not None:
            _edition_checks(report, s, now, th, edition_schedule)
        _cleanup_checks(report, s, now, cleanup_max_retries)
    return report


def _stage_checks(report: Report, jobs: list[IngestionJob], now: datetime, th: Thresholds) -> None:
    by_type: dict[str, list[IngestionJob]] = {}
    for job in jobs:
        by_type.setdefault(job.job_type, []).append(job)
    stage_of = {jt: key for key, _, types in STAGES for jt in types}
    report.recent_jobs = [
        _job_row(j, stage_of.get(j.job_type, j.job_type), now, th)
        for j in jobs
        if j.status != IngestionJobStatus.SKIPPED
    ][:30]
    _mark_resolved(report.recent_jobs, jobs)

    # Is the daily pipeline running at all? Collection and processing write a row on every run.
    activity = [
        j.created_at for j in jobs if j.job_type in (IngestionJobType.SOURCE_FETCH, IngestionJobType.STORY_PROCESSING)
    ]
    last_activity = max(activity, default=None)
    if last_activity is None or now - last_activity > timedelta(hours=th.pipeline_stale_hours):
        report.findings.append(
            Finding(
                key="pipeline-not-running",
                severity=Severity.HIGH,
                component="Scheduler (GitHub Actions)",
                title="The daily news pipeline has not run",
                detail=f"No collection or processing run was recorded in the last {th.pipeline_stale_hours} hours "
                f"(last one: {_ago(now, last_activity)}).",
                action="GitHub -> Actions -> 'AI//CAMPUS pipeline': check the workflow is enabled (GitHub disables "
                "schedules after 60 days without repository activity) and click 'Run workflow'.",
                auto_retry="None: if the schedule does not start, nothing runs.",
                since=last_activity,
            )
        )

    for key, label, types in STAGES:
        stage_jobs = [j for j in jobs if j.job_type in types]
        if key == "collection":
            _collection_checks(report, stage_jobs, label, now, th)
            continue
        real = [j for j in stage_jobs if j.status != IngestionJobStatus.SKIPPED]
        done = [j for j in real if j.status != IngestionJobStatus.RUNNING]
        last_success = next((j for j in done if j.status == IngestionJobStatus.SUCCEEDED), None)
        last_failure = next((j for j in done if j.status == IngestionJobStatus.FAILED), None)
        streak = 0
        for j in done:
            if j.status != IngestionJobStatus.FAILED:
                break
            streak += 1
        running = [j for j in real if j.status == IngestionJobStatus.RUNNING]
        stuck = [j for j in running if j.started_at and now - j.started_at > timedelta(minutes=th.stuck_job_minutes)]
        last = real[0] if real else (stage_jobs[0] if stage_jobs else None)
        report.stages.append(
            {
                "key": key,
                "label": label,
                "lastRun": _job_row(last, key, now, th) if last else None,
                "lastSuccessAt": _iso(last_success.completed_at if last_success else None),
                "lastFailureAt": _iso(last_failure.completed_at if last_failure else None),
                "consecutiveFailures": streak,
                "running": len(running),
                "stuck": len(stuck),
                "autoRetry": AUTO_RETRY[key],
            }
        )
        for j in stuck:
            report.findings.append(
                Finding(
                    key=f"stuck:{key}",
                    severity=Severity.HIGH,
                    component=label,
                    title=f"{label}: a run is stuck",
                    detail=f"A run started {_ago(now, j.started_at)} and never recorded completion; its worker has "
                    "stopped (the pipeline's time limit is 90 minutes).",
                    action="Nothing to undo. The next run of this stage marks it 'Abandoned' and starts cleanly. "
                    "If it keeps happening, open the latest pipeline run log in GitHub Actions.",
                    auto_retry="The next run's stale-job sweep closes it as failed (never as successful) and redoes "
                    "the work; every stage is idempotent.",
                    since=j.started_at,
                )
            )
        category = classify_failure(last_failure.error_summary) if last_failure else FailureCategory.UNKNOWN
        # A refused Gmail sign-in is reported once by _gmail_checks, with the exact fix.
        gmail_auth = key == "newsletter" and category is FailureCategory.AUTH
        if streak and last_failure is not None and not gmail_auth:
            severity = (
                Severity.HIGH
                if streak >= th.repeated_failures or category in NEEDS_PERSON or key == "edition"
                else Severity.MEDIUM
            )
            report.findings.append(
                Finding(
                    key=f"stage-failed:{key}",
                    severity=severity,
                    component=label,
                    title=f"{label} failed" + (f" {streak} times in a row" if streak > 1 else ""),
                    detail=f"Latest error ({category.value}): {redact(last_failure.error_summary, limit=300)}",
                    action=_action_for(category),
                    auto_retry=AUTO_RETRY[key],
                    since=last_failure.completed_at,
                )
            )
        if key == "newsletter":
            _gmail_checks(report, real, last_success, now, th)


def _action_for(category: FailureCategory) -> str:
    if category is FailureCategory.AUTH:
        return "A sign-in or API key was refused. Renew it (docs/HANDOVER_GUIDE.md) and update the GitHub secret."
    if category is FailureCategory.CONFIG:
        return "A setting or database migration is missing. See the run log, fix the setting, then re-run."
    if category in TRANSIENT:
        return "Usually temporary. If the next daily run also fails, open its log in GitHub Actions."
    return "Open the latest 'AI//CAMPUS pipeline' run log in GitHub Actions to see what failed."


def _collection_checks(report: Report, jobs: list[IngestionJob], label: str, now: datetime, th: Thresholds) -> None:
    per_source: dict[str, list[IngestionJob]] = {}
    for j in jobs:
        if j.status in (IngestionJobStatus.SKIPPED, IngestionJobStatus.RUNNING):
            continue
        per_source.setdefault(j.source_key or "?", []).append(j)
    failing, latest_failed = [], 0
    for source, items in per_source.items():
        streak = 0
        for j in items:
            if j.status != IngestionJobStatus.FAILED:
                break
            streak += 1
        if streak:
            latest_failed += 1
        if streak >= th.source_failing_runs:
            failing.append(source)
    real = [j for j in jobs if j.status != IngestionJobStatus.SKIPPED]
    success = next((j for j in real if j.status == IngestionJobStatus.SUCCEEDED), None)
    failure = next((j for j in real if j.status == IngestionJobStatus.FAILED), None)
    report.stages.append(
        {
            "key": "collection",
            "label": label,
            "lastRun": _job_row(real[0], "collection", now, th) if real else None,
            "lastSuccessAt": _iso(success.completed_at if success else None),
            "lastFailureAt": _iso(failure.completed_at if failure else None),
            "consecutiveFailures": 0,
            "running": sum(1 for j in jobs if j.status == IngestionJobStatus.RUNNING),
            "stuck": 0,
            "sources": len(per_source),
            "sourcesFailingNow": latest_failed,
            "autoRetry": AUTO_RETRY["collection"],
        }
    )
    if per_source and latest_failed == len(per_source):
        report.findings.append(
            Finding(
                key="collection-all-failed",
                severity=Severity.HIGH,
                component=label,
                title="Every news feed failed on the latest run",
                detail=f"All {len(per_source)} configured feeds failed. This usually means a network problem on the "
                "runner, not the feeds themselves.",
                action="Check the latest pipeline run log. If the next run also fails, check "
                "backend/config/ingestion_sources.toml.",
                auto_retry=AUTO_RETRY["collection"],
                since=failure.completed_at if failure else None,
            )
        )
    elif failing:
        # One source failing is normal and never stops the pipeline: information only, never an alert.
        report.findings.append(
            Finding(
                key="sources-failing",
                severity=Severity.LOW,
                component=label,
                title=f"{len(failing)} feed(s) failed {th.source_failing_runs}+ runs in a row",
                detail="Feeds: " + ", ".join(sorted(failing)[:10]) + ". The other feeds are collected normally.",
                action="Optional: check the feed URL still works, or disable it in "
                "backend/config/ingestion_sources.toml.",
                auto_retry=AUTO_RETRY["collection"],
            )
        )


def _gmail_checks(
    report: Report, jobs: list[IngestionJob], last_success: IngestionJob | None, now: datetime, th: Thresholds
) -> None:
    done = [j for j in jobs if j.status != IngestionJobStatus.RUNNING]
    if not done:
        return  # Gmail not configured: nothing is collected from it, nothing to report
    latest = done[0]
    if latest.status == IngestionJobStatus.FAILED and classify_failure(latest.error_summary) is FailureCategory.AUTH:
        report.findings.append(
            Finding(
                key="gmail-auth",
                severity=Severity.HIGH,
                component="Gmail (TLDR newsletter)",
                title="Gmail sign-in is being refused",
                detail="Google refused the saved Gmail sign-in (the refresh token expired or was revoked), so TLDR "
                "newsletters are not collected. Last successful import: "
                f"{_ago(now, last_success.completed_at if last_success else None)}.",
                action="Renew the Gmail token: on the PC run `python -m scripts.gmail_oauth`, then paste the new "
                "token into the GMAIL_REFRESH_TOKEN repository secret (docs/HANDOVER_GUIDE.md, 'Gmail').",
                auto_retry="None: a refused sign-in never fixes itself. RSS feeds keep working meanwhile.",
                since=latest.completed_at,
            )
        )
    elif last_success is None or (
        last_success.completed_at and now - last_success.completed_at > timedelta(hours=th.gmail_no_success_hours)
    ):
        report.findings.append(
            Finding(
                key="gmail-no-success",
                severity=Severity.MEDIUM,
                component="Gmail (TLDR newsletter)",
                title="No TLDR newsletter imported recently",
                detail=f"Last successful import: {_ago(now, last_success.completed_at if last_success else None)}.",
                action="Open the latest pipeline run log and look at the 'tldr-ai' and 'tldr-more' lines.",
                auto_retry=AUTO_RETRY["newsletter"],
            )
        )


def _gemini_checks(report, s, now, th, ai_model, requests_per_day) -> None:
    from app.intelligence.quota import quota_day  # local import: keeps this module light for the API

    rows = list(s.scalars(select(AiUsageDaily).where(AiUsageDaily.usage_date == quota_day(now))))
    for row in rows:
        limit = requests_per_day if row.model == ai_model else None
        report.gemini.append(
            {
                "model": row.model,
                "quotaDay": row.usage_date.isoformat(),
                "requests": row.requests,
                "requestsPerDayCap": limit or None,
                "inputTokens": row.input_tokens,
                "outputTokens": row.output_tokens,
                "rateLimited": row.rate_limited,
                "failedRequests": row.failed_requests,
                "quotaExhaustedUntil": _iso(row.quota_exhausted_until),
            }
        )
        if row.quota_exhausted_until and row.quota_exhausted_until > now:
            report.findings.append(
                Finding(
                    key=f"gemini-quota:{row.model}",
                    severity=Severity.MEDIUM,
                    component="Gemini",
                    title=f"Gemini daily free quota used up ({row.model})",
                    detail=f"Google reported the daily quota as exhausted; no request is sent before "
                    f"{row.quota_exhausted_until:%Y-%m-%d %H:%M} UTC (Google's midnight Pacific reset).",
                    action="Nothing now. If this happens every day, lower AI_MAX_STORIES_PER_RUN or the number of "
                    "feeds so the daily intake fits the free quota.",
                    auto_retry="Unfinished stories wait and are analysed after the reset.",
                    since=row.updated_at,
                )
            )
        elif limit and row.requests >= th.gemini_usage_warn_ratio * limit:
            report.findings.append(
                Finding(
                    key=f"gemini-near-cap:{row.model}",
                    severity=Severity.LOW,
                    component="Gemini",
                    title="Gemini usage is close to the daily cap",
                    detail=f"{row.requests} of {limit} requests used today (the app's own cap, AI_REQUESTS_PER_DAY). "
                    "Google does not report the remaining free quota.",
                    action="None needed. The app stops by itself at the cap.",
                    auto_retry="Remaining stories are analysed on the next quota day.",
                )
            )
        if row.failed_requests >= th.gemini_failed_requests_warn:
            report.findings.append(
                Finding(
                    key=f"gemini-errors:{row.model}",
                    severity=Severity.LOW,
                    component="Gemini",
                    title="Many failed Gemini requests today",
                    detail=f"{row.failed_requests} failed and {row.rate_limited} rate-limited requests today "
                    f"({row.model}). Usually Google's servers being busy (HTTP 503).",
                    action="None unless it continues for several days.",
                    auto_retry="Requests are retried with exponential backoff and jitter; stories are retried later.",
                )
            )


def _database_checks(report, s, th) -> None:
    size = s.scalar(text("SELECT pg_database_size(current_database())")) or 0
    connections = s.scalar(text("SELECT count(*) FROM pg_stat_activity")) or 0
    max_connections = int(s.scalar(text("SELECT current_setting('max_connections')")) or 0)
    jobs = s.scalar(select(func.count()).select_from(IngestionJob)) or 0
    report.database = {
        "sizeBytes": int(size),
        "freePlanLimitBytes": SUPABASE_FREE_DB_BYTES,
        "connections": int(connections),
        "maxConnections": max_connections,
        "jobRecords": int(jobs),
    }
    ratio = size / SUPABASE_FREE_DB_BYTES
    if ratio >= th.db_size_warn_ratio:
        report.findings.append(
            Finding(
                key="database-size",
                severity=Severity.HIGH if ratio >= th.db_size_high_ratio else Severity.MEDIUM,
                component="Database (Supabase)",
                title=f"Database is {ratio:.0%} of the Supabase Free size limit",
                detail=f"{size / 1048576:.0f} MB of 500 MB used. Above the limit Supabase makes the database "
                "read-only.",
                action="Check Supabase -> Reports -> Database for the largest tables; lower retention days in "
                "backend/config/retention.toml if needed.",
                auto_retry="The daily cleanup and retention passes remove expired working data.",
            )
        )
    if max_connections and connections >= th.connections_warn_ratio * max_connections:
        report.findings.append(
            Finding(
                key="database-connections",
                severity=Severity.MEDIUM,
                component="Database (Supabase)",
                title="Database connections are close to the limit",
                detail=f"{connections} of {max_connections} connections in use.",
                action="Usually temporary. If it persists, check Supabase -> Reports -> Database.",
                auto_retry="Connections are released when jobs finish (the scheduler uses no connection pool).",
            )
        )


def _edition_checks(report, s, now, th, schedule) -> None:
    from app.editions.schedule import due_at, last_complete_week

    window = last_complete_week(now, schedule)
    due = due_at(window, schedule)
    edition = s.scalar(
        select(Edition).where(Edition.week_start == window.start_date, Edition.is_demo.is_(False)).limit(1)
    )
    report.edition = {
        "weekStart": window.start_date.isoformat(),
        "dueAt": due.isoformat(),
        "status": edition.status if edition else None,
        "attempts": edition.generation_attempts if edition else 0,
        "nextAttemptAt": _iso(edition.next_attempt_at) if edition else None,
    }
    if schedule.start_week and window.start_date < schedule.start_week:
        return
    if edition is None:
        if now > due + timedelta(hours=th.edition_missing_after_due_hours):
            report.findings.append(
                Finding(
                    key=f"edition-missing:{window.start_date.isoformat()}",
                    severity=Severity.HIGH,
                    component="Weekly edition",
                    title=f"No edition was generated for the week of {window.start_date:%d %b}",
                    detail=f"It was due {due:%a %d %b %H:%M} UTC and the pipeline should have built it by Wednesday.",
                    action="GitHub -> Actions -> 'AI//CAMPUS pipeline' -> Run workflow with steps = edition, or open "
                    "/admin and use 'Generate last week’s edition'.",
                    auto_retry="Each daily run tries again while the week is within catch_up_weeks.",
                    since=due,
                )
            )
        return
    status = edition.status
    if status == EditionStatus.GENERATION_FAILED:
        report.findings.append(
            Finding(
                key=f"edition-failed:{window.start_date.isoformat()}",
                severity=Severity.HIGH,
                component="Weekly edition",
                title=f"Edition generation failed for the week of {window.start_date:%d %b}",
                detail=f"After {edition.generation_attempts} attempt(s). Next automatic attempt: "
                f"{edition.next_attempt_at:%a %d %b %H:%M} UTC."
                if edition.next_attempt_at
                else f"After {edition.generation_attempts} attempt(s); no automatic attempt is left.",
                action="Open /admin, open the edition and use 'Regenerate'. Nothing was published.",
                auto_retry=AUTO_RETRY["edition"],
                since=edition.updated_at,
            )
        )
    elif status == EditionStatus.GENERATING and now - edition.updated_at > timedelta(minutes=th.edition_stuck_minutes):
        report.findings.append(
            Finding(
                key=f"edition-stuck:{window.start_date.isoformat()}",
                severity=Severity.HIGH,
                component="Weekly edition",
                title="Edition generation is stuck",
                detail=f"The edition has been 'generating' since {_ago(now, edition.updated_at)}.",
                action="Nothing to undo. The next scheduler run detects the dead generation and retries it; or use "
                "'Regenerate' in /admin.",
                auto_retry="The scheduler treats a generation without a running job as failed and retries it.",
                since=edition.updated_at,
            )
        )
    elif status in (
        EditionStatus.DRAFT,
        EditionStatus.REVIEW_REQUIRED,
        EditionStatus.APPROVED,
    ) and now > due + timedelta(hours=th.edition_unpublished_after_due_hours):
        report.findings.append(
            Finding(
                key=f"edition-unpublished:{window.start_date.isoformat()}",
                severity=Severity.LOW,
                component="Weekly edition",
                title=f"The edition for the week of {window.start_date:%d %b} is waiting for the editor",
                detail=f"Status: {status.replace('_', ' ')}. Students see it only after it is approved and published.",
                action="Open /admin, review, approve and publish the edition.",
                auto_retry="None: approval and publication are always a person's decision.",
            )
        )


def _cleanup_checks(report, s, now, max_retries) -> None:
    rows = list(
        s.execute(select(CleanupJob.status, func.count(), func.max(CleanupJob.retry_count)).group_by(CleanupJob.status))
    )
    report.cleanup = {status: {"count": count, "maxRetries": retries} for status, count, retries in rows}
    failed = list(s.scalars(select(CleanupJob).where(CleanupJob.status == CleanupJobStatus.FAILED).limit(20)))
    if not failed:
        return
    exhausted = [j for j in failed if max_retries is not None and j.retry_count >= max_retries]
    report.findings.append(
        Finding(
            key="cleanup-failed",
            severity=Severity.HIGH if exhausted else Severity.MEDIUM,
            component="Post-publication cleanup",
            title=f"{len(failed)} cleanup job(s) failed" + (" with no automatic retry left" if exhausted else ""),
            detail="Latest error: "
            + (redact(failed[0].last_error, limit=200) or "not recorded")
            + ". Published editions, stories and audit logs are protected and never deleted by cleanup.",
            action="Open /admin/cleanup and use 'Retry' on the failed job" if exhausted else "None yet.",
            auto_retry=AUTO_RETRY["cleanup"],
            since=failed[0].last_run_at,
        )
    )
