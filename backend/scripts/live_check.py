"""Live integration checks for the deployed AI//CAMPUS system (Stage 4.3). Read-only for real data.

    python -m scripts.live_check all                     # every check below that is configured
    python -m scripts.live_check db | gemini | embedding | gmail
    python -m scripts.live_check api --api-url https://API --site-url https://SITE
    python -m scripts.live_check site --site-url https://SITE --api-url https://API
    python -m scripts.live_check security --api-url https://API --site-url https://SITE   # Stage 4.4

Run it from GitHub Actions ("Live checks" workflow) so it uses the same hosted secrets as the scheduler. Safety:
- Database: every write goes into a TEMPORARY table inside a transaction that is always rolled back. No real row is
  inserted, changed or deleted. Real tables are only read (counts and the migration version).
- Gemini: exactly one tiny generation request and one embedding request (3 short texts) per run.
- Gmail: scope gmail.readonly. Lists at most 1 message id and reads only its From header. Nothing is sent, deleted,
  labelled or marked as read (the read-only scope cannot do that).
- HTTP checks send GET/OPTIONS only, plus admin requests without a valid token (they must be refused).
- Security checks (Stage 4.4) are the same kind of harmless requests: refused admin calls with forged tokens, CORS
  preflights, http->https redirects and response headers, plus anonymous Supabase Data API requests with the
  site's PUBLIC key (reads, an insert and an RPC call that must all be refused; nothing can be written because the
  anonymous role has no privileges). No account is created and nothing is changed.
Never prints secrets, tokens, email addresses or message contents. Exit code 0 = all checks passed, 1 = a check
failed, 2 = nothing could be checked (configuration missing).
"""

import argparse
import asyncio
import json
import math
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from scripts._cli import guarded

BACKEND = Path(__file__).resolve().parent.parent
SECRET_MARKERS = re.compile(r"postgres(ql)?://|sb_secret_|service_role|AIza[0-9A-Za-z_-]{20,}|refresh_token", re.I)
# For the site's JavaScript, which legitimately names the OAuth "refresh_token" grant (admin sign-in): actual secret
# values only (database URLs with a password, Supabase secret keys, Google API keys, OAuth client secrets and
# refresh tokens, GitHub tokens).
BUNDLE_SECRET_MARKERS = re.compile(
    r"postgres(ql)?://[^\s\"'@/]+:[^\s\"'@/]+@|sb_secret_|AIza[0-9A-Za-z_-]{30,}|GOCSPX-|1//0[0-9A-Za-z_-]{30,}|gh[pousr]_[A-Za-z0-9]{30,}"
)


@dataclass
class Results:
    rows: list[tuple[str, str, str]] = field(default_factory=list)
    published_editions: int | None = None  # from the database check, compared with the public API

    def error(self, name: str, exc: BaseException) -> None:
        """A check crashed: report only the exception type (messages can contain hosts or SQL)."""
        self.add(name, False, type(exc).__name__)
        if os.environ.get("LOG_LEVEL", "").upper() == "DEBUG":
            traceback.print_exc()

    def add(self, name: str, ok: bool | None, detail: str) -> None:
        status = "PASS" if ok else ("SKIP" if ok is None else "FAIL")
        self.rows.append((name, status, detail))
        print(f"[{status}] {name}: {detail}", flush=True)

    @property
    def failed(self) -> bool:
        return any(s == "FAIL" for _, s, _ in self.rows)


def _settings():
    from app.core.config import get_settings

    return get_settings()


# --------------------------------------------------------------------------------------------------------- database


def _head_revision() -> str:
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    return ScriptDirectory.from_config(Config(str(BACKEND / "alembic.ini"))).get_current_head() or "?"


def check_db(r: Results) -> None:
    from sqlalchemy import text

    from app.core.config import describe_database_target
    from app.db.session import Database

    settings = _settings()
    if settings.database_url is None:
        r.add("db.connect", None, "DATABASE_URL not set")
        return
    db = Database(settings.model_copy(update={"db_use_null_pool": True}))
    try:
        started = time.perf_counter()
        with db.engine.connect() as s:
            version = s.execute(text("show server_version")).scalar_one()
            ext = s.execute(text("select extversion from pg_extension where extname = 'vector'")).scalar_one_or_none()
            current = s.execute(text("select version_num from alembic_version")).scalar_one_or_none()
            published, unpublished = s.execute(
                text(
                    "select count(*) filter (where status = 'published' and not is_demo), "
                    "count(*) filter (where status <> 'published') from editions"
                )
            ).one()
            rls_off = s.execute(
                text(
                    "select count(*) from pg_class c join pg_namespace n on n.oid = c.relnamespace "
                    "where n.nspname = 'public' and c.relkind = 'r' and not c.relrowsecurity"
                )
            ).scalar_one()
            anon_grants = s.execute(
                text(
                    "select count(distinct table_name) from information_schema.role_table_grants "
                    "where table_schema = 'public' and grantee in ('anon', 'authenticated')"
                )
            ).scalar_one()
        ms = (time.perf_counter() - started) * 1000
        r.add("db.connect", True, f"{describe_database_target(settings)}, PostgreSQL {version}, {ms:.0f} ms")
        r.add("db.pgvector", ext is not None, f"vector extension {ext or 'MISSING'}")
        head = _head_revision()
        r.add("db.migrations", current == head, f"database at {current}, code head {head}")
        r.published_editions = published
        r.add("db.published_editions", published >= 1, f"{published} published, {unpublished} unpublished edition(s)")
        r.add("db.rls", rls_off == 0, f"{rls_off} public table(s) without row level security")
        r.add("db.data_api_grants", anon_grants == 0, f"{anon_grants} table(s) granted to anon/authenticated")

        # Write path: a TEMPORARY table in a transaction that is rolled back. Nothing persists.
        with db.engine.connect() as conn:
            tx = conn.begin()
            try:
                conn.execute(
                    text("create temporary table live_check_probe (id int primary key, note text) on commit drop")
                )
                conn.execute(text("insert into live_check_probe values (1, 'stage-4.3 live check')"))
                got = conn.execute(text("select note from live_check_probe where id = 1")).scalar_one()
                conn.execute(text("delete from live_check_probe where id = 1"))
                left = conn.execute(text("select count(*) from live_check_probe")).scalar_one()
            finally:
                tx.rollback()
        r.add(
            "db.write_read_delete",
            got == "stage-4.3 live check" and left == 0,
            "temporary row inserted, read, deleted, rolled back",
        )
    except Exception as exc:  # noqa: BLE001 - report, never crash the other checks
        r.error("db.connect", exc)
    finally:
        db.dispose()


# ----------------------------------------------------------------------------------------------------------- gemini


def check_gemini(r: Results) -> None:
    from app.intelligence.providers import build_provider
    from app.intelligence.providers.base import GenerationRequest, Message, ProviderError

    settings = _settings()
    if settings.gemini_api_key is None:
        r.add("gemini.generate", None, "GEMINI_API_KEY not set")
        return
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "integer"}, "word": {"type": "string"}},
        "required": ["answer", "word"],
    }
    request = GenerationRequest(
        model=settings.ai_model,
        messages=[
            Message("system", "Reply with JSON only."),
            Message("user", "What is 2 + 3? Put the number in 'answer' and the English word for it in 'word'."),
        ],
        schema_name="live_check",
        json_schema=schema,
        max_output_tokens=64,
        thinking_level=settings.ai_thinking_level or "minimal",
    )

    async def run():
        provider = build_provider(settings)
        try:
            name = await provider.check_model(settings.ai_model)
            started = time.perf_counter()
            response = await provider.generate(request)
            return name, response, (time.perf_counter() - started) * 1000
        finally:
            await provider.aclose()

    try:
        name, response, ms = asyncio.run(run())
    except ProviderError as exc:
        r.add("gemini.generate", False, f"{exc.kind}: {exc.safe_message}")
        return
    r.add("gemini.model", True, f"{name} available for this key")
    try:
        data = json.loads(response.content or "")
        valid = data.get("answer") == 5 and str(data.get("word", "")).strip().lower() == "five"
    except (ValueError, AttributeError):
        valid = False
    r.add(
        "gemini.generate",
        valid,
        f"structured JSON {'valid' if valid else 'INVALID'}, finish={response.finish_reason}, "
        f"{response.usage.input_tokens} in / {response.usage.output_tokens} out tokens, {ms:.0f} ms",
    )


def check_embedding(r: Results) -> None:
    from sqlalchemy import text

    from app.db.session import Database
    from app.intelligence.providers import build_provider
    from app.intelligence.providers.base import EmbeddingRequest, ProviderError

    settings = _settings()
    if settings.gemini_api_key is None:
        r.add("embedding.generate", None, "GEMINI_API_KEY not set")
        return
    texts = [
        "A new open-source large language model was released for code generation.",
        "Researchers published an open LLM that writes software code.",
        "The recipe needs two cups of flour and a pinch of salt.",
    ]

    async def run():
        provider = build_provider(settings)
        try:
            return await provider.embed(
                EmbeddingRequest(model=settings.embedding_model, texts=texts, dimensions=settings.embedding_dimensions)
            )
        finally:
            await provider.aclose()

    try:
        response = asyncio.run(run())
    except ProviderError as exc:
        r.add("embedding.generate", False, f"{exc.kind}: {exc.safe_message}")
        return
    dims = {len(v) for v in response.vectors}
    ok = len(response.vectors) == 3 and dims == {settings.embedding_dimensions}
    r.add("embedding.generate", ok, f"{len(response.vectors)} vector(s) of {sorted(dims)} dims, model {response.model}")
    if not ok or settings.database_url is None:
        return

    def unit(v):
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return "[" + ",".join(f"{x / n:.7f}" for x in v) + "]"

    db = Database(settings.model_copy(update={"db_use_null_pool": True}))
    try:
        with db.engine.connect() as conn:
            tx = conn.begin()
            try:
                schema = conn.execute(
                    text(
                        "select n.nspname from pg_extension e join pg_namespace n on n.oid = e.extnamespace "
                        "where e.extname = 'vector'"
                    )
                ).scalar_one()
                # The real tables use pgvector from Supabase's `extensions` schema; resolve it for this transaction.
                conn.execute(text("select set_config('search_path', :p, true)"), {"p": f"pg_catalog, public, {schema}"})
                conn.execute(
                    text(
                        f"create temporary table live_check_vectors (id int primary key, "
                        f"embedding vector({int(settings.embedding_dimensions)})) on commit drop"
                    )
                )
                for i, v in enumerate(response.vectors[1:], start=2):
                    conn.execute(
                        text("insert into live_check_vectors values (:id, cast(:v as vector))"), {"id": i, "v": unit(v)}
                    )
                nearest = conn.execute(
                    text("select id from live_check_vectors order by embedding <=> cast(:q as vector) limit 1"),
                    {"q": unit(response.vectors[0])},
                ).scalar_one()
            finally:
                tx.rollback()
        r.add(
            "embedding.store_and_search", nearest == 2, f"nearest neighbour is text {nearest} (expected 2), rolled back"
        )
    except Exception as exc:  # noqa: BLE001
        r.error("embedding.store_and_search", exc)
    finally:
        db.dispose()


# ------------------------------------------------------------------------------------------------------------ gmail


def check_gmail(r: Results) -> None:
    from app.ingestion.errors import GmailAuthError
    from app.ingestion.http import SafeHttpClient
    from app.ingestion.providers.gmail import GmailClient, sender_allowed
    from app.ingestion.sources import GmailSourceConfig, load_sources

    settings = _settings()
    if not settings.gmail_configured:
        r.add("gmail.auth", None, "GMAIL_* not set")
        return
    source = next((s for s in load_sources(settings.ingestion_sources_file) if isinstance(s, GmailSourceConfig)), None)
    if source is None:
        r.add("gmail.auth", None, "no Gmail source configured")
        return
    http = SafeHttpClient.from_settings(settings)
    try:
        client = GmailClient(
            http,
            client_id=settings.gmail_client_id or "",
            client_secret=settings.gmail_client_secret.get_secret_value(),
            refresh_token=settings.gmail_refresh_token.get_secret_value(),
        )
        page = client._get("/messages", {"q": source.query, "maxResults": 1})  # noqa: SLF001 - one id only
        r.add("gmail.auth", True, "refresh token accepted, gmail.readonly access works")
        ids = [m["id"] for m in page.get("messages") or [] if isinstance(m.get("id"), str)]
        r.add("gmail.list", bool(ids), f"{len(ids)} message id(s) matched the newsletter query (max 1 requested)")
        if ids:
            message = client._get(f"/messages/{ids[0]}", {"format": "metadata", "metadataHeaders": "From"})  # noqa: SLF001
            known = sender_allowed(message, source.allowed_senders)
            r.add("gmail.read", known, f"newest match is from an allowed newsletter sender: {known} (headers only)")
    except GmailAuthError as exc:
        r.add("gmail.auth", False, f"sign-in refused: {exc}"[:200])
    except Exception as exc:  # noqa: BLE001
        r.error("gmail.auth", exc)
    finally:
        http.close()


# ------------------------------------------------------------------------------------------------------- HTTP checks


def _request(url: str, *, method: str = "GET", headers: dict | None = None, timeout: float = 30.0):
    if not url.startswith(("https://", "http://")):
        raise ValueError("Only http(s) URLs can be checked.")
    ua = {"User-Agent": "AI-CAMPUS-live-check", **(headers or {})}
    req = urllib.request.Request(url, method=method, headers=ua)  # noqa: S310 - scheme checked above
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - https URLs given by the operator
            body = resp.read(2_000_000)
            return resp.status, dict(resp.headers), body, (time.perf_counter() - started) * 1000
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read(200_000), (time.perf_counter() - started) * 1000


def _header(headers: dict, name: str) -> str | None:
    return next((v for k, v in headers.items() if k.lower() == name.lower()), None)


def check_api(r: Results, api: str | None, site: str | None) -> None:
    if not api:
        r.add("api.health", None, "--api-url not given")
        return
    api = api.rstrip("/")
    r.add("api.https", api.startswith("https://"), api.split("://")[0])
    status, _, body, ms = _request(f"{api}/api/v1/health/live")
    r.add("api.liveness", status == 200, f"HTTP {status} in {ms:.0f} ms (includes any cold start)")
    status, _, body, ms = _request(f"{api}/api/v1/health")
    try:
        health = json.loads(body)
    except ValueError:
        health = {}
    r.add(
        "api.health_db",
        status == 200 and health.get("database") == "ok",
        f"HTTP {status}, database={health.get('database')}, version={health.get('version')}, {ms:.0f} ms",
    )

    status, _, body, _ = _request(f"{api}/api/v1/editions?pageSize=50")
    try:
        items = json.loads(body).get("items", [])
    except (ValueError, AttributeError):
        items = None
    count = len(items or [])
    r.add(
        "api.public_editions", status == 200 and items is not None and count >= 1, f"HTTP {status}, {count} edition(s)"
    )
    if r.published_editions is not None:
        r.add(
            "api.no_drafts_public",
            items is not None and count == r.published_editions,
            f"API lists {count}; database has {r.published_editions} published (drafts would make these differ)",
        )
    status, _, body, _ = _request(f"{api}/api/v1/editions/current")
    r.add("api.current_edition", status == 200, f"HTTP {status}")
    status, _, _, _ = _request(f"{api}/api/v1/stories?pageSize=5")
    r.add("api.public_stories", status == 200, f"HTTP {status}")
    r.add(
        "api.no_secrets_in_responses",
        not SECRET_MARKERS.search(body.decode("utf-8", "replace")),
        "no connection strings or keys in responses",
    )
    status, _, _, _ = _request(f"{api}/api/v1/does-not-exist")
    r.add("api.unknown_route", status == 404, f"HTTP {status}")

    for path in (
        "/api/v1/admin/editions",
        "/api/v1/admin/editions/session",
        "/api/v1/admin/cleanup/policy",
        "/api/v1/admin/ingestion/status",
    ):
        status, _, _, _ = _request(f"{api}{path}")
        r.add(f"api.admin_no_token {path}", status in (401, 403, 404), f"HTTP {status} (must be refused)")
    status, _, _, _ = _request(f"{api}/api/v1/admin/editions", headers={"Authorization": "Bearer not-a-real-token"})
    r.add("api.admin_bad_token", status in (401, 403, 404), f"HTTP {status} (must be refused)")
    status, _, _, _ = _request(f"{api}/api/v1/admin/editions/generate", method="POST")
    r.add("api.admin_write_no_token", status in (401, 403, 404, 405), f"HTTP {status} (must be refused)")

    if site:
        origin = site.rstrip("/")
        preflight = {
            "Origin": origin,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        }
        status, headers, _, _ = _request(f"{api}/api/v1/admin/editions", method="OPTIONS", headers=preflight)
        allowed = _header(headers, "access-control-allow-origin")
        r.add(
            "api.cors_site_allowed",
            allowed == origin,
            f"HTTP {status}, allow-origin {'matches site' if allowed == origin else allowed}",
        )
        evil = {**preflight, "Origin": "https://evil.example"}
        status, headers, _, _ = _request(f"{api}/api/v1/admin/editions", method="OPTIONS", headers=evil)
        allowed = _header(headers, "access-control-allow-origin")
        r.add("api.cors_other_refused", allowed is None, f"HTTP {status}, allow-origin {allowed or 'absent'}")


def check_site(r: Results, site: str | None, api: str | None) -> None:
    if not site:
        r.add("site.home", None, "--site-url not given")
        return
    site = site.rstrip("/")
    status, headers, body, ms = _request(site + "/")
    html = body.decode("utf-8", "replace")
    r.add("site.https", site.startswith("https://"), site.split("://")[0])
    r.add("site.home", status == 200, f"HTTP {status} in {ms:.0f} ms")
    r.add("site.no_localhost", "localhost:8000" not in html and "127.0.0.1" not in html, "no localhost API in the page")
    r.add("site.no_secrets", not SECRET_MARKERS.search(html), "no keys or connection strings in the HTML")
    r.add(
        "site.security_headers",
        bool(_header(headers, "x-content-type-options")),
        f"x-content-type-options={_header(headers, 'x-content-type-options')}",
    )
    r.add("site.live_edition", "Sample edition." not in html, "home page is not showing the sample-edition notice")
    for path in ("/archive", "/admin"):
        status, _, _, _ = _request(site + path)
        r.add(f"site.page {path}", status == 200, f"HTTP {status}")
    story = next(iter(re.findall(r'href="(/stories/[a-z0-9-]+)"', html)), None)
    if story:
        status, _, page, _ = _request(site + story)
        links = re.findall(r'<a[^>]+href="(https://[^"]+)"', page.decode("utf-8", "replace"))
        sources = [u for u in links if site.split("://")[-1] not in u]
        r.add("site.story_page", status == 200, f"HTTP {status} for a story linked from the home page")
        r.add("site.source_links", bool(sources), f"{len(sources)} external source link(s) on that story page")
    else:
        r.add("site.story_page", False, "no story link found on the home page")
    if api:
        # The browser bundle must point at the hosted API: look for its host in the page's own JS chunks.
        host = api.split("://")[-1].rstrip("/")
        chunks = re.findall(r'src="(/_next/static/chunks/[^"]+\.js)"', html)[:40]
        found = host in html
        for chunk in chunks:
            if found:
                break
            _, _, js, _ = _request(site + chunk)
            found = host in js.decode("utf-8", "replace")
        r.add("site.uses_hosted_api", found, f"hosted API host {'found' if found else 'NOT found'} in the site's code")


# --------------------------------------------------------------------------------------------- security checks


def _b64(obj: dict) -> str:
    import base64

    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


def _forged_tokens() -> dict[str, str]:
    exp = int(time.time()) + 3600
    claims = {"role": "authenticated", "aud": "authenticated", "sub": "00000000-0000-0000-0000-000000000001"}
    return {
        "alg_none": f"{_b64({'alg': 'none'})}.{_b64({**claims, 'exp': exp})}.",
        "bad_signature": f"{_b64({'alg': 'HS256', 'typ': 'JWT'})}.{_b64({**claims, 'exp': exp})}.c2lnbmF0dXJl",
        "expired": f"{_b64({'alg': 'HS256', 'typ': 'JWT'})}.{_b64({**claims, 'exp': exp - 7200})}.c2ln",
    }


def _site_bundle(site: str, pages=("/", "/admin")) -> str:
    """The site's HTML plus the JavaScript chunks it loads (what any visitor's browser downloads)."""
    seen: set[str] = set()
    parts: list[str] = []
    for page in pages:
        _, _, body, _ = _request(site + page)
        html = body.decode("utf-8", "replace")
        parts.append(html)
        for chunk in re.findall(r'src="(/_next/static/[^"]+\.js)"', html)[:60]:
            if chunk not in seen:
                seen.add(chunk)
                _, _, js, _ = _request(site + chunk)
                parts.append(js.decode("utf-8", "replace"))
    return "\n".join(parts)


def _jwt_roles(text: str) -> set[str]:
    import base64

    roles = set()
    for token in set(re.findall(r"eyJ[A-Za-z0-9_-]{10,}\.(eyJ[A-Za-z0-9_-]{10,})\.[A-Za-z0-9_-]{10,}", text)):
        try:
            claims = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
            roles.add(str(claims.get("role")))
        except (ValueError, TypeError):
            roles.add("unreadable")
    return roles


def _no_redirect_status(url: str) -> tuple[int, str | None]:
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = urllib.request.build_opener(NoRedirect)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "AI-CAMPUS-live-check"})  # noqa: S310 - http(s) only
        with opener.open(req, timeout=30) as resp:
            return resp.status, resp.headers.get("location")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers.get("location")


def check_security(r: Results, api: str | None, site: str | None) -> None:
    if not api or not site:
        r.add("security", None, "--api-url and --site-url are both needed")
        return
    api, site = api.rstrip("/"), site.rstrip("/")

    # Transport: plain http must be redirected to https, and browsers told to stay on https.
    for name, base in (("api", api), ("site", site)):
        if base.startswith("https://"):
            status, location = _no_redirect_status("http://" + base[len("https://") :] + "/")
            r.add(
                f"security.{name}_http_redirect",
                status in (301, 302, 307, 308) and bool(location) and location.startswith("https://"),
                f"HTTP {status} -> {'https' if location and location.startswith('https://') else location}",
            )
        _, headers, _, _ = _request(base + ("/api/v1/health/live" if name == "api" else "/"))
        hsts = _header(headers, "strict-transport-security") or ""
        r.add(f"security.{name}_hsts", "max-age=" in hsts, hsts or "absent")

    # API: schema not published, public API read-only, admin APIs refuse forged sign-ins.
    for path in ("/docs", "/redoc", "/openapi.json"):
        status, _, _, _ = _request(api + path)
        r.add(f"security.api_docs_hidden {path}", status == 404, f"HTTP {status}")
    for method in ("POST", "PUT", "DELETE"):
        status, _, _, _ = _request(f"{api}/api/v1/editions", method=method)
        r.add(f"security.public_api_read_only {method}", status == 405, f"HTTP {status}")
    for label, token in _forged_tokens().items():
        for method, path in (
            ("GET", "/api/v1/admin/editions"),
            ("POST", f"/api/v1/admin/editions/{'0' * 8}-0000-0000-0000-{'0' * 12}/publish"),
            ("POST", "/api/v1/admin/cleanup/run"),
        ):
            status, _, body, _ = _request(f"{api}{path}", method=method, headers={"Authorization": f"Bearer {token}"})
            r.add(f"security.forged_token {label} {method} {path}", status in (401, 403), f"HTTP {status}")
    for path in (
        "/api/v1/admin/ingestion/status",
        "/api/v1/admin/processing/clusters",
        "/api/v1/admin/intelligence/usage",
        "/api/v1/admin/ranking/runs",
    ):
        status, _, _, _ = _request(api + path, headers={"Authorization": "Bearer " + "x" * 40})
        r.add(f"security.automation_api_absent {path}", status in (401, 404), f"HTTP {status}")
    status, _, body, _ = _request(f"{api}/api/v1/stories?pageSize=abc")
    text = body.decode("utf-8", "replace").lower()
    leaks = [m for m in ("traceback", "sqlalchemy", "psycopg", "postgresql://", 'file "') if m in text]
    r.add("security.api_errors_sanitised", status == 422 and not leaks, f"HTTP {status}, leaks: {leaks or 'none'}")
    for origin in ("http://localhost:3000", "https://evil.example", "null"):
        pre = {
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization",
        }
        status, headers, _, _ = _request(f"{api}/api/v1/admin/editions/generate", method="OPTIONS", headers=pre)
        allowed = _header(headers, "access-control-allow-origin")
        r.add(f"security.cors_refused {origin}", allowed is None, f"allow-origin {allowed or 'absent'}")
    status, headers, _, _ = _request(f"{api}/api/v1/editions", headers={"Origin": site})
    r.add(
        "security.cors_no_credentials",
        _header(headers, "access-control-allow-credentials") is None,
        f"allow-credentials {_header(headers, 'access-control-allow-credentials') or 'absent'}",
    )

    # Website: headers, and nothing secret in what the browser downloads.
    _, headers, _, _ = _request(site + "/admin")
    csp = _header(headers, "content-security-policy") or ""
    framing_blocked = "frame-ancestors 'none'" in csp or bool(_header(headers, "x-frame-options"))
    r.add("security.site_admin_not_frameable", framing_blocked, csp or "no CSP")
    bundle = _site_bundle(site)
    secret_hits = sorted({m.group(0)[:6] for m in BUNDLE_SECRET_MARKERS.finditer(bundle)})
    r.add("security.bundle_no_secrets", not secret_hits, f"markers: {secret_hits or 'none'}")
    roles = _jwt_roles(bundle)
    r.add("security.bundle_no_privileged_jwt", not (roles - {"anon"}), f"JWT roles: {sorted(roles) or 'none'}")

    # Supabase, with the PUBLIC values the site itself ships. Everything must be refused for the anonymous role.
    sb_url = next(iter(re.findall(r"https://[a-z0-9]{20}\.supabase\.co", bundle)), None)
    sb_key = next(iter(re.findall(r"sb_publishable_[A-Za-z0-9_-]{10,}", bundle)), None)
    if not sb_url or not sb_key:
        r.add("security.supabase", None, "Supabase URL / publishable key not found in the site bundle")
        return
    base = {"apikey": sb_key, "Authorization": f"Bearer {sb_key}"}
    status, _, body, _ = _request(f"{sb_url}/auth/v1/settings", headers={"apikey": sb_key})
    try:
        auth = json.loads(body)
    except ValueError:
        auth = {}
    r.add(
        "security.supabase_signups_disabled",
        auth.get("disable_signup") is True,
        f"disable_signup={auth.get('disable_signup')} (Supabase: Authentication > Sign In / Providers)",
    )
    enabled = sorted(k for k, v in (auth.get("external") or {}).items() if v is True)
    r.add("security.supabase_providers", set(enabled) <= {"email"}, f"enabled sign-in methods: {enabled}")
    tables = ("editions", "edition_revisions", "editorial_admins", "story_analyses", "cleanup_jobs", "ai_usage_daily")
    for table in tables:
        status, _, body, _ = _request(f"{sb_url}/rest/v1/{table}?select=*&limit=1", headers=base)
        leaked = status == 200 and body.strip() not in (b"", b"[]")
        r.add(f"security.supabase_anon_read {table}", status in (401, 403, 404) or not leaked, f"HTTP {status}")
    status = _post_status(f"{sb_url}/rest/v1/editions", {**base, "Prefer": "return=minimal"})
    r.add("security.supabase_anon_insert_refused", status in (401, 403, 404), f"HTTP {status}")
    status = _post_status(f"{sb_url}/rest/v1/rpc/match_story_embeddings", base)
    r.add("security.supabase_anon_rpc_refused", status in (400, 401, 403, 404), f"HTTP {status}")


def _post_status(url: str, headers: dict) -> int:
    """POST an empty JSON object; returns only the status code."""
    if not url.startswith("https://"):
        raise ValueError("Only https URLs are checked.")
    hdrs = {**headers, "Content-Type": "application/json", "User-Agent": "AI-CAMPUS-live-check"}
    req = urllib.request.Request(url, method="POST", data=b"{}", headers=hdrs)  # noqa: S310 - https checked above
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - https checked above
            return resp.status
    except urllib.error.HTTPError as exc:
        return exc.code


def main() -> int:
    parser = argparse.ArgumentParser(prog="scripts.live_check", description=__doc__.split("\n")[0])
    choices = ["all", "db", "gemini", "embedding", "gmail", "api", "site", "security"]
    parser.add_argument("checks", nargs="*", default=["all"], choices=choices)
    parser.add_argument("--api-url")
    parser.add_argument("--site-url")
    args = parser.parse_args()
    wanted = set(args.checks)
    every = "all" in wanted
    r = Results()
    if every or "db" in wanted:
        check_db(r)
    if every or "gemini" in wanted:
        check_gemini(r)
    if every or "embedding" in wanted:
        check_embedding(r)
    if every or "gmail" in wanted:
        check_gmail(r)
    if every or "api" in wanted:
        check_api(r, args.api_url, args.site_url)
    if every or "site" in wanted:
        check_site(r, args.site_url, args.api_url)
    if every or "security" in wanted:
        check_security(r, args.api_url, args.site_url)
    passed = sum(1 for _, s, _ in r.rows if s == "PASS")
    failed = sum(1 for _, s, _ in r.rows if s == "FAIL")
    print(f"\n{passed} passed, {failed} failed, {len(r.rows) - passed - failed} skipped")
    if not r.rows or passed + failed == 0:
        return 2
    return 1 if r.failed else 0


if __name__ == "__main__":
    sys.exit(guarded(main, "Live check"))
