"""Logging setup. Messages never include credentials, request bodies or client identifiers beyond the IP."""

import json
import logging
import sys
from datetime import UTC, datetime

from app.monitoring.failures import redact

# Long enough for a traceback; the cap only stops a runaway message.
_LOG_LIMIT = 20_000


class JsonFormatter(logging.Formatter):
    _extra_keys = ("request_id", "method", "path", "status", "duration_ms", "source_key", "outcome", "counts")

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage(), limit=_LOG_LIMIT),
        }
        for key in self._extra_keys:
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exception"] = redact(self.formatException(record.exc_info), limit=_LOG_LIMIT)
        return json.dumps(payload, default=str)


class RedactingFormatter(logging.Formatter):
    """Plain-text log lines with credential-shaped values removed (Stage 4.5): a library error message that
    quotes a connection URL, token or API key never reaches the public GitHub Actions log."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record), limit=_LOG_LIMIT) or ""


def configure_logging(level: str = "INFO", as_json: bool = False) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(
        JsonFormatter() if as_json else RedactingFormatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # SQL echo would log query parameters; keep SQLAlchemy quiet unless debugging deliberately.
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    # httpx logs every request URL at INFO (query strings included); ingestion logs host-only lines instead.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    # Our middleware writes access lines with a request id instead.
    logging.getLogger("uvicorn.access").disabled = True
