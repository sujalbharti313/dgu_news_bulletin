"""Stage 4.5 alert delivery: one GitHub issue per problem, in this repository. Free, and needs no new account.

Why GitHub issues: the repository owner already receives GitHub's email notifications (that is how failed runs are
reported today), issues are free on public repositories, and an issue is a natural de-duplication key: while a
problem lasts there is exactly one open issue for it, and it is closed automatically when the problem is gone.

Rules (pure function `plan`, so they are unit-tested without GitHub):
- Only CRITICAL, HIGH and MEDIUM findings become issues. LOW findings appear only in the run summary and on the
  admin monitoring page.
- De-duplication: an issue carries a hidden marker with the finding's key. A finding whose issue is already open
  never opens a second one.
- Cooldown: while a problem lasts, the open issue gets at most one reminder comment per cooldown period
  (CRITICAL 12 h, HIGH 24 h, MEDIUM 72 h), or immediately when the severity rises.
- Recovery: when a check runs and the finding is gone, the issue is closed with a "recovered" comment. A finding
  whose check could not run this time (e.g. the database was unreachable) is left as it is, never closed.
- Budget: at most `max_new` new issues and `max_comments` comments per run, so a bad day cannot flood the inbox.
- Only issues created by the workflow's own bot account and carrying the monitoring label are ever touched.

The repository is public, so issue text is public: it contains only finding titles, safe error lines (already
free of secrets, then passed through `redact` again), times and instructions. Never tokens, emails or contents.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from app.monitoring.failures import redact
from app.monitoring.status import Finding, Severity

LABEL = "monitoring-alert"
BOT_LOGINS = frozenset({"github-actions[bot]"})
ALERT_SEVERITIES = frozenset({Severity.CRITICAL, Severity.HIGH, Severity.MEDIUM})
COOLDOWN = {
    Severity.CRITICAL: timedelta(hours=12),
    Severity.HIGH: timedelta(hours=24),
    Severity.MEDIUM: timedelta(hours=72),
}
_MARKER = re.compile(
    r"<!-- ai-campus-alert key=(?P<key>[^\s]+) group=(?P<group>[a-z]+) severity=(?P<severity>[a-z]+) "
    r"notified=(?P<notified>[0-9T:.+\-Z]+) -->"
)


@dataclass
class OpenAlert:
    number: int
    key: str
    group: str
    severity: Severity
    notified: datetime
    body: str


@dataclass
class Plan:
    create: list[Finding] = field(default_factory=list)
    remind: list[tuple[OpenAlert, Finding]] = field(default_factory=list)
    close: list[OpenAlert] = field(default_factory=list)
    unchanged: list[OpenAlert] = field(default_factory=list)
    deferred: list[Finding] = field(default_factory=list)  # over budget this run; delivered next run


def marker(finding: Finding, notified: datetime) -> str:
    return (
        f"<!-- ai-campus-alert key={finding.key} group={finding.group} severity={finding.severity.value} "
        f"notified={notified.astimezone(UTC).isoformat()} -->"
    )


def parse_open_alert(number: int, body: str | None) -> OpenAlert | None:
    match = _MARKER.search(body or "")
    if not match:
        return None
    try:
        severity = Severity(match["severity"])
        notified = datetime.fromisoformat(match["notified"])
    except ValueError:
        return None
    return OpenAlert(number, match["key"], match["group"], severity, notified, body or "")


def plan(
    findings: list[Finding],
    open_alerts: list[OpenAlert],
    checked_groups: set[str],
    now: datetime,
    *,
    max_new: int = 5,
    max_comments: int = 5,
) -> Plan:
    result = Plan()
    wanted = {f.key: f for f in findings if f.severity in ALERT_SEVERITIES}
    by_key: dict[str, OpenAlert] = {}
    for alert in sorted(open_alerts, key=lambda a: a.number):
        if alert.key in by_key:  # a duplicate from an earlier failure: close the newer one
            result.close.append(alert)
            continue
        by_key[alert.key] = alert
    comments = 0
    for key, alert in by_key.items():
        finding = wanted.get(key)
        if finding is None:
            if alert.group in checked_groups:
                result.close.append(alert)
            else:
                result.unchanged.append(alert)
            continue
        escalated = finding.severity.rank > alert.severity.rank
        due = now - alert.notified >= COOLDOWN[finding.severity]
        if (escalated or due) and comments < max_comments:
            result.remind.append((alert, finding))
            comments += 1
        else:
            result.unchanged.append(alert)
    new = [f for k, f in wanted.items() if k not in by_key]
    new.sort(key=lambda f: (-f.severity.rank, f.key))
    result.create, result.deferred = new[:max_new], new[max_new:]
    return result


def _ist(moment: datetime) -> str:
    ist = moment.astimezone(UTC) + timedelta(hours=5, minutes=30)
    return f"{ist:%a %d %b %Y, %H:%M} IST ({moment.astimezone(UTC):%H:%M} UTC)"


def issue_title(finding: Finding) -> str:
    return f"[{finding.severity.value.upper()}] {redact(finding.title, limit=200)}"


def issue_body(finding: Finding, now: datetime, *, run_url: str | None, mention: str | None) -> str:
    lines = [
        f"**Severity:** {finding.severity.value.upper()}  ",
        f"**Component:** {finding.component}  ",
        f"**Detected:** {_ist(now)}" + (f"  \n**Problem since:** {_ist(finding.since)}" if finding.since else ""),
        "",
        "### What happened",
        redact(finding.detail, limit=1200) or "",
        "",
        "### Does the system retry by itself?",
        redact(finding.auto_retry, limit=600) or "",
        "",
        "### What to do",
        redact(finding.action, limit=800) or "",
        "",
        "This issue is managed by the monitoring workflow: it gets at most one reminder per "
        f"{int(COOLDOWN[finding.severity].total_seconds() // 3600)} hours while the problem lasts and is closed "
        "automatically when it is gone. See docs/MONITORING.md.",
    ]
    if run_url:
        lines.append(f"\nDetected by monitoring run: {run_url}")
    if mention and finding.severity.rank >= Severity.HIGH.rank:
        lines.append(f"\ncc @{mention}")
    lines.append("\n" + marker(finding, now))
    return "\n".join(lines)


def reminder_comment(finding: Finding, now: datetime, *, escalated: bool, run_url: str | None) -> str:
    head = "Severity raised to" if escalated else "Still happening:"
    text = f"{head} **{finding.severity.value.upper()}** at {_ist(now)}.\n\n{redact(finding.detail, limit=1200)}"
    return text + (f"\n\nMonitoring run: {run_url}" if run_url else "")


def recovered_comment(now: datetime, run_url: str | None) -> str:
    text = f"Recovered: the monitoring check passed at {_ist(now)}. Closing automatically."
    return text + (f"\n\nMonitoring run: {run_url}" if run_url else "")


def updated_body(alert: OpenAlert, finding: Finding, now: datetime) -> str:
    body = _MARKER.sub("", alert.body).rstrip()
    return body + "\n\n" + marker(finding, now)


class GitHubIssues:
    """Minimal GitHub REST client for the workflow's GITHUB_TOKEN (permissions: issues: write)."""

    def __init__(self, repository: str, token: str, api: str = "https://api.github.com", timeout: float = 20.0):
        self.base = f"{api}/repos/{repository}"
        self.token = token
        self.timeout = timeout

    def _call(self, method: str, path: str, body: dict | None = None):
        request = urllib.request.Request(  # noqa: S310 - fixed https://api.github.com base
            self.base + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "ai-campus-monitor",
                **({"Content-Type": "application/json"} if body is not None else {}),
            },
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310 - fixed https host
            data = response.read()
        return json.loads(data) if data else None

    def ensure_label(self) -> None:
        try:
            self._call("POST", "/labels", {"name": LABEL, "color": "65176A", "description": "AI//CAMPUS monitoring"})
        except urllib.error.HTTPError as exc:
            if exc.code != 422:  # 422 = the label already exists
                raise

    def open_alerts(self) -> list[OpenAlert]:
        alerts = []
        for page in range(1, 4):
            items = self._call("GET", f"/issues?state=open&labels={LABEL}&per_page=100&page={page}") or []
            for item in items:
                if "pull_request" in item or (item.get("user") or {}).get("login") not in BOT_LOGINS:
                    continue
                alert = parse_open_alert(item["number"], item.get("body"))
                if alert:
                    alerts.append(alert)
            if len(items) < 100:
                break
        return alerts

    def create(self, title: str, body: str) -> int:
        return self._call("POST", "/issues", {"title": title, "body": body, "labels": [LABEL]})["number"]

    def comment(self, number: int, body: str) -> None:
        self._call("POST", f"/issues/{number}/comments", {"body": body})

    def update(self, number: int, *, title: str | None = None, body: str | None = None) -> None:
        payload = {k: v for k, v in {"title": title, "body": body}.items() if v is not None}
        self._call("PATCH", f"/issues/{number}", payload)

    def close(self, number: int) -> None:
        self._call("PATCH", f"/issues/{number}", {"state": "closed", "state_reason": "completed"})


def deliver(client, result: Plan, now: datetime, *, run_url: str | None, mention: str | None) -> dict:
    """Apply a plan. Returns counts; raises on the first GitHub error so the run turns red (GitHub's own failure
    email is then the fallback notification)."""
    counts = {"created": 0, "reminded": 0, "closed": 0, "deferred": len(result.deferred)}
    if result.create:
        client.ensure_label()
    for finding in result.create:
        client.create(issue_title(finding), issue_body(finding, now, run_url=run_url, mention=mention))
        counts["created"] += 1
    for alert, finding in result.remind:
        escalated = finding.severity.rank > alert.severity.rank
        client.comment(alert.number, reminder_comment(finding, now, escalated=escalated, run_url=run_url))
        client.update(
            alert.number,
            title=issue_title(finding) if escalated else None,
            body=updated_body(alert, finding, now),
        )
        counts["reminded"] += 1
    for alert in result.close:
        client.comment(alert.number, recovered_comment(now, run_url))
        client.close(alert.number)
        counts["closed"] += 1
    return counts
