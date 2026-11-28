"""Engine and session lifecycle.

The engine is created lazily and never connects at import or startup, so the API can boot (and report
an honest health status) when the database is down or not configured yet.
"""

import logging
import random
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.core.errors import DatabaseNotConfiguredError

logger = logging.getLogger("app.db")

# Connection errors that retrying cannot fix: a person must correct DATABASE_URL or the database.
_PERMANENT_CONNECT_ERRORS = (
    "authentication failed",
    "password",
    "does not exist",
    "no pg_hba.conf entry",
    "tenant or user not found",
    "invalid dsn",
    "role",
)


def is_transient_connect_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return not any(marker in message for marker in _PERMANENT_CONNECT_ERRORS)


def install_connect_retry(
    engine: Engine, retries: int, base_delay: float = 1.0, sleep: Callable[[float], None] = time.sleep
) -> None:
    """Retry *establishing* a connection (Stage 4.5): nothing has been sent yet, so it is always safe. Exponential
    backoff with jitter, at most `retries` extra attempts, and never for a refused password or unknown database.
    Queries are never retried here: a statement that fails mid-transaction is rolled back and reported."""
    if retries <= 0:
        return

    @event.listens_for(engine, "do_connect")
    def _connect(dialect, conn_rec, cargs, cparams):  # noqa: ARG001 - SQLAlchemy event signature
        for attempt in range(retries + 1):
            try:
                return dialect.connect(*cargs, **cparams)
            except dialect.loaded_dbapi.OperationalError as exc:
                if attempt >= retries or not is_transient_connect_error(exc):
                    raise
                delay = base_delay * (2**attempt) * random.uniform(0.5, 1.5)  # noqa: S311 - jitter, not security
                logger.warning(
                    "database connection failed (%s); retry %d of %d in %.1fs",
                    type(exc).__name__,
                    attempt + 1,
                    retries,
                    delay,
                )
                sleep(delay)
        return None  # pragma: no cover - the loop always returns or raises


def build_engine(settings: Settings) -> Engine | None:
    url = settings.sqlalchemy_url()
    if url is None:
        return None
    connect_args: dict = {
        "connect_timeout": settings.db_connect_timeout_seconds,
        "application_name": "ai-campus-api",
    }
    if not settings.use_prepared_statements():
        # Supabase's transaction pooler cannot keep server-side prepared statements between transactions.
        connect_args["prepare_threshold"] = None
    pool_args: dict = (
        {"poolclass": NullPool}
        if settings.db_use_null_pool
        else {
            "pool_size": settings.db_pool_size,
            "max_overflow": settings.db_max_overflow,
            "pool_timeout": settings.db_pool_timeout_seconds,
            "pool_recycle": 1800,
        }
    )
    engine = create_engine(url, pool_pre_ping=True, connect_args=connect_args, **pool_args)
    install_connect_retry(engine, settings.db_connect_retries)
    return engine


class Database:
    def __init__(self, settings: Settings, engine: Engine | None = None):
        self.settings = settings
        self.engine = engine if engine is not None else build_engine(settings)
        self._sessions = (
            sessionmaker(bind=self.engine, autoflush=False, expire_on_commit=False) if self.engine else None
        )
        if self._sessions is not None and settings.db_statement_timeout_ms:
            event.listen(self._sessions, "after_begin", self._apply_statement_timeout)

    @property
    def configured(self) -> bool:
        return self.engine is not None

    def _open(self) -> Session:
        if self._sessions is None:
            raise DatabaseNotConfiguredError()
        return self._sessions()

    def _apply_statement_timeout(self, session: Session, transaction, connection) -> None:
        # Runs when a transaction starts, i.e. on the first query, never for requests that fail validation.
        # Transaction-local (is_local = true), so it never leaks to other clients of a shared pooler.
        connection.execute(
            text("SELECT set_config('statement_timeout', :ms, true)"),
            {"ms": str(self.settings.db_statement_timeout_ms)},
        )

    def read_session(self) -> Iterator[Session]:
        """Request-scoped session for read endpoints. Connects lazily; always rolled back and closed."""
        session = self._open()
        try:
            yield session
        finally:
            session.rollback()
            session.close()

    @contextmanager
    def write_session(self) -> Iterator[Session]:
        """Unit of work for CLI writes (seeding): commits everything or nothing."""
        session = self._open()
        try:
            with session.begin():
                yield session
        finally:
            session.close()

    def ping(self) -> None:
        if self.engine is None:
            raise DatabaseNotConfiguredError()
        with self.engine.connect() as conn:
            conn.execute(text("SELECT 1"))

    def dispose(self) -> None:
        if self.engine is not None:
            self.engine.dispose()
