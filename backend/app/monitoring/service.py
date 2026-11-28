"""Builds the database-backed status report from the application settings (shared by the admin API and the
`scripts.monitor` watchdog), so both show exactly the same findings."""

from datetime import datetime

from app.core.config import Settings
from app.db.session import Database
from app.monitoring.status import Report, collect_db_status


def build_status(settings: Settings, db: Database, now: datetime | None = None) -> Report:
    schedule = None
    max_retries = None
    try:
        from app.editions.config import load_edition_config

        schedule = load_edition_config(settings.edition_config_file).schedule
    except Exception:  # noqa: BLE001 - an invalid edition config is reported by the pipeline's own check step
        schedule = None
    try:
        from app.cleanup.config import load_retention_config

        max_retries = load_retention_config(settings.retention_config_file).execution.max_retries
    except Exception:  # noqa: BLE001 - same: reported by the cleanup step itself
        max_retries = None
    return collect_db_status(
        db,
        now,
        ai_model=settings.ai_model,
        ai_requests_per_day=settings.ai_requests_per_day,
        edition_schedule=schedule,
        cleanup_max_retries=max_retries,
    )
