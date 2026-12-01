"""ReDoc reference UI tests (``ARCHITECTURE.md`` §9.14).

The API serves self-hosted ReDoc at ``/docs`` — never Swagger UI, never a
CDN bundle. These tests need no database: the pages carry no tenant data.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

import httpx
import pytest
from erp_api.main import create_app
from fastapi import FastAPI


@pytest.fixture
def app() -> FastAPI:
    return create_app()


async def _get(app: FastAPI, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path, **kwargs)


def _external_refs(body: str) -> list[str]:
    """``src``/``href`` targets pointing at another host (none allowed)."""
    refs = []
    for attr in ('src="', 'href="'):
        start = 0
        while (at := body.find(attr, start)) != -1:
            end = body.find('"', at + len(attr))
            target = body[at + len(attr) : end]
            host = urlparse(target).netloc
            if host and host != "test":
                refs.append(target)
            start = end
    return refs


async def test_docs_renders_self_hosted_redoc(app: FastAPI) -> None:
    """``/docs`` answers with the ReDoc page, offline-first (no CDN)."""
    response = await _get(app, "/docs")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/html")
    body = response.text
    assert "redoc" in body.lower()
    assert 'spec-url="/openapi.json"' in body
    assert 'src="/docs/redoc.standalone.js"' in body
    assert "<script>" not in body, "no inline script on the reference page"
    assert _external_refs(body) == []
    assert "http://" not in body
    assert "https://" not in body


async def test_docs_security_headers_allow_only_self_hosted_script(app: FastAPI) -> None:
    """The page's CSP admits scripts from this origin only."""
    response = await _get(app, "/docs")
    csp = response.headers["content-security-policy"]
    assert "script-src 'self'" in csp
    script_src = csp.split("script-src")[1].split(";")[0]
    assert "unsafe-inline" not in script_src
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_swagger_ui_and_oauth_redirect_are_gone(app: FastAPI) -> None:
    """No Swagger UI, no OAuth2 redirect, no CDN Redoc route."""
    assert (await _get(app, "/docs/oauth2-redirect")).status_code == 404
    assert "swagger" not in (await _get(app, "/docs")).text.lower()


async def test_redoc_bundle_is_served_locally(app: FastAPI) -> None:
    """The pinned bundle ships from this origin with cache headers."""
    response = await _get(app, "/docs/redoc.standalone.js")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/javascript")
    assert response.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert len(response.content) > 100_000, "expected the real vendored bundle"
    assert b"Redoc" in response.content


async def test_tenant_docs_page_loads_tenant_document_with_pasted_token(
    app: FastAPI,
) -> None:
    """``/docs/tenant`` shells the per-tenant document without inlining secrets."""
    response = await _get(app, "/docs/tenant")
    assert response.status_code == 200, response.text
    body = response.text
    # The spec URL lives in the self-hosted helper, not the markup.
    assert 'src="/docs/docs-tenant.js"' in body
    assert 'id="tenant-token"' in body
    assert "<script>" not in body, "no inline script on the reference page"
    assert _external_refs(body) == []
    helper = await _get(app, "/docs/docs-tenant.js")
    assert helper.status_code == 200
    assert helper.headers["content-type"].startswith("application/javascript")
    assert "/api/v1/openapi.json" in helper.text


async def test_redoc_redirects_to_docs(app: FastAPI) -> None:
    """The old ``/redoc`` bookmark lands on ``/docs``."""
    response = await _get(app, "/redoc", follow_redirects=False)
    assert response.status_code in (301, 302, 307, 308)
    assert response.headers["location"] == "/docs"


async def test_docs_routes_stay_out_of_the_openapi_snapshot(app: FastAPI) -> None:
    """The reference UI never leaks into the committed contract."""
    spec = create_app().openapi()
    assert isinstance(spec, dict)
    for path in spec["paths"]:
        assert not path.startswith("/docs"), path
        assert path != "/redoc", path
