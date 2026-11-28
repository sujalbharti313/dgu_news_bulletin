"""Stage 4.4 security regression tests: controlled, offline checks of the API's access control, request limits
and deployment defaults. No network, no real database (requests are refused before one is needed), no Gemini.

Covered elsewhere: database-backed authorisation (non-admin and deactivated accounts, approval and publication
bypass attempts, published-edition protection) in test_edition_admin_api.py, test_edition_service.py,
test_cleanup_*.py and tests/e2e; prompt injection with real pipeline data (INJECTION_ITEM) in
test_intelligence_engine.py, test_ranking_semantic.py, test_ranking_gates.py and test_edition_compose.py.
"""

import json
import re
import uuid

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.api.v1.endpoints import (
    admin_cleanup,
    admin_editions,
    admin_ingestion,
    admin_intelligence,
    admin_processing,
    admin_ranking,
)
from app.core.config import Settings
from app.main import create_app

INGESTION_TOKEN = "i" * 40


class RejectAll:
    """Stands in for Supabase Auth: no token is valid (forged, expired, or another project's)."""

    def __init__(self):
        self.calls = 0

    def verify(self, token):
        self.calls += 1
        return None


def make_app(**overrides):
    values = {
        "app_env": "test",
        "database_url": None,
        "rate_limit_per_minute": 0,
        "supabase_url": "https://project.supabase.co",
        "supabase_publishable_key": "sb_publishable_test",
        "ingestion_admin_token": INGESTION_TOKEN,
    }
    values.update(overrides)
    app = create_app(Settings(_env_file=None, **values))
    app.state.admin_token_verifier = RejectAll()
    return app


def _concrete(path: str) -> str:
    path = path.replace("{revision}", "1")
    return re.sub(r"\{[^}]+\}", str(uuid.uuid4()), path)


ADMIN_MODULES = (admin_cleanup, admin_editions, admin_ingestion, admin_intelligence, admin_processing, admin_ranking)


def admin_routes(app=None):
    for module in ADMIN_MODULES:
        for route in module.router.routes:
            if isinstance(route, APIRoute):
                for method in sorted(route.methods - {"HEAD"}):
                    yield method, "/api/v1" + _concrete(route.path)


def test_every_admin_module_is_mounted():
    from app.api.v1 import router

    source = open(router.__file__).read()
    for module in ADMIN_MODULES:
        assert f"include_router({module.__name__.rsplit('.', 1)[-1]}.router)" in source


FORGED = [
    None,
    "Bearer",
    "Bearer not-a-jwt",
    "Basic YWRtaW46YWRtaW4=",
    # alg=none token claiming to be an admin, and an anon key presented as a user token
    "Bearer eyJhbGciOiJub25lIn0.eyJyb2xlIjoiYXV0aGVudGljYXRlZCIsInN1YiI6IjEifQ.",
    "Bearer eyJhbGciOiJIUzI1NiJ9.eyJyb2xlIjoiYW5vbiJ9.c2ln",
    f"Bearer {'x' * 9000}",
]


def test_every_admin_route_refuses_missing_or_forged_credentials():
    app = make_app()
    routes = list(admin_routes(app))
    assert len(routes) >= 25, "admin routes were not discovered"
    with TestClient(app) as client:
        for method, path in routes:
            for auth in FORGED:
                headers = {"Authorization": auth} if auth else {}
                response = client.request(method, path, headers=headers, json={})
                assert response.status_code in (401, 403), (method, path, auth and auth[:20], response.status_code)
                assert "error" in response.json()


def test_editorial_token_never_works_on_ingestion_routes_and_vice_versa():
    app = make_app()
    with TestClient(app) as client:
        # The ingestion token is not an editorial sign-in ...
        r = client.get("/api/v1/admin/editions", headers={"Authorization": f"Bearer {INGESTION_TOKEN}"})
        assert r.status_code == 401
        r = client.post("/api/v1/admin/cleanup/run", headers={"Authorization": f"Bearer {INGESTION_TOKEN}"})
        assert r.status_code == 401
        # ... and a wrong ingestion token (even one differing only at the end) is refused.
        paths = ("/api/v1/admin/ingestion/status", "/api/v1/admin/ranking/runs", "/api/v1/admin/intelligence/usage")
        for path in paths:
            r = client.get(path, headers={"Authorization": f"Bearer {INGESTION_TOKEN[:-1]}j"})
            assert r.status_code == 401, path


def test_admin_apis_do_not_exist_when_their_credentials_are_not_configured():
    app = make_app(supabase_url=None, supabase_publishable_key=None, ingestion_admin_token=None)
    with TestClient(app) as client:
        for method, path in admin_routes(app):
            response = client.request(method, path, headers={"Authorization": "Bearer anything"}, json={})
            assert response.status_code == 404, (method, path)


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize(
    "path", ["/api/v1/editions", "/api/v1/editions/current", "/api/v1/stories", "/api/v1/search", "/api/v1/health"]
)
def test_public_api_is_read_only(method, path):
    with TestClient(make_app()) as client:
        assert client.request(method, path, json={"status": "published"}).status_code == 405


def test_oversized_bodies_are_refused_before_parsing():
    app = make_app(max_request_body_bytes=10_000)
    with TestClient(app) as client:
        big = json.dumps({"title": "x" * 20_000})
        r = client.put(
            f"/api/v1/admin/editions/{uuid.uuid4()}/content",
            content=big,
            headers={"Content-Type": "application/json", "Authorization": "Bearer forged"},
        )
        assert r.status_code == 413 and r.json()["error"]["code"] == "payload_too_large"
        assert app.state.admin_token_verifier.calls == 0  # refused before authentication was even attempted

        def chunks():  # no Content-Length: counted as it streams in
            for _ in range(5):
                yield b"x" * 4000

        r = client.post("/api/v1/admin/editions/generate", content=chunks(), headers={"Authorization": "Bearer f"})
        assert r.status_code in (401, 413)  # auth runs first for small headers; body never parsed when too big
        r = client.post("/api/v1/editions", content=b"x" * 20_000)
        assert r.status_code == 413
        assert client.post("/api/v1/admin/editions/generate", content=b"{}").status_code == 401  # small bodies pass


def test_production_defaults_hide_api_docs_and_ignore_insecure_cors_origins():
    prod = dict(app_env="production", database_url="postgresql://u:p@db.example.com:5432/postgres")
    app = make_app(**prod, cors_origins="https://site.example,http://localhost:3000")
    with TestClient(app) as client:
        for path in ("/docs", "/redoc", "/openapi.json"):
            assert client.get(path).status_code == 404, path
        preflight = {"Access-Control-Request-Method": "GET"}
        r = client.options("/api/v1/editions", headers={**preflight, "Origin": "http://localhost:3000"})
        assert "access-control-allow-origin" not in r.headers
        r = client.options("/api/v1/editions", headers={**preflight, "Origin": "https://site.example"})
        assert r.headers.get("access-control-allow-origin") == "https://site.example"
        assert r.headers.get("access-control-allow-credentials") is None
    # Docs can still be switched on deliberately, and stay on by default outside production.
    with TestClient(make_app(**prod, docs_enabled=True)) as client:
        assert client.get("/openapi.json").status_code == 200
    with TestClient(make_app()) as client:
        assert client.get("/openapi.json").status_code == 200


def test_public_openapi_schema_lists_no_admin_routes():
    with TestClient(make_app()) as client:
        paths = client.get("/openapi.json").json()["paths"]
    assert paths and not [p for p in paths if "/admin" in p]


def test_errors_do_not_leak_internals():
    with TestClient(make_app(), raise_server_exceptions=False) as client:
        for path in ("/api/v1/stories?pageSize=abc", "/api/v1/search?q=" + "a" * 5000, "/api/v1/stories/" + "a" * 500):
            r = client.get(path)
            assert r.status_code != 500 and "error" in r.json(), path  # 422, or 503 here (no database)
            text = r.text.lower()
            for marker in ("traceback", "sqlalchemy", "psycopg", "postgresql://", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"):
                assert marker not in text, (path, marker)
        r = client.get("/api/v1/admin/editions?limit=abc", headers={"Authorization": "Bearer forged"})
        assert r.status_code == 401 and "forged" not in r.text
        assert r.headers["x-content-type-options"] == "nosniff" and r.headers["x-frame-options"] == "DENY"
