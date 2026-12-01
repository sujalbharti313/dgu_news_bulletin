"""Stage 4.5 monitoring and reliability: failure classification, secret redaction, job states, alert de-duplication
and cooldown, the GitHub/HTTP watchdog checks, connection retry with backoff, the database-backed status report and
the admin monitoring API. Simulated failures only: no network, no real alerts, no Supabase; DB tests roll back."""

import io
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select

from app.core.logging import JsonFormatter, RedactingFormatter
from app.db.session import Database, install_connect_retry, is_transient_connect_error
from app.main import create_app
from app.models import IngestionJob
from app.models.cleanup import CleanupJob
from app.models.intelligence import AiUsageDaily
from app.monitoring import alerts
from app.monitoring.failures import FailureCategory, classify_failure, redact
from app.monitoring.status import Finding, Severity, Thresholds, collect_db_status, job_state
from scripts import monitor
from tests.conftest import make_settings
from tests.edition_helpers import SavepointDatabase, edition_config, seed_admins
from tests.test_edition_admin_api import AUTH, INGESTION_TOKEN, STRANGER, FakeVerifier

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=UTC)
GMAIL_REFUSED = (
    "Google rejected the Gmail refresh token or client (revoked, expired or wrong client). "
    "Run `python -m scripts.gmail_oauth` again."
)

# ------------------------------------------------------------------------------------------- classification


@pytest.mark.parametrize(
    ("summary", "category"),
    [
        (GMAIL_REFUSED, FailureCategory.AUTH),
        ("Gmail denied access (check the gmail.readonly scope and API enablement).", FailureCategory.AUTH),
        ("The Gemini API key was rejected.", FailureCategory.AUTH),
        ("The Gemini daily quota is used up (429).", FailureCategory.QUOTA),
        ("The Gemini rate limit was reached.", FailureCategory.RATE_LIMIT),
        (
            "Abandoned: still running after 60 minutes (the process probably crashed or was stopped).",
            FailureCategory.INTERRUPTED,
        ),
        ("Unexpected error (OperationalError). See logs.", FailureCategory.DATABASE),
        ("Request timed out after 30 s", FailureCategory.TIMEOUT),
        ("Gemini answered HTTP 503 (server busy).", FailureCategory.NETWORK),
        ("The ranking configuration is invalid.", FailureCategory.CONFIG),
        ("Feed could not be parsed.", FailureCategory.SOURCE),
        ("Something odd", FailureCategory.UNKNOWN),
        (None, FailureCategory.UNKNOWN),
    ],
)
def test_failure_classification(summary, category):
    assert classify_failure(summary) is category


SECRETS = [
    "postgresql://postgres.abc:SuperSecretPw1@aws-0-ap-south-1.pooler.supabase.com:5432/postgres",
    "Authorization: Bearer abcdefghijklmnopqrstuvwxyz012345",
    "key AIzaSyA1234567890abcdefghijklmnopqrstu",
    "GOCSPX-abcdefghijklmnop12345",
    "1//0gabcdefghijklmnopqrstuvwxyz0123456789",
    "ya29.a0AfH6SMBabcdefghijklmnopqrstuvwxyz",
    "sb_secret_abcdefghijklmnop",
    "ghp_abcdefghijklmnopqrstuvwxyz0123456789",
    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.c2lnbmF0dXJlc2lnbmF0dXJl",
    "client_secret=topsecretvalue",
    "refresh_token: 1abcdefgh",
]


@pytest.mark.parametrize("secret", SECRETS)
def test_redaction_removes_credentials(secret):
    out = redact(f"error while connecting: {secret} (retrying)")
    for fragment in (
        "SuperSecretPw1",
        "abcdefghijklmnopqrstuvwxyz0123",
        "AIzaSyA123",
        "GOCSPX-abc",
        "1//0gabc",
        "ya29.a0",
        "sb_secret_abc",
        "ghp_abc",
        "eyJhbGciOiJIUzI1NiJ9.eyJ",
        "topsecretvalue",
        "1abcdefgh",
    ):
        assert fragment not in out
    assert "error while connecting" in out


def test_redaction_hides_emails_and_caps_length():
    assert redact("signed in as editor@example.com") == "signed in as [email]"
    assert len(redact("x" * 5000, limit=100)) == 100
    assert redact(None) is None


def test_log_formatters_redact_secrets_and_tracebacks():
    record = logging.LogRecord(
        "app.test", logging.ERROR, __file__, 1, "connect failed: %s", ("postgresql://u:pw123456@host/db",), None
    )
    assert "pw123456" not in RedactingFormatter("%(message)s").format(record)
    try:
        raise RuntimeError("token=abcdef123456 leaked")
    except RuntimeError:
        import sys

        record.exc_info = sys.exc_info()
    payload = json.loads(JsonFormatter().format(record))
    assert "pw123456" not in payload["message"]
    assert "abcdef123456" not in payload["exception"]


# ---------------------------------------------------------------------------------------------- job states


def test_job_states_never_turn_a_silent_job_into_success():
    th = Thresholds()
    assert job_state("queued", None, NOW, None, th) == "PENDING"
    assert job_state("running", NOW - timedelta(minutes=10), NOW, None, th) == "RUNNING"
    assert job_state("running", NOW - timedelta(hours=5), NOW, None, th) == "RECOVERY_REQUIRED"
    assert job_state("succeeded", NOW, NOW, None, th) == "COMPLETED"
    assert job_state("failed", NOW, NOW, "HTTP 503", th) == "FAILED"
    assert job_state("failed", NOW, NOW, GMAIL_REFUSED, th) == "RECOVERY_REQUIRED"
    assert job_state("cancelled", NOW, NOW, None, th) == "CANCELLED"
    assert job_state("skipped", NOW, NOW, None, th) == "SKIPPED"


# ------------------------------------------------------------------------------------------------- alerting


def finding(key="gmail-auth", severity=Severity.HIGH, group="db", title="Gmail sign-in is being refused"):
    return Finding(
        key=key,
        severity=severity,
        component="Gmail",
        title=title,
        detail="detail",
        action="do x",
        auto_retry="none",
        group=group,
    )


def open_alert(number, key, severity=Severity.HIGH, group="db", notified=NOW - timedelta(hours=1)):
    body = "text\n" + alerts.marker(finding(key, severity, group), notified)
    alert = alerts.parse_open_alert(number, body)
    assert alert is not None
    return alert


def test_new_problem_opens_one_issue_and_low_findings_never_alert():
    p = alerts.plan([finding(), finding("sources-failing", Severity.LOW)], [], {"db"}, NOW)
    assert [f.key for f in p.create] == ["gmail-auth"]
    assert not p.remind and not p.close


def test_open_issue_is_not_duplicated_within_cooldown():
    p = alerts.plan([finding()], [open_alert(7, "gmail-auth")], {"db"}, NOW)
    assert not p.create and not p.remind and [a.number for a in p.unchanged] == [7]


def test_reminder_after_cooldown_and_immediately_on_escalation():
    stale = open_alert(7, "gmail-auth", notified=NOW - timedelta(hours=25))
    assert [a.number for a, _ in alerts.plan([finding()], [stale], {"db"}, NOW).remind] == [7]
    medium = open_alert(8, "stage-failed:ranking", Severity.MEDIUM)
    p = alerts.plan([finding("stage-failed:ranking", Severity.HIGH)], [medium], {"db"}, NOW)
    assert [a.number for a, _ in p.remind] == [8]
    # MEDIUM cooldown is 72 hours: 25 hours later there is still no reminder.
    p = alerts.plan(
        [finding("x", Severity.MEDIUM)],
        [open_alert(9, "x", Severity.MEDIUM, notified=NOW - timedelta(hours=25))],
        {"db"},
        NOW,
    )
    assert not p.remind


def test_recovery_closes_only_when_the_check_ran():
    alert = open_alert(7, "api-down", Severity.CRITICAL, group="http")
    assert [a.number for a in alerts.plan([], [alert], {"http", "db"}, NOW).close] == [7]
    p = alerts.plan([], [alert], {"db"}, NOW)  # website/API not checked this time: leave it open
    assert not p.close and [a.number for a in p.unchanged] == [7]


def test_alert_budget_and_duplicate_issues():
    many = [finding(f"k{i}", Severity.MEDIUM) for i in range(8)] + [finding("crit", Severity.CRITICAL)]
    p = alerts.plan(many, [], {"db"}, NOW, max_new=5)
    assert len(p.create) == 5 and p.create[0].key == "crit" and len(p.deferred) == 4
    dup = alerts.plan([finding()], [open_alert(3, "gmail-auth"), open_alert(9, "gmail-auth")], {"db"}, NOW)
    assert [a.number for a in dup.close] == [9] and not dup.create


def test_issue_text_is_safe_and_mentions_owner_only_for_high_and_above():
    leaky = Finding(
        key="k",
        severity=Severity.HIGH,
        component="DB",
        title="t",
        detail="failed: postgresql://u:hunter22pw@db/x for admin@example.com",
        action="a",
        auto_retry="r",
    )
    body = alerts.issue_body(leaky, NOW, run_url="https://github.com/o/r/actions/runs/1", mention="owner")
    assert "hunter22pw" not in body and "admin@example.com" not in body
    assert "cc @owner" in body and "IST" in body and alerts.parse_open_alert(1, body).key == "k"
    leaky.severity = Severity.MEDIUM
    assert "cc @" not in alerts.issue_body(leaky, NOW, run_url=None, mention="owner")
    assert alerts.issue_title(finding()) == "[HIGH] Gmail sign-in is being refused"


class FakeIssues:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    def ensure_label(self):
        self.calls.append(("label",))

    def create(self, title, body):
        if self.fail:
            raise RuntimeError("HTTP 403")
        self.calls.append(("create", title))
        return 1

    def comment(self, number, body):
        self.calls.append(("comment", number, body.split()[0]))

    def update(self, number, *, title=None, body=None):
        self.calls.append(("update", number, title))

    def close(self, number):
        self.calls.append(("close", number))


def test_deliver_applies_the_plan_and_raises_on_github_errors():
    p = alerts.plan(
        [finding(), finding("stage-failed:ranking", Severity.HIGH)],
        [open_alert(4, "stage-failed:ranking", Severity.MEDIUM), open_alert(5, "api-down", group="db")],
        {"db"},
        NOW,
    )
    client = FakeIssues()
    counts = alerts.deliver(client, p, NOW, run_url=None, mention="owner")
    assert counts == {"created": 1, "reminded": 1, "closed": 1, "deferred": 0}
    assert ("close", 5) in client.calls and ("comment", 5, "Recovered:") in client.calls
    assert ("update", 4, "[HIGH] Gmail sign-in is being refused") in client.calls
    with pytest.raises(RuntimeError):
        alerts.deliver(
            FakeIssues(fail=True), alerts.plan([finding()], [], {"db"}, NOW), NOW, run_url=None, mention=None
        )


def test_only_bot_created_labelled_issues_are_managed(monkeypatch):
    client = alerts.GitHubIssues("o/r", "token")
    body = "x " + alerts.marker(finding(), NOW)
    pages = [
        [
            {"number": 1, "body": body, "user": {"login": "github-actions[bot]"}},
            {"number": 2, "body": body, "user": {"login": "someone"}},  # a person pasted the marker: ignored
            {"number": 3, "body": body, "user": {"login": "github-actions[bot]"}, "pull_request": {}},
            {"number": 4, "body": "no marker", "user": {"login": "github-actions[bot]"}},
        ]
    ]
    monkeypatch.setattr(client, "_call", lambda method, path, body=None: pages.pop(0) if pages else [])
    assert [a.number for a in client.open_alerts()] == [1]


# --------------------------------------------------------------------------------------- retries and backoff


def test_http_retry_backs_off_with_jitter_and_stops():
    delays, answers = [], [(503, b""), (502, b""), (200, b"ok")]
    status, body, error = monitor.get_with_retry("https://x", sleep=delays.append, getter=lambda u: answers.pop(0))
    assert (status, body, error) == (200, b"ok", None)
    assert len(delays) == 2 and 2.5 <= delays[0] <= 7.5 and 5.0 <= delays[1] <= 15.0

    calls = []
    status, _, error = monitor.get_with_retry(
        "https://x", sleep=lambda d: None, getter=lambda u: calls.append(u) or (404, b"")
    )
    assert status == 404 and error is None and len(calls) == 1  # a 4xx is final: not retried

    def boom(url):
        raise TimeoutError("host secret.example timed out")

    status, _, error = monitor.get_with_retry("https://x", attempts=3, sleep=lambda d: None, getter=boom)
    assert status == 0 and error == "TimeoutError"  # retry exhaustion; only the type is reported


class FakeDbapi:
    class OperationalError(Exception):
        pass


class FakeDialect:
    loaded_dbapi = FakeDbapi

    def __init__(self, errors):
        self.errors, self.attempts = list(errors), 0

    def connect(self, *args, **kwargs):
        self.attempts += 1
        if self.errors:
            raise self.errors.pop(0)
        return "connection"


def _connect_hook(retries, sleeps):
    engine = create_engine("postgresql+psycopg://u:p@127.0.0.1:1/x_test")
    install_connect_retry(engine, retries, base_delay=1.0, sleep=sleeps.append)
    hooks = engine.dialect.dispatch.do_connect
    return lambda dialect: list(hooks)[0](dialect, None, (), {})


def test_connection_retry_with_backoff_then_success():
    sleeps = []
    dialect = FakeDialect([FakeDbapi.OperationalError("connection refused"), FakeDbapi.OperationalError("timeout")])
    assert _connect_hook(3, sleeps)(dialect) == "connection"
    assert dialect.attempts == 3 and len(sleeps) == 2 and sleeps[1] > sleeps[0] * 0.6


def test_connection_retry_is_bounded_and_never_retries_permanent_errors():
    sleeps = []
    dialect = FakeDialect([FakeDbapi.OperationalError("connection refused")] * 10)
    with pytest.raises(FakeDbapi.OperationalError):
        _connect_hook(2, sleeps)(dialect)
    assert dialect.attempts == 3  # 1 + 2 retries, then a clear failure
    sleeps.clear()
    dialect = FakeDialect([FakeDbapi.OperationalError('password authentication failed for user "postgres"')])
    with pytest.raises(FakeDbapi.OperationalError):
        _connect_hook(3, sleeps)(dialect)
    assert dialect.attempts == 1 and not sleeps
    assert not is_transient_connect_error(Exception('database "x" does not exist'))
    assert is_transient_connect_error(Exception("server closed the connection unexpectedly"))


def test_no_retry_hook_by_default():
    engine = create_engine("postgresql+psycopg://u:p@127.0.0.1:1/x_test")
    install_connect_retry(engine, 0)
    assert not engine.dialect.dispatch.do_connect


# -------------------------------------------------------------------------------- website / API / GitHub checks


def _getter(routes):
    def get(url):
        for suffix, answer in routes.items():
            if url.endswith(suffix):
                if isinstance(answer, Exception):
                    raise answer
                return answer
        return 404, b""

    return get


HEALTHY = {
    "/api/v1/health/live": (200, b'{"status":"ok","version":"1"}'),
    "/api/v1/health": (200, b'{"status": "ok", "version": "1", "database": "ok"}'),
    "/api/v1/editions?pageSize=1": (200, b'{"items": []}'),
    "site/": (200, b"<!doctype html><html>AI//CAMPUS</html>"),
}


def test_http_checks_healthy_and_skipped():
    findings = []
    assert monitor.http_checks("https://api", "https://site", findings, getter=_getter(HEALTHY), sleep=lambda d: None)
    assert findings == []
    assert monitor.http_checks(None, "https://site", findings) is False


def test_http_checks_detect_api_down_not_ready_and_site_down():
    down = dict(HEALTHY, **{"/api/v1/health/live": ConnectionError("x"), "site/": (500, b"")})
    findings = []
    monitor.http_checks("https://api", "https://site", findings, getter=_getter(down), sleep=lambda d: None)
    assert {(f.key, f.severity) for f in findings} == {
        ("api-down", Severity.CRITICAL),
        ("site-down", Severity.CRITICAL),
    }
    not_ready = dict(HEALTHY, **{"/api/v1/health": (503, b'{"status":"degraded","database":"unavailable"}')})
    findings = []
    monitor.http_checks("https://api", "https://site", findings, getter=_getter(not_ready), sleep=lambda d: None)
    assert [f.key for f in findings] == ["api-not-ready"] and all(f.group == "http" for f in findings)


def _run(conclusion="success", event="schedule", hours_ago=10, minutes=40, status="completed", number=1):
    start = NOW - timedelta(hours=hours_ago)
    return {
        "event": event,
        "status": status,
        "conclusion": conclusion,
        "run_number": number,
        "created_at": start.isoformat().replace("+00:00", "Z"),
        "run_started_at": start.isoformat().replace("+00:00", "Z"),
        "updated_at": (start + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z"),
        "html_url": f"https://github.com/o/r/actions/runs/{number}",
    }


def _github(state="active", runs=None, live=None):
    def call(path):
        if path.endswith("weekly-pipeline.yml"):
            return {"state": state}
        if "live-checks.yml/runs" in path:
            return {"workflow_runs": live or []}
        return {"workflow_runs": runs if runs is not None else [_run()]}

    return call


def keys(findings):
    return {f.key: f.severity for f in findings}


def test_github_checks_healthy():
    findings = []
    assert monitor.github_checks("o/r", "t", NOW, findings, call=_github())
    assert findings == []
    assert monitor.github_checks(None, None, NOW, findings) is False


def test_github_checks_detect_disabled_schedule_and_missing_runs():
    findings = []
    monitor.github_checks("o/r", "t", NOW, findings, call=_github(state="disabled_inactivity"))
    assert keys(findings) == {"schedule-disabled": Severity.CRITICAL}
    findings = []
    monitor.github_checks(
        "o/r", "t", NOW, findings, call=_github(runs=[_run(event="workflow_dispatch", hours_ago=2), _run(hours_ago=60)])
    )
    assert keys(findings) == {"schedule-not-starting": Severity.HIGH}


@pytest.mark.parametrize("conclusion", ["failure", "timed_out", "cancelled"])
def test_github_checks_detect_failed_timed_out_and_cancelled_runs(conclusion):
    findings = []
    monitor.github_checks("o/r", "t", NOW, findings, call=_github(runs=[_run(conclusion)]))
    assert keys(findings) == {"pipeline-run-failed": Severity.MEDIUM}
    findings = []
    monitor.github_checks(
        "o/r",
        "t",
        NOW,
        findings,
        call=_github(runs=[_run(conclusion, number=2), _run("failure", hours_ago=34, number=1)]),
    )
    assert keys(findings) == {"pipeline-run-failed": Severity.HIGH}  # repeated failure escalates


def test_github_checks_detect_stuck_slow_runs_and_failed_live_checks():
    findings = []
    runs = [_run(status="in_progress", conclusion=None, hours_ago=3, number=3), _run(minutes=85)]
    monitor.github_checks("o/r", "t", NOW, findings, call=_github(runs=runs, live=[_run("failure")]))
    assert keys(findings) == {
        "pipeline-run-stuck": Severity.HIGH,
        "pipeline-slow": Severity.LOW,
        "live-checks-failed": Severity.MEDIUM,
    }


def test_monitor_dry_run_without_configuration_sends_nothing(monkeypatch, capsys):
    for name in ("DATABASE_URL", "GITHUB_TOKEN", "GITHUB_REPOSITORY", "API_URL", "SITE_URL", "GITHUB_STEP_SUMMARY"):
        monkeypatch.delenv(name, raising=False)
    from app.core.config import get_settings

    get_settings.cache_clear()
    monkeypatch.setattr("app.core.config.Settings.sqlalchemy_url", lambda self: None)
    args = type("A", (), {"deliver": False, "api_url": None, "site_url": None})()
    assert monitor.cmd_check(args) == 0
    assert "Dry run" in capsys.readouterr().out
    args.deliver = True
    assert monitor.cmd_check(args) == 1  # cannot deliver without a token: the run turns red
    get_settings.cache_clear()


# --------------------------------------------------------------------------------------- database-backed status


def job(session, job_type, status, *, key=None, minutes_ago=60, duration=5, error=None):
    created = NOW - timedelta(minutes=minutes_ago)
    row = IngestionJob(
        source_key=key or f"stage-{job_type}",
        job_type=job_type,
        status=status,
        attempt_count=1,
        started_at=created,
        completed_at=None if status == "running" else created + timedelta(seconds=duration),
        error_summary=error,
        details={"counts": {"saved": 3}},
    )
    row.created_at = created
    session.add(row)
    session.flush()
    return row


def healthy_day(session, minutes_ago=600):
    for feed in ("feed-a", "feed-b"):
        job(session, "source_fetch", "succeeded", key=feed, minutes_ago=minutes_ago)
    job(session, "newsletter_import", "succeeded", key="tldr-ai", minutes_ago=minutes_ago)
    job(session, "story_processing", "succeeded", minutes_ago=minutes_ago - 1)
    job(session, "summarisation", "succeeded", minutes_ago=minutes_ago - 2)
    job(session, "verification", "succeeded", minutes_ago=minutes_ago - 3)


def status_for(session, **kw):
    settings = make_settings()
    return collect_db_status(
        SavepointDatabase(settings, session), NOW, ai_model="gemini-test", ai_requests_per_day=200, **kw
    )


@pytest.mark.usefixtures("engine")
def test_healthy_pipeline_has_no_findings_and_monitoring_writes_nothing(db_session):
    healthy_day(db_session)
    before = db_session.scalar(select(func.count()).select_from(IngestionJob))
    report = status_for(db_session)
    assert report.database_ok and report.findings == [] and report.overall == "ok"
    assert db_session.scalar(select(func.count()).select_from(IngestionJob)) == before
    stages = {s["key"]: s for s in report.stages}
    assert set(stages) == {"collection", "newsletter", "processing", "analysis", "ranking", "edition", "cleanup"}
    assert stages["ranking"]["lastRun"]["state"] == "COMPLETED"
    assert report.database["sizeBytes"] > 0 and report.database["maxConnections"] > 0


@pytest.mark.usefixtures("engine")
def test_pipeline_that_stopped_running_is_detected(db_session):
    healthy_day(db_session, minutes_ago=60 * 50)  # last run 50 hours ago
    assert keys(status_for(db_session).findings) == {"pipeline-not-running": Severity.HIGH}


@pytest.mark.usefixtures("engine")
def test_stuck_job_is_recovery_required_never_completed(db_session):
    healthy_day(db_session)
    job(db_session, "verification", "running", minutes_ago=180)
    report = status_for(db_session)
    assert keys(report.findings) == {"stuck:ranking": Severity.HIGH}
    assert any(j["state"] == "RECOVERY_REQUIRED" and j["status"] == "running" for j in report.recent_jobs)
    recent = job(db_session, "summarisation", "running", minutes_ago=20)
    assert "stuck:analysis" not in keys(status_for(db_session).findings)
    assert recent.status == "running"  # unchanged: monitoring never edits job records


@pytest.mark.usefixtures("engine")
def test_failure_fixed_by_a_later_run_shows_as_resolved_not_needs_action(db_session):
    healthy_day(db_session)
    old = job(db_session, "newsletter_import", "failed", key="tldr-ai", minutes_ago=60 * 40, error=GMAIL_REFUSED)
    job(db_session, "newsletter_import", "succeeded", key="tldr-ai", minutes_ago=60 * 20)
    other = job(db_session, "newsletter_import", "failed", key="other-letter", minutes_ago=60, error=GMAIL_REFUSED)
    rows = {j["id"]: j for j in status_for(db_session).recent_jobs}
    assert rows[str(old.id)]["state"] == "RESOLVED"
    assert rows[str(other.id)]["state"] == "RECOVERY_REQUIRED"  # no later success: still needs a person
    assert old.status == "failed"  # the record itself is untouched


@pytest.mark.usefixtures("engine")
def test_gmail_sign_in_failure_is_one_clear_high_alert(db_session):
    healthy_day(db_session, minutes_ago=60 * 30)
    job(db_session, "source_fetch", "succeeded", key="feed-a", minutes_ago=60)
    job(db_session, "newsletter_import", "failed", key="tldr-ai", minutes_ago=60, error=GMAIL_REFUSED)
    report = status_for(db_session)
    assert keys(report.findings) == {"gmail-auth": Severity.HIGH}
    gmail = next(f for f in report.findings if f.key == "gmail-auth")
    assert "gmail_oauth" in gmail.action and "never fixes itself" in gmail.auto_retry


@pytest.mark.usefixtures("engine")
def test_single_temporary_failure_is_medium_repeated_failure_is_high(db_session):
    healthy_day(db_session, minutes_ago=60 * 30)
    job(db_session, "story_processing", "succeeded", minutes_ago=50)
    job(db_session, "verification", "failed", minutes_ago=40, error="Unexpected error (OperationalError). See logs.")
    f = {x.key: x for x in status_for(db_session).findings}
    assert f["stage-failed:ranking"].severity is Severity.MEDIUM and "database" in f["stage-failed:ranking"].detail
    job(db_session, "verification", "failed", minutes_ago=10, error="Gemini answered HTTP 503")
    assert keys(status_for(db_session).findings)["stage-failed:ranking"] is Severity.HIGH
    job(db_session, "verification", "succeeded", minutes_ago=5)
    assert "stage-failed:ranking" not in keys(status_for(db_session).findings)  # recovered


@pytest.mark.usefixtures("engine")
def test_one_failing_feed_is_information_all_failing_is_high(db_session):
    healthy_day(db_session)
    for minutes in (300, 200, 100):
        job(db_session, "source_fetch", "failed", key="feed-b", minutes_ago=minutes, error="Feed could not be parsed.")
    assert keys(status_for(db_session).findings) == {"sources-failing": Severity.LOW}
    job(db_session, "source_fetch", "failed", key="feed-a", minutes_ago=50, error="HTTP 503 from feed")
    assert keys(status_for(db_session).findings) == {"collection-all-failed": Severity.HIGH}


@pytest.mark.usefixtures("engine")
def test_gemini_quota_and_usage(db_session):
    from app.intelligence.quota import quota_day

    healthy_day(db_session)
    row = AiUsageDaily(
        usage_date=quota_day(NOW), provider="gemini", model="gemini-test", requests=185, failed_requests=25
    )
    db_session.add(row)
    db_session.flush()
    assert keys(status_for(db_session).findings) == {
        "gemini-near-cap:gemini-test": Severity.LOW,
        "gemini-errors:gemini-test": Severity.LOW,
    }
    row.quota_exhausted_until = NOW + timedelta(hours=5)
    db_session.flush()
    report = status_for(db_session)
    assert keys(report.findings)["gemini-quota:gemini-test"] is Severity.MEDIUM
    assert report.gemini[0]["requestsPerDayCap"] == 200


@pytest.mark.usefixtures("engine")
def test_missing_weekly_edition_is_detected_only_after_the_grace_period(db_session):
    healthy_day(db_session)
    schedule = edition_config(schedule={"start_week": "2026-11-02"}).schedule
    # Week 16-22 Nov is due Mon 23 Nov 06:00 IST; NOW (Sat 28 Nov) is far past the 54-hour grace.
    report = status_for(db_session, edition_schedule=schedule)
    assert keys(report.findings) == {"edition-missing:2026-11-16": Severity.HIGH}
    assert report.edition["weekStart"] == "2026-11-16" and report.edition["status"] is None
    early = collect_db_status(
        SavepointDatabase(make_settings(), db_session),
        datetime(2026, 11, 24, 6, 0, tzinfo=UTC),
        edition_schedule=schedule,
    )
    assert not any(f.key.startswith("edition-missing") for f in early.findings)
    later_start = edition_config(schedule={"start_week": "2026-11-30"}).schedule
    assert not any(f.key.startswith("edition") for f in status_for(db_session, edition_schedule=later_start).findings)


@pytest.mark.usefixtures("engine")
def test_failed_cleanup_is_medium_and_high_once_retries_are_used_up(db_session):
    healthy_day(db_session)
    cj = CleanupJob(
        job_key=f"test-{uuid.uuid4()}",
        kind="expired_orphans",
        timezone="Asia/Kolkata",
        status="failed",
        trigger="scheduler",
        policy_version="v",
        not_before=NOW,
        retry_count=2,
        last_error="lock timeout",
        last_run_at=NOW,
    )
    db_session.add(cj)
    db_session.flush()
    f = {x.key: x for x in status_for(db_session, cleanup_max_retries=5).findings}
    assert f["cleanup-failed"].severity is Severity.MEDIUM and "never deleted" in f["cleanup-failed"].detail
    cj.retry_count = 5
    db_session.flush()
    assert keys(status_for(db_session, cleanup_max_retries=5).findings)["cleanup-failed"] is Severity.HIGH


@pytest.mark.usefixtures("engine")
def test_database_size_warning(db_session):
    healthy_day(db_session)
    report = status_for(db_session, thresholds=Thresholds(db_size_warn_ratio=0.000001, db_size_high_ratio=0.9))
    assert keys(report.findings) == {"database-size": Severity.MEDIUM}


def test_unreachable_database_is_critical():
    settings = make_settings(
        database_url="postgresql://postgres:pw@127.0.0.1:9/nothing_test", db_connect_timeout_seconds=1
    )
    db = Database(settings)
    report = collect_db_status(db, NOW)
    db.dispose()
    assert not report.database_ok and keys(report.findings) == {"database-unreachable": Severity.CRITICAL}
    assert report.overall == "down"
    assert "pw" not in json.dumps(report.as_dict())


# ------------------------------------------------------------------------------------------ admin monitoring API


@pytest.fixture
def api(db_session):
    seed_admins(db_session)
    healthy_day(db_session, minutes_ago=30)
    job(db_session, "newsletter_import", "failed", key="tldr-ai", minutes_ago=10, error=GMAIL_REFUSED)
    settings = make_settings(
        supabase_url="https://project.supabase.co",
        supabase_publishable_key="sb_publishable_test",
        ingestion_admin_token=INGESTION_TOKEN,
    )
    app = create_app(settings, database=SavepointDatabase(settings, db_session))
    app.state.admin_token_verifier = FakeVerifier()
    return TestClient(app)


@pytest.mark.usefixtures("engine")
def test_monitoring_api_requires_an_editorial_admin(api, db_session):
    path = "/api/v1/admin/monitoring/status"
    assert api.get(path).status_code == 401
    assert api.get(path, headers={"Authorization": f"Bearer {INGESTION_TOKEN}"}).status_code == 401
    assert api.get(path, headers={"Authorization": f"Bearer {STRANGER}"}).status_code == 403
    for method in ("post", "put", "delete"):
        assert getattr(api, method)(path, headers=AUTH).status_code == 405  # read-only: no actions
    settings = make_settings()
    plain = TestClient(create_app(settings, database=SavepointDatabase(settings, db_session)))
    assert plain.get(path, headers=AUTH).status_code == 404  # absent without admin sign-in


@pytest.mark.usefixtures("engine")
def test_monitoring_api_report_is_safe(api):
    res = api.get("/api/v1/admin/monitoring/status", headers=AUTH)
    assert res.status_code == 200, res.text
    assert res.headers["cache-control"] == "no-store"
    body = res.json()
    assert body["overall"] == "degraded" and any(f["key"] == "gmail-auth" for f in body["findings"])
    assert body["schedule"]["timezone"] == "Asia/Kolkata"
    text = res.text
    assert "postgresql://" not in text and "@example.com" not in text and "sb_publishable" not in text


@pytest.mark.usefixtures("engine")
def test_public_health_stays_minimal(api):
    live = api.get("/api/v1/health/live").json()
    assert set(live) == {"status", "version"}
    ready = api.get("/api/v1/health")
    assert set(ready.json()) == {"status", "version", "database"}
    assert "monitoring" not in api.get("/openapi.json").text if api.get("/openapi.json").status_code == 200 else True


def test_log_output_from_configure_logging_is_redacted():
    from app.core.logging import configure_logging

    configure_logging("INFO")
    stream = io.StringIO()
    handler = logging.getLogger().handlers[0]
    handler.setStream(stream)
    logging.getLogger("app.test").warning("db url %s", "postgresql://a:b1234567@h/d")
    assert "b1234567" not in stream.getvalue()


@pytest.mark.usefixtures("engine")
def test_monitoring_api_is_reachable_from_the_admin_site_only(api):
    """Found by the browser smoke test: the /admin page calls this cross-origin with the admin token."""
    preflight = {
        "Origin": "http://localhost:3000",
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization",
    }
    ok = api.options("/api/v1/admin/monitoring/status", headers=preflight)
    assert ok.status_code == 200 and ok.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "authorization" in ok.headers["access-control-allow-headers"].lower()
    assert "access-control-allow-credentials" not in ok.headers
    evil = api.options("/api/v1/admin/monitoring/status", headers=dict(preflight, Origin="https://evil.example"))
    assert "access-control-allow-origin" not in evil.headers
    res = api.get("/api/v1/admin/monitoring/status", headers=AUTH)
    assert all("autoRetry" in f and "auto_retry" not in f for f in res.json()["findings"])
