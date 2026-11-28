"""AI//CAMPUS monitoring watchdog (Stage 4.5). Read-only: it never changes news, editions or cleanup state.

    python -m scripts.monitor check                       # print findings (dry run, nothing is sent)
    python -m scripts.monitor check --deliver             # also open/remind/close GitHub alert issues
    python -m scripts.monitor check --api-url https://API --site-url https://SITE

Runs from the "AI//CAMPUS monitor" GitHub Actions workflow (every 6 hours and after every pipeline run), so it
needs no PC and no paid service. It checks, independently of whether a workflow reported success:
- database: Supabase reachable; every stage's last run, last success, consecutive failures and stuck runs (from the
  job records each stage writes); Gmail sign-in; Gemini daily usage and quota; weekly edition generated on time;
  cleanup failures; database size against the Supabase Free limit; connections;
- http: API liveness (/health/live), API readiness (/health: the API can reach its database), the public
  editions endpoint and the website's home page (each retried before it counts as down);
- github: the pipeline workflow is enabled, its schedule actually started recently, its latest run did not fail,
  time out or get cancelled, and it is not stuck; the weekly live checks did not fail.

Alerts: CRITICAL/HIGH/MEDIUM findings become one GitHub issue each (de-duplicated, cooldown, auto-closed on
recovery; see app/monitoring/alerts.py). LOW findings are only listed. Never prints secrets.

Exit codes: 0 = checks ran (problems are reported as alerts, not as a red run, so the inbox is not flooded every
6 hours); 1 = alerts could not be delivered (the run turns red so GitHub's own failure email reaches the owner);
3 = unexpected error.
"""

import argparse
import json
import os
import random
import sys
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta

from scripts._cli import guarded

PIPELINE_WORKFLOW = "weekly-pipeline.yml"
LIVE_CHECKS_WORKFLOW = "live-checks.yml"
PIPELINE_TIMEOUT_MINUTES = 90
SCHEDULE_STALE_HOURS = 48


def _finding(**kw):
    from app.monitoring.status import Finding

    return Finding(**kw)


def _get(url: str, *, headers: dict | None = None, timeout: float = 20.0) -> tuple[int, bytes]:
    request = urllib.request.Request(url, headers={"User-Agent": "ai-campus-monitor", **(headers or {})})  # noqa: S310
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - operator-given https URL
            return response.status, response.read(500_000)
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def get_with_retry(url: str, *, attempts: int = 3, base_delay: float = 5.0, sleep=time.sleep, getter=_get):
    """GET with retries for network errors and 5xx (exponential backoff with jitter). A 4xx is final."""
    last: tuple[int, str] = (0, "not tried")
    for attempt in range(attempts):
        try:
            status, body = getter(url)
            if status < 500:
                return status, body, None
            last = (status, f"HTTP {status}")
        except Exception as exc:  # noqa: BLE001 - only the type is reported (messages may contain hosts)
            last = (0, type(exc).__name__)
        if attempt < attempts - 1:
            sleep(base_delay * (2**attempt) * random.uniform(0.5, 1.5))  # noqa: S311 - jitter, not security
    return last[0], b"", last[1]


def http_checks(api: str | None, site: str | None, findings: list, *, getter=_get, sleep=time.sleep) -> bool:
    """Returns True when the checks ran (both URLs known)."""
    from app.monitoring.status import Severity

    if not api or not site:
        print("[SKIP] http: API_URL / SITE_URL repository variables are not set")
        return False
    api, site = api.rstrip("/"), site.rstrip("/")

    def fetch(url):
        return get_with_retry(url, sleep=sleep, getter=getter)

    status, body, error = fetch(f"{api}/api/v1/health/live")
    live_ok = status == 200 and b'"ok"' in body
    print(f"[{'PASS' if live_ok else 'FAIL'}] api.live: {error or status}")
    if not live_ok:
        findings.append(
            _finding(
                key="api-down",
                severity=Severity.CRITICAL,
                component="Backend API (Vercel)",
                title="The AI//CAMPUS API is not responding",
                detail=f"GET /api/v1/health/live failed 3 times ({error or f'HTTP {status}'}). The website cannot "
                "load editions.",
                action="Open Vercel -> project dgu-news-bulletin-bk83 -> Deployments: check the latest deployment "
                "is Ready, and Logs for errors. Redeploy the last good deployment if needed.",
                auto_retry="Checked again every 6 hours; Vercel restarts failed functions by itself.",
                group="http",
            )
        )
    else:
        status, body, error = fetch(f"{api}/api/v1/health")
        ready = status == 200 and b'"database":"ok"' in body.replace(b" ", b"")
        print(f"[{'PASS' if ready else 'FAIL'}] api.ready: {error or status}")
        if not ready:
            findings.append(
                _finding(
                    key="api-not-ready",
                    severity=Severity.CRITICAL,
                    component="Backend API (Vercel)",
                    title="The API is running but cannot reach the database",
                    detail=f"GET /api/v1/health answered {error or f'HTTP {status}'}: the API's database connection "
                    "is failing, so the public site shows no editions.",
                    action="Check the DATABASE_URL environment variable of the Vercel API project and that the "
                    "Supabase project is not paused.",
                    auto_retry="Each request reconnects; checked again every 6 hours.",
                    group="http",
                )
            )
        status, body, error = fetch(f"{api}/api/v1/editions?pageSize=1")
        ok = status == 200 and b'"items"' in body
        print(f"[{'PASS' if ok else 'FAIL'}] api.editions: {error or status}")
        if not ok and ready:
            findings.append(
                _finding(
                    key="api-editions",
                    severity=Severity.HIGH,
                    component="Backend API (Vercel)",
                    title="The public editions list is failing",
                    detail=f"GET /api/v1/editions answered {error or f'HTTP {status}'} although the API is healthy.",
                    action="Open Vercel -> API project -> Logs and look for errors on /api/v1/editions.",
                    auto_retry="None beyond the next check.",
                    group="http",
                )
            )
    status, body, error = fetch(site + "/")
    site_ok = status == 200 and b"<html" in body.lower()
    print(f"[{'PASS' if site_ok else 'FAIL'}] site.home: {error or status}")
    if not site_ok:
        findings.append(
            _finding(
                key="site-down",
                severity=Severity.CRITICAL,
                component="Website (Vercel)",
                title="The AI//CAMPUS website is not loading",
                detail=f"GET / failed 3 times ({error or f'HTTP {status}'}).",
                action="Open Vercel -> project dgu-news-bulletin -> Deployments and check the latest deployment.",
                auto_retry="Checked again every 6 hours.",
                group="http",
            )
        )
    return True


def _parse_time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if value else None


def github_checks(repository: str | None, token: str | None, now: datetime, findings: list, *, call=None) -> bool:
    """Workflow state and run history through the GitHub REST API (read-only, the workflow's GITHUB_TOKEN)."""
    from app.monitoring.status import Severity

    if not repository or not token:
        print("[SKIP] github: GITHUB_REPOSITORY / GITHUB_TOKEN not available (only inside GitHub Actions)")
        return False

    def default_call(path):
        status, body = _get(
            f"https://api.github.com/repos/{repository}{path}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"},
        )
        if status != 200:
            raise RuntimeError(f"GitHub API HTTP {status}")
        return json.loads(body)

    call = call or default_call
    base = f"https://github.com/{repository}/actions/workflows/"
    workflow = call(f"/actions/workflows/{PIPELINE_WORKFLOW}")
    state = workflow.get("state")
    print(f"[{'PASS' if state == 'active' else 'FAIL'}] github.pipeline_enabled: {state}")
    if state != "active":
        findings.append(
            _finding(
                key="schedule-disabled",
                severity=Severity.CRITICAL,
                component="Scheduler (GitHub Actions)",
                title="The daily pipeline schedule is switched off",
                detail=f"GitHub reports the pipeline workflow as '{state}'. GitHub turns schedules off after 60 days "
                "without repository activity. Nothing is collected and no edition is generated.",
                action=f"Open {base}{PIPELINE_WORKFLOW} and click 'Enable workflow', then 'Run workflow' once.",
                auto_retry="None: a disabled schedule never starts by itself.",
                group="github",
            )
        )
    runs = call(f"/actions/workflows/{PIPELINE_WORKFLOW}/runs?per_page=20").get("workflow_runs", [])
    scheduled = [r for r in runs if r.get("event") == "schedule"]
    last_scheduled = _parse_time(scheduled[0]["created_at"]) if scheduled else None
    fresh = last_scheduled is not None and now - last_scheduled <= timedelta(hours=SCHEDULE_STALE_HOURS)
    print(f"[{'PASS' if fresh else 'FAIL'}] github.schedule_started: {last_scheduled or 'never'}")
    if state == "active" and not fresh:
        findings.append(
            _finding(
                key="schedule-not-starting",
                severity=Severity.HIGH,
                component="Scheduler (GitHub Actions)",
                title="The daily schedule has not started a run recently",
                detail=f"The last scheduled pipeline run was created {last_scheduled or 'never'} (UTC); a run is "
                f"expected every day (GitHub often starts it hours late, but not {SCHEDULE_STALE_HOURS}+ hours).",
                action=f"Open {base}{PIPELINE_WORKFLOW}, click 'Run workflow' to catch up, and check "
                "githubstatus.com for an Actions incident.",
                auto_retry="The next scheduled run catches up on everything that was missed.",
                group="github",
                since=last_scheduled,
            )
        )
    completed = [r for r in runs if r.get("status") == "completed"]
    bad = {"failure", "timed_out", "cancelled", "startup_failure"}
    streak = 0
    for r in completed:
        if r.get("conclusion") not in bad:
            break
        streak += 1
    if completed:
        latest = completed[0]
        conclusion = latest.get("conclusion")
        started, ended = _parse_time(latest.get("run_started_at")), _parse_time(latest.get("updated_at"))
        minutes = (ended - started).total_seconds() / 60 if started and ended else 0
        print(f"[{'FAIL' if conclusion in bad else 'PASS'}] github.pipeline_last_run: {conclusion}, {minutes:.0f} min")
        if conclusion in bad:
            findings.append(
                _finding(
                    key="pipeline-run-failed",
                    severity=Severity.HIGH if streak >= 2 else Severity.MEDIUM,
                    component="Scheduler (GitHub Actions)",
                    title="The latest pipeline run "
                    + {"timed_out": "timed out", "cancelled": "was cancelled"}.get(conclusion, "failed")
                    + (f" ({streak} runs in a row)" if streak >= 2 else ""),
                    detail=f"Run #{latest.get('run_number')} ended '{conclusion}' after {minutes:.0f} minutes. The "
                    "failed step's name is in the run log; job details are on /admin/monitoring.",
                    action=f"Open {latest.get('html_url')} and read the red step. Every stage is safe to re-run: "
                    "click 'Re-run jobs'.",
                    auto_retry="The next daily run redoes unfinished work (stages are idempotent).",
                    group="github",
                    since=ended,
                )
            )
        elif minutes >= PIPELINE_TIMEOUT_MINUTES * 0.85:
            findings.append(
                _finding(
                    key="pipeline-slow",
                    severity=Severity.LOW,
                    component="Scheduler (GitHub Actions)",
                    title="The pipeline run is close to its time limit",
                    detail=f"The latest run took {minutes:.0f} of {PIPELINE_TIMEOUT_MINUTES} minutes.",
                    action="None now. If it grows, lower RANKING_MAX_EVALUATIONS_PER_RUN in the workflow.",
                    auto_retry="A run that times out is redone by the next daily run.",
                    group="github",
                )
            )
    for r in runs:
        if r.get("status") in ("in_progress", "queued", "waiting"):
            started = _parse_time(r.get("run_started_at") or r.get("created_at"))
            if started and now - started > timedelta(minutes=PIPELINE_TIMEOUT_MINUTES + 30):
                findings.append(
                    _finding(
                        key="pipeline-run-stuck",
                        severity=Severity.HIGH,
                        component="Scheduler (GitHub Actions)",
                        title="A pipeline run has been running far longer than its time limit",
                        detail=f"Run #{r.get('run_number')} started {started:%d %b %H:%M} UTC and is still "
                        f"'{r.get('status')}'.",
                        action=f"Open {r.get('html_url')} and click 'Cancel workflow'; the next run recovers.",
                        auto_retry="GitHub normally cancels it at the 90-minute limit.",
                        group="github",
                        since=started,
                    )
                )
    live = call(f"/actions/workflows/{LIVE_CHECKS_WORKFLOW}/runs?per_page=5&status=completed").get("workflow_runs", [])
    if live and live[0].get("conclusion") in bad:
        findings.append(
            _finding(
                key="live-checks-failed",
                severity=Severity.MEDIUM,
                component="Live checks (GitHub Actions)",
                title="The latest live checks run failed",
                detail=f"Run #{live[0].get('run_number')} ended '{live[0].get('conclusion')}'. A [FAIL] line in its "
                "log names the broken integration (database, Gemini, Gmail, API, website or security).",
                action=f"Open {live[0].get('html_url')} and read the [FAIL] lines.",
                auto_retry="Runs again every Monday; you can also run it by hand.",
                group="github",
            )
        )
    return True


def summary_markdown(report, findings, groups) -> str:
    from app.monitoring.status import Severity

    icons = {"critical": "🟥", "high": "🟧", "medium": "🟨", "low": "⬜"}
    worst = max((f.severity.rank for f in findings), default=0)
    overall = "DOWN" if worst >= Severity.CRITICAL.rank else "DEGRADED" if worst >= Severity.MEDIUM.rank else "OK"
    lines = [f"## AI//CAMPUS monitor: {overall}", "", f"Checked: {', '.join(sorted(groups)) or 'nothing'}", ""]
    if findings:
        lines += ["| Severity | Problem | Component |", "|---|---|---|"]
        for f in sorted(findings, key=lambda f: -f.severity.rank):
            lines.append(f"| {icons[f.severity.value]} {f.severity.value.upper()} | {f.title} | {f.component} |")
    else:
        lines.append("No problems found.")
    if report and report.stages:
        lines += ["", "| Stage | Last run | Last success | Failures in a row |", "|---|---|---|---|"]
        for st in report.stages:
            last = st["lastRun"]
            lines.append(
                f"| {st['label']} | {(last or {}).get('state', '—')} {(last or {}).get('startedAt') or ''} "
                f"| {st['lastSuccessAt'] or 'never'} | {st['consecutiveFailures']} |"
            )
    return "\n".join(lines) + "\n"


def cmd_check(args) -> int:
    from app.core.config import get_settings
    from app.db.session import Database
    from app.monitoring import alerts
    from app.monitoring.service import build_status

    now = datetime.now(UTC)
    settings = get_settings()
    findings, groups, report = [], set(), None
    if settings.sqlalchemy_url() is not None:
        db = Database(settings)
        try:
            report = build_status(settings, db, now)
        finally:
            db.dispose()
        findings.extend(report.findings)
        if report.database_ok:
            groups.add("db")
    else:
        print("[SKIP] db: DATABASE_URL is not set")
    if http_checks(args.api_url or os.environ.get("API_URL"), args.site_url or os.environ.get("SITE_URL"), findings):
        groups.add("http")
    token = os.environ.get("GITHUB_TOKEN")
    repository = os.environ.get("GITHUB_REPOSITORY")
    try:
        if github_checks(repository, token, now, findings):
            groups.add("github")
    except Exception as exc:  # noqa: BLE001 - GitHub API trouble must not hide the other checks
        print(f"[SKIP] github: could not read workflow runs ({type(exc).__name__})")

    for f in sorted(findings, key=lambda f: -f.severity.rank):
        print(f"[{f.severity.value.upper()}] {f.key}: {f.title}")
    print(f"\n{len(findings)} finding(s). CRITICAL/HIGH/MEDIUM become GitHub alert issues; LOW is listed only.")
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as fh:
            fh.write(summary_markdown(report, findings, groups))

    if not args.deliver:
        print("Dry run: no alert issue was opened, updated or closed (use --deliver).")
        return 0
    if not token or not repository:
        print("Cannot deliver alerts: GITHUB_TOKEN / GITHUB_REPOSITORY are not set.", file=sys.stderr)
        return 1
    client = alerts.GitHubIssues(repository, token)
    try:
        result = alerts.plan(findings, client.open_alerts(), groups, now)
        server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
        run_id = os.environ.get("GITHUB_RUN_ID")
        run_url = f"{server}/{repository}/actions/runs/{run_id}" if run_id else None
        counts = alerts.deliver(client, result, now, run_url=run_url, mention=os.environ.get("GITHUB_REPOSITORY_OWNER"))
    except Exception as exc:  # noqa: BLE001
        print(
            f"Alerts could not be delivered ({type(exc).__name__}); failing the run so GitHub emails the owner.",
            file=sys.stderr,
        )
        return 1
    print(
        f"Alerts: {counts['created']} opened, {counts['reminded']} reminded, {counts['closed']} closed, "
        f"{counts['deferred']} deferred to the next run."
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="scripts.monitor", description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    check = sub.add_parser("check", help="run every configured check")
    check.add_argument("--deliver", action="store_true", help="open/remind/close GitHub alert issues")
    check.add_argument("--api-url")
    check.add_argument("--site-url")
    args = parser.parse_args()
    return cmd_check(args)


if __name__ == "__main__":
    sys.exit(guarded(main, "Monitoring"))
