"""Self-hosted ReDoc reference UI (``ARCHITECTURE.md`` §9.14).

The API serves ReDoc — never Swagger UI — at ``/docs`` for the static
deployment document (``/openapi.json``) and at ``/docs/tenant`` for the
per-tenant document (``GET /api/v1/openapi.json``). Both pages load only
first-party assets: the pinned ``redoc.standalone.js`` bundle vendored
under ``erp_api/static/`` (no CDN, no inline script), so the reference
renders fully offline.

``/docs`` renders the deployment's live document, not a committed
snapshot: a build contains exactly its distribution's modules
(``ARCHITECTURE.md`` §9.11, issue #221), so the reference covers the
kernel plus the enabled modules' stable-prefix mounts and nothing else.
Excluding a module removes its paths from this page without changing any
other page.

The per-tenant document needs the caller's bearer token, which ReDoc
cannot attach on its own: ``/docs/tenant`` asks for a token and fetches
the document with it from a small self-hosted script
(``docs-tenant.js``) before handing the parsed document to
``Redoc.init``. The pasted token lives only in that page's memory — it
is never stored, logged, or sent anywhere except the same-origin
``/api/v1/openapi.json`` fetch.

``/redoc`` stays as a redirect to ``/docs`` for old bookmarks. Every
route here sets ``include_in_schema=False`` so the committed OpenAPI
snapshot never lists the reference UI itself.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

#: Pinned ReDoc release vendored under ``erp_api/static/`` (MIT, see
#: ``REDOC-LICENSE.txt`` next to the bundle).
REDOC_VERSION = "2.5.1"

_STATIC_DIR = Path(__file__).with_name("static")
_BUNDLE_PATH = _STATIC_DIR / "redoc.standalone.js"
_TENANT_SCRIPT_PATH = _STATIC_DIR / "docs-tenant.js"

#: Only the self-hosted bundle may run on these pages: no CDN, no inline
#: script. ReDoc injects its own element styles at runtime, hence
#: ``'unsafe-inline'`` for styles only — never for scripts.
_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; "
    "base-uri 'none'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "frame-ancestors 'self'"
)

_SECURITY_HEADERS = {
    "Content-Security-Policy": _CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}

_PAGE_STYLE = (
    "body{margin:0;font-family:system-ui,-apple-system,sans-serif}"
    "header.topbar{display:flex;gap:1rem;align-items:baseline;padding:.6rem 1rem;"
    "border-bottom:1px solid #e5e7eb;font-size:.85rem}"
    "header.topbar strong{font-size:.95rem}"
    "header.topbar nav{margin-left:auto;display:flex;gap:1rem}"
    "header.topbar a{color:#1d4ed8}"
    "main.token{display:flex;gap:.5rem;align-items:center;padding:.6rem 1rem;"
    "border-bottom:1px solid #e5e7eb;font-size:.85rem;flex-wrap:wrap}"
    "main.token input{flex:1 1 24rem;font:inherit;padding:.35rem .5rem}"
    "main.token button{font:inherit;padding:.35rem .8rem;cursor:pointer}"
    "p.error{color:#b91c1c;min-height:1.2em;margin:.4rem 1rem}"
)

_DOCS_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>JustERP API reference</title>
<style>{style}</style>
</head>
<body>
<header class="topbar">
<strong>JustERP API reference</strong>
<span>Static deployment document (<a href="/openapi.json">openapi.json</a>)</span>
<nav><a href="/docs/tenant">Per-tenant document</a></nav>
</header>
<redoc spec-url="/openapi.json"></redoc>
<script src="/docs/redoc.standalone.js"></script>
</body>
</html>
""".replace("{style}", _PAGE_STYLE)

_TENANT_DOCS_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>JustERP tenant API reference</title>
<style>{style}</style>
</head>
<body>
<header class="topbar">
<strong>JustERP tenant API reference</strong>
<span>Per-tenant document (only operations your roles allow)</span>
<nav><a href="/docs">Static document</a></nav>
</header>
<main class="token">
<label for="tenant-token">Bearer token</label>
<input id="tenant-token" type="password" autocomplete="off" spellcheck="false"
  placeholder="Paste an access token (GET /auth/token) for your tenant" />
<button id="tenant-load" type="button">Load document</button>
</main>
<p class="error" id="tenant-error" role="alert" aria-live="polite"></p>
<div id="redoc-container"></div>
<script src="/docs/redoc.standalone.js"></script>
<script src="/docs/docs-tenant.js"></script>
</body>
</html>
""".replace("{style}", _PAGE_STYLE)

router = APIRouter(include_in_schema=False)


@router.get("/docs", response_class=HTMLResponse)
async def read_docs() -> HTMLResponse:
    """ReDoc for the static deployment document (no auth, no tenant data)."""
    return HTMLResponse(content=_DOCS_PAGE, headers=_SECURITY_HEADERS)


@router.get("/docs/tenant", response_class=HTMLResponse)
async def read_tenant_docs() -> HTMLResponse:
    """ReDoc shell for the per-tenant document (page itself needs no auth).

    The document fetch happens in the browser with a pasted bearer token
    (see ``docs-tenant.js``); the page carries no tenant data of its own.
    """
    return HTMLResponse(content=_TENANT_DOCS_PAGE, headers=_SECURITY_HEADERS)


@router.get("/docs/redoc.standalone.js")
async def read_redoc_bundle() -> FileResponse:
    """The vendored ReDoc bundle (pinned, MIT, cached immutably)."""
    return FileResponse(
        _BUNDLE_PATH,
        media_type="application/javascript",
        headers={
            **_SECURITY_HEADERS,
            "Cache-Control": "public, max-age=31536000, immutable",
        },
    )


@router.get("/docs/docs-tenant.js")
async def read_tenant_loader() -> FileResponse:
    """The self-hosted per-tenant document loader (no inline script)."""
    return FileResponse(
        _TENANT_SCRIPT_PATH,
        media_type="application/javascript",
        headers={
            **_SECURITY_HEADERS,
            "Cache-Control": "public, max-age=31536000, immutable",
        },
    )


@router.get("/redoc", include_in_schema=False)
async def redirect_redoc() -> RedirectResponse:
    """Old bookmark for the reference UI; ReDoc lives at ``/docs`` now."""
    return RedirectResponse(url="/docs", status_code=307)
