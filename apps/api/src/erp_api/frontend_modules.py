"""Runtime frontend bundles (``ARCHITECTURE.md`` §17.5, Phase 2).

Two routes:

* ``GET /api/v1/frontend-modules/{module}/{version}/{path}`` serves one
  validated bundle file. The code is public and static — no tenant data,
  identical for every tenant — so the route takes no authentication and
  answers with immutable long-cache headers. Only files of INSTALLED
  modules (``meta.installed_module`` state ``installed``) recorded in
  ``meta.frontend_bundle`` are served; anything else is 404. The shell
  fetches the tenant's enabled bundles through the list below and
  imports each entry with dynamic ``import()`` after verifying its SRI
  hash, so a tampered file on disk can never execute.
* ``GET /api/v1/meta/frontend-modules`` lists, for the caller's tenant,
  the enabled runtime modules with their entry URL, SRI hash and
  version (tenant-scoped, rate limited, ETag). A module disabled for
  the tenant is never returned. The response also carries the bundle
  signing configuration: whether signatures are required, the active
  key id, and the public key (JWK) the loader verifies against.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path
from typing import Any

import asyncpg
from erp_core.db import CheckedConnection
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.frontend import (
    SHARED_DEPENDENCIES,
    BundleError,
    bundle_store_dir,
)
from erp_core.frontend import (
    signing_public_key_jwk as _signing_public_key_jwk,
)
from erp_core.frontend import (
    signing_settings as _signing_settings,
)
from erp_core.kernel import KERNEL_NAME
from erp_core.platform import is_valid_module_name
from fastapi import Depends, Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRouter
from packaging.version import InvalidVersion, Version
from pydantic import BaseModel, Field

from erp_api.navigation import enabled_modules_for
from erp_api.owner_db import owner_dsn
from erp_api.ratelimit import require_rate_limit

router = APIRouter(tags=["frontend-modules"])

#: Immutable static code: browsers and CDNs may cache for a year. The URL
#: carries the bundle version and every file its content hash, so a new
#: bundle is always a new URL and stale caches cannot serve old code.
_IMMUTABLE_CACHE = "public, max-age=31536000, immutable"

_CONTENT_TYPES = {
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".map": "application/json; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
}


class FrontendBundleSignatureOut(BaseModel):
    """Ed25519 signature over the raw entry bytes (``bundle.json``)."""

    key_id: str = Field(min_length=1)
    value: str = Field(min_length=1)


class FrontendModuleEntryOut(BaseModel):
    """One enabled runtime module: where to load it and what to check."""

    module: str = Field(min_length=1)
    version: str = Field(min_length=1)
    entry: str = Field(min_length=1)
    integrity: str = Field(min_length=1)
    shared: dict[str, str] = Field(default_factory=dict)
    depends: list[str] = Field(default_factory=list)
    signature: FrontendBundleSignatureOut | None = None
    files: list[dict[str, Any]] = Field(default_factory=list)
    #: The paths of the bundle's menu entries: how the shell knows that a page belongs to a
    #: module whose code it could not load.
    pages: list[str] = Field(default_factory=list)
    #: The route patterns of its pages, as the bundle declares them: those outside the menu too.
    routes: list[str] = Field(default_factory=list)
    #: The modules in ``depends`` that are not installed. One that is installed counts as there,
    #: whether or not it has a frontend of its own.
    missing_depends: list[str] = Field(default_factory=list)


class FrontendSigningOut(BaseModel):
    """Bundle trust on this deployment (§9.15).

    Self-hosted defaults to trusting installed bundles (``required`` is
    false, signatures optional); the hosted service sets
    ``JUSTERP_FRONTEND_SIGNING_REQUIRED=1`` so the loader refuses
    unsigned bundles. ``publicKey`` is the JWK the loader verifies
    against; ``None`` while no key is configured.
    """

    required: bool = False
    key_id: str | None = None
    public_key: dict[str, Any] | None = None


class FrontendModulesResponse(BaseModel):
    """Enabled runtime modules for the caller's tenant plus trust config."""

    modules: list[FrontendModuleEntryOut] = Field(default_factory=list)
    signing: FrontendSigningOut = Field(default_factory=FrontendSigningOut)


def _not_found() -> JSONResponse:
    # One shape for every refusal (unknown module, not installed, no
    # bundle, unknown file, path escape): nothing about the store leaks.
    return JSONResponse(status_code=404, content={"title": "Not found"})


def _entry_url(module: str, version: str, entry: str) -> str:
    return f"/api/v1/frontend-modules/{module}/{version}/{entry}"


def _manifest_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


#: The states in which a dependency is there. One whose upgrade failed (``to_upgrade``) still is.
PRESENT_STATES = ("installed", "to_upgrade")


def _strings(value: Any) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def _entry_out(row: Any, installed: set[str]) -> FrontendModuleEntryOut:
    """One list entry: serving URL and hashes plus the checks the loader needs."""
    manifest = _manifest_dict(row["manifest"])
    shared = manifest.get("shared")
    depends = _strings(manifest.get("depends"))
    raw_signature = manifest.get("signature")
    signature: FrontendBundleSignatureOut | None = None
    if isinstance(raw_signature, dict):
        key_id = raw_signature.get("keyId")
        value = raw_signature.get("value")
        if isinstance(key_id, str) and key_id and isinstance(value, str) and value:
            signature = FrontendBundleSignatureOut(key_id=key_id, value=value)
    files = manifest.get("files")
    navigation = manifest.get("navigation")
    pages = [
        str(item["path"])
        for item in (navigation if isinstance(navigation, list) else [])
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    ]
    return FrontendModuleEntryOut(
        module=str(row["module"]),
        version=str(row["version"]),
        entry=_entry_url(str(row["module"]), str(row["version"]), str(row["entry"])),
        integrity=str(row["integrity"]),
        shared=(
            {str(key): str(value) for key, value in shared.items()}
            if isinstance(shared, dict)
            else {}
        ),
        depends=depends,
        signature=signature,
        files=[dict(item) for item in files] if isinstance(files, list) else [],
        pages=pages,
        routes=_strings(manifest.get("routes")),
        missing_depends=[name for name in depends if name not in installed],
    )


async def build_frontend_modules(
    tx: TransactionContext, *, tenant_id: str
) -> FrontendModulesResponse:
    """Enabled runtime bundles for ``tenant_id`` (installed only)."""
    from uuid import UUID

    enabled = await enabled_modules_for(tx, UUID(tenant_id))
    rows = await tx.connection.fetch(
        "select b.module, b.version, b.entry, b.integrity, b.manifest"
        " from meta.frontend_bundle b"
        " join meta.installed_module i on i.name = b.module and i.state = 'installed'"
        " where b.module = any($1) order by b.module",
        enabled,
    )
    named = sorted(
        {
            name
            for row in rows
            for name in _strings(_manifest_dict(row["manifest"]).get("depends"))
        }
    )
    installed = {
        str(row["name"])
        for row in await tx.connection.fetch(
            "select name from meta.installed_module where state = any($1) and name = any($2)",
            list(PRESENT_STATES),
            named,
        )
    } | {KERNEL_NAME}
    modules = [_entry_out(row, installed) for row in rows]
    required, key_id, public_pem = _signing_settings()
    public_key: dict[str, Any] | None = None
    if public_pem is not None:
        try:
            public_key = _signing_public_key_jwk(public_pem, key_id=key_id)
        except BundleError:
            public_key = None
    return FrontendModulesResponse(
        modules=modules,
        signing=FrontendSigningOut(required=required, key_id=key_id, public_key=public_key),
    )


meta_router = APIRouter(
    prefix="/api/v1/meta", tags=["meta"], dependencies=[Depends(require_rate_limit)]
)


@meta_router.get(
    "/frontend-modules",
    response_model=FrontendModulesResponse,
    responses={304: {"description": "Enabled bundles unchanged (ETag match)"}},
)
async def read_frontend_modules(
    request: Request, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """Return the tenant's enabled runtime frontend modules (§17.5)."""
    response = await build_frontend_modules(tx, tenant_id=ctx.tenant_id)
    fingerprint = hashlib.sha256(
        f"{ctx.tenant_id}:".encode()
        + json.dumps(response.model_dump(mode="json", exclude_none=True), sort_keys=True).encode()
    ).hexdigest()[:16]
    etag = f'"{fingerprint}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(
        content=response.model_dump(mode="json", exclude_none=True), headers={"ETag": etag}
    )


def _safe_request_path(raw: str) -> str | None:
    """Normalize the requested file path, or ``None`` when it escapes."""
    if not raw or raw.startswith("/") or "\\" in raw or "\x00" in raw:
        return None
    parts = raw.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    import posixpath

    normalized = posixpath.normpath(raw)
    if normalized != raw:
        return None
    return normalized


#: How long the installed-bundle index is reused. The file route is anonymous, so a request must
#: never cost a database connection: an unauthenticated client could otherwise exhaust Postgres'
#: connections and take every tenant down. The database is read at most once per interval, for ALL
#: bundles at once, whatever the number of requests or distinct URLs. Installs and removals made by
#: this process invalidate it at once; other replicas see them within the interval.
BUNDLE_INDEX_TTL_SECONDS = 15.0

#: ``module -> (version, {path: sha384})`` for installed modules with a published bundle.
_BundleIndex = dict[str, tuple[str, dict[str, str]]]

_bundle_index_cache: tuple[float, _BundleIndex] | None = None
_bundle_index_lock: asyncio.Lock | None = None


def invalidate_bundle_index() -> None:
    """Forget the cached index (called after a bundle is published or removed)."""
    global _bundle_index_cache
    _bundle_index_cache = None


def _index_from_rows(rows: list[Any]) -> _BundleIndex:
    index: _BundleIndex = {}
    for row in rows:
        files = row["files"]
        if isinstance(files, str):
            try:
                files = json.loads(files)
            except json.JSONDecodeError:
                continue
        if not isinstance(files, list):
            continue
        hashes = {
            str(item["path"]): str(item.get("sha384") or "")
            for item in files
            if isinstance(item, dict) and isinstance(item.get("path"), str)
        }
        index[str(row["module"])] = (str(row["version"]), hashes)
    return index


async def _bundle_index() -> _BundleIndex:
    """The installed-bundle index, refreshed at most once per interval (single flight)."""
    global _bundle_index_cache, _bundle_index_lock
    cached = _bundle_index_cache
    if cached is not None and cached[0] > time.monotonic():
        return cached[1]
    if _bundle_index_lock is None:
        _bundle_index_lock = asyncio.Lock()
    async with _bundle_index_lock:
        cached = _bundle_index_cache
        if cached is not None and cached[0] > time.monotonic():
            return cached[1]
        conn = await asyncpg.connect(owner_dsn(), connection_class=CheckedConnection)
        try:
            rows = await conn.fetch(
                "select b.module, b.version, b.files from meta.frontend_bundle b"
                " join meta.installed_module i on i.name = b.module and i.state = 'installed'"
            )
        finally:
            await conn.close()
        index = _index_from_rows(list(rows))
        _bundle_index_cache = (time.monotonic() + BUNDLE_INDEX_TTL_SECONDS, index)
        return index


@router.get("/api/v1/frontend-modules/{module}/{version}/{path:path}")
async def read_frontend_module_file(
    module: str, version: str, path: str, request: Request
) -> Response:
    """Serve one validated bundle file (public, immutable, installed only)."""
    if not is_valid_module_name(module):
        return _not_found()
    try:
        Version(version)
    except InvalidVersion:
        return _not_found()
    wanted = _safe_request_path(path)
    if wanted is None:
        return _not_found()
    entry = (await _bundle_index()).get(module)
    if entry is None or entry[0] != version:
        return _not_found()
    integrity = entry[1].get(wanted)
    if integrity is None:
        return _not_found()
    disk_path = bundle_store_dir() / module / version / wanted
    try:
        data = disk_path.read_bytes()
    except OSError:
        return _not_found()
    etag = f'"{integrity}"' if integrity else None
    if etag is not None and request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    headers = {
        "Cache-Control": _IMMUTABLE_CACHE,
        "X-Content-Type-Options": "nosniff",
    }
    if etag is not None:
        headers["ETag"] = etag
    return Response(
        content=data,
        media_type=_CONTENT_TYPES.get(Path(wanted).suffix.lower(), "application/octet-stream"),
        headers=headers,
    )


def shared_dependency_versions() -> dict[str, str]:
    """Shell shared-dependency versions for the bundle builder (tests use it)."""
    from erp_core.frontend import current_shared_versions

    return current_shared_versions()


__all__ = [
    "SHARED_DEPENDENCIES",
    "build_frontend_modules",
    "meta_router",
    "router",
]
