"""Stage 4.5 admin monitoring API: one read-only status report for the /admin/monitoring page.

- Same authentication as the Stage 3.5 admin API (Supabase Auth token of an active `editorial_admins` user); 404
  when admin sign-in is not configured. Not in the public schema. `Cache-Control: no-store`.
- Read-only: there is no retry, rerun or delete action here. Re-running work goes through the existing,
  already-protected paths (GitHub Actions "Run workflow", the edition "Regenerate" and cleanup "Retry" actions).
- Error lines are the stages' own safe summaries, passed through `redact` again; no credentials, emails,
  connection strings or article text. Public health stays the minimal /health and /health/live.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.deps import SettingsDep, get_database
from app.api.v1.endpoints.admin_editions import Editor
from app.core.errors import DatabaseNotConfiguredError
from app.db.session import Database
from app.monitoring.service import build_status

router = APIRouter(prefix="/admin/monitoring", tags=["admin"], include_in_schema=False)


@router.get("/status")
def status(request: Request, editor: Editor, settings: SettingsDep, db: Annotated[Database, Depends(get_database)]):
    factory = getattr(request.app.state, "monitoring_status_factory", None)
    if factory is not None:
        return factory(settings, db)
    if not db.configured:
        raise DatabaseNotConfiguredError()
    body = build_status(settings, db).as_dict()
    body["schedule"] = {
        "timezone": "Asia/Kolkata",
        "pipeline": "News pipeline: daily 06:00 IST (00:30 UTC); GitHub often starts it several hours late",
        "editionRetry": "Edition retry: Monday 15:00 IST (09:30 UTC), edition step only",
        "liveChecks": "Live checks: Monday 12:00 IST (06:30 UTC)",
        "monitor": "Monitor: every 6 hours (at 05:15, 11:15, 17:15, 23:15 IST) and after every pipeline run",
    }
    return body
