"""Failure categories and secret redaction for monitoring output (Stage 4.5).

Every pipeline stage already stores a *safe* one-line `error_summary` (no credentials, no article text). This
module sorts those lines into categories so an administrator can tell a temporary source problem from a revoked
sign-in, and strips anything that looks like a secret before text leaves the system (logs, the admin page, GitHub
alert issues in this public repository).
"""

import re
from enum import StrEnum


class FailureCategory(StrEnum):
    AUTH = "auth"  # sign-in refused (Gmail token, API key): needs a person, never fixes itself
    QUOTA = "quota"  # a daily free quota is used up: recovers at the provider's reset
    RATE_LIMIT = "rate_limit"  # per-minute limit: temporary, retried with backoff
    INTERRUPTED = "interrupted"  # the worker stopped without recording completion (crash, cancel, timeout)
    TIMEOUT = "timeout"
    DATABASE = "database"
    NETWORK = "network"  # connection errors and provider 5xx: temporary
    CONFIG = "config"  # missing or invalid configuration / schema: needs a person
    SOURCE = "source"  # one feed or newsletter could not be read or parsed
    UNKNOWN = "unknown"


# Checked in order: the first match wins ("429 quota exceeded" is a quota problem, not a rate limit).
_RULES: list[tuple[FailureCategory, re.Pattern[str]]] = [
    (FailureCategory.INTERRUPTED, re.compile(r"abandoned|interrupted|was stopped|cancelled by", re.I)),
    (
        FailureCategory.AUTH,
        re.compile(
            r"refresh token|access token|denied access|api key|permission|unauthori[sz]ed|forbidden|"
            r"invalid_grant|sign-in|credentials|\b40[13]\b",
            re.I,
        ),
    ),
    (FailureCategory.QUOTA, re.compile(r"quota|resource_exhausted|daily limit", re.I)),
    (FailureCategory.RATE_LIMIT, re.compile(r"rate.?limit|too many requests|\b429\b", re.I)),
    (FailureCategory.TIMEOUT, re.compile(r"time(d)?.?out|deadline", re.I)),
    (
        FailureCategory.DATABASE,
        re.compile(r"operationalerror|dbapierror|interfaceerror|database|statement timeout|psycopg", re.I),
    ),
    (
        FailureCategory.NETWORK,
        re.compile(r"connect|network|dns|unreachable|reset by peer|\b50[0234]\b|server error|unavailable", re.I),
    ),
    (FailureCategory.CONFIG, re.compile(r"configur|not set|schema|migration|invalid setting", re.I)),
    (FailureCategory.SOURCE, re.compile(r"feed|parse|newsletter|http \d{3}|status \d{3}|too large", re.I)),
]

# Categories that do not fix themselves by retrying: a person has to act.
NEEDS_PERSON = frozenset({FailureCategory.AUTH, FailureCategory.CONFIG})
# Categories the next scheduled run normally recovers from on its own.
TRANSIENT = frozenset(
    {
        FailureCategory.RATE_LIMIT,
        FailureCategory.QUOTA,
        FailureCategory.NETWORK,
        FailureCategory.TIMEOUT,
        FailureCategory.DATABASE,
        FailureCategory.INTERRUPTED,
        FailureCategory.SOURCE,
    }
)


def classify_failure(summary: str | None) -> FailureCategory:
    if not summary:
        return FailureCategory.UNKNOWN
    for category, pattern in _RULES:
        if pattern.search(summary):
            return category
    return FailureCategory.UNKNOWN


_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # URLs with a password (postgresql://user:pass@host) -> keep the scheme only.
    (re.compile(r"\b([a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]+@[^\s/]+", re.I), r"\1[redacted]"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{8,}", re.I), "Bearer [redacted]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]*"), "[redacted-jwt]"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"), "[redacted-key]"),
    (re.compile(r"\bGOCSPX-[0-9A-Za-z_-]{10,}"), "[redacted-secret]"),
    (re.compile(r"\b1//0[0-9A-Za-z_-]{20,}"), "[redacted-token]"),
    (re.compile(r"\bya29\.[0-9A-Za-z_-]{20,}"), "[redacted-token]"),
    (re.compile(r"\bsb_secret_[0-9A-Za-z_-]{10,}"), "[redacted-key]"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "[redacted-token]"),
    (
        re.compile(
            r"\b(password|passwd|secret|token|api[_-]?key|client_secret|refresh_token|access_token)"
            r"(\s*[=:]\s*)[\"']?[^\s\"'&,;]{4,}",
            re.I,
        ),
        r"\1\2[redacted]",
    ),
    # Email addresses (the admin's, the mailbox's): not secrets, but private in a public repository.
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[email]"),
]


def redact(text: str | None, *, limit: int = 500) -> str | None:
    """Remove credential-shaped substrings and email addresses, and cap the length."""
    if text is None:
        return None
    for pattern, replacement in _SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text if len(text) <= limit else text[: limit - 1] + "…"
