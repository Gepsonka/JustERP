"""Tests for the brand asset API (issue #109, §17.7, §20).

``GET/PUT/DELETE /api/v1/meta/branding/{logo,favicon}`` and the company
variants run against the branch database with per-test tenants; everything
seeded is deleted afterwards. The suite covers the admin-only write gate,
readable-by-any-member GET, tenant isolation, company fallback to the
tenant file, upload validation (magic bytes, SVG safety, size caps), and
the audit rows.
"""

from __future__ import annotations

import os
import struct
import uuid
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI

# Every test here seeds tenants, members and assets in the real database.
pytestmark = pytest.mark.db

ADMIN_DSN = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
)

_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    b"\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS"
    b"\xde\x00\x00\x00\x0cIDATx\x9cc```\x00"
    b"\x00\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEN"
    b"D\xaeB`\x82"
)

_JPEG = (
    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01"
    b"\x00\x01\x00\x00\xff\xdb\x00C\x00\x00\x01\x02\x03\x04\x05\x06"
    b"\x07\x08\t\n\x0b\x0c\r\x0e\x0f\x10\x11\x12\x13\x14\x15\x16"
    b'\x17\x18\x19\x1a\x1b\x1c\x1d\x1e\x1f !"#$%&'
    b"'()*+,-./0123456"
    b"789:;<=>?\xff\xc0\x00\x0b\x08\x00\x01"
    b"\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f\x00\x00\x01\x05\x01\x01"
    b"\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x01\x02\x03\x04"
    b"\x05\x06\x07\x08\t\n\x0b\xff\xda\x00\x08\x01\x01\x00\x00?"
    b"\x00\xd2\xcf \xff\xd9"
)

_WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8 \x0e\x00\x00\x00\x00\x00\x00\x9d\x01*\x01\x00\x01\x00"

_ICO = (
    b"\x00\x00\x01\x00\x01\x00\x01\x01\x00\x00\x01\x00 \x00d\x00"
    b"\x00\x00\x16\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
)

_GIF = (
    b"GIF89a\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
    b"\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00"
)

_SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="10" height="10"/></svg>'

_EVIL_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg"><a href="java&#9;script:alert(1)"><rect/></a></svg>'
)

_SCRIPT_SVG = (
    b"<svg><foreignObj"
    b"ect><iframe srcd"
    b'oc="<script>aler'
    b't(1)</script>"><'
    b"/iframe></foreig"
    b"nObject></svg>"
)

_PI_SVG = b'<?xml-stylesheet href="javascript:alert(1)"?><svg xmlns="http://www.w3.org/2000/svg"/>'
_SET_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg">'
    b'<set attributeName="href" to="java&#9;script:alert(1)"/>'
)
_USE_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg"><use href="https://evil.example/x.svg#y"/></svg>'
)
_IMG_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg"><image href="https://evil.example/x.png"/></svg>'
)
_IMPORT_SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><style>@import url("https://evil.example/x.css")</style></svg>'
_DOCTYPE_SVG = b'<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg xmlns="http://www.w3.org/2000/svg"/>'

_PNG_GIANTDIM = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    b"\x00\x00\x10\x00\x00\x00\x10\x00\x08\x02\x00\x00\x00\x90wS"
    b"\xde\x00\x00\x00\x0cIDATx\x9cc```\x00"
    b"\x00\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEN"
    b"D\xaeB`\x82"
)


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    email = f"th109brand-{tag}-{user_id.hex}@test.example"
    slug = f"th109brand-{tag}-{tenant_id.hex[:12]}"
    await admin.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        email,
    )
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"TH109 Brand {tag}",
        slug,
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await admin.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        role_id,
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


async def _make_company(admin: asyncpg.Connection, tenant_id: UUID, tag: str) -> dict[str, UUID]:
    company_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.company (id, tenant_id, name, company_name) VALUES ($1, $2, $3, $4)",
        company_id,
        tenant_id,
        f"th109brandco-{tag}-{company_id.hex[:8]}",
        f"TH109 Brand Co {tag}",
    )
    return {"tenant_id": tenant_id, "company_id": company_id}


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    from erp_core.db import close_pool

    yield
    await close_pool()


@pytest_asyncio.fixture
async def seed() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    company_a = await _make_company(admin, tenant_a["tenant_id"], "a")
    try:
        yield {"tenant_a": tenant_a, "tenant_b": tenant_b, "company_a": company_a}
    finally:
        try:
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM core.tenant_asset WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.user_view_settings WHERE tenant_id = $1",
                    tenant["tenant_id"],
                )
                await admin.execute(
                    "DELETE FROM events.outbox WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.user_role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
                await admin.execute('DELETE FROM core."user" WHERE id = $1', tenant["user_id"])
                await admin.execute(
                    "DELETE FROM core.company WHERE id = $1", company_a["company_id"]
                )
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
                await admin.execute(
                    "DELETE FROM audit.change_log WHERE tenant_id = $1", tenant["tenant_id"]
                )
            for tenant in (tenant_a, tenant_b):
                await admin.execute("DELETE FROM auth.users WHERE id = $1", tenant["user_id"])
        finally:
            invalidate_all_cached()
            await admin.close()


def _ctx_for(member: dict[str, UUID], roles: tuple[str, ...] = ("Tenant Admin",)) -> RequestContext:
    return RequestContext(
        user_id=str(member["user_id"]),
        tenant_id=str(member["tenant_id"]),
        roles=roles,
        platform_admin=False,
        principal_type="user",
        scopes=(),
    )


def _app_for(member: dict[str, UUID], roles: tuple[str, ...] = ("Tenant Admin",)) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return _ctx_for(member, roles)

    app.dependency_overrides[get_request_context] = _override
    return app


async def _request(app: FastAPI, method: str, path: str, **kwargs: Any) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


def _upload(data: bytes, filename: str = "logo.png") -> dict[str, Any]:
    return {"files": {"file": (filename, data, "application/octet-stream")}}


async def _admin(tenant_id: UUID | None = None) -> asyncpg.Connection:
    conn = await asyncpg.connect(ADMIN_DSN)
    if tenant_id is not None:
        await conn.execute("SELECT set_config('app.tenant_id', $1, false)", str(tenant_id))
    return conn


async def test_branding_defaults_to_empty(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    response = await _request(app, "GET", "/api/v1/meta/branding")
    assert response.status_code == 200
    assert response.json() == {"logo": None, "favicon": None}
    missing = await _request(app, "GET", "/api/v1/meta/branding/logo/content")
    assert missing.status_code == 404


async def test_logo_round_trip(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    put = await _request(app, "PUT", "/api/v1/meta/branding/logo", **_upload(_PNG))
    assert put.status_code == 200
    body = put.json()
    assert body["media_type"] == "image/png"
    assert body["byte_size"] == len(_PNG)
    assert body["url"] == "/api/v1/meta/branding/logo/content"

    get = await _request(app, "GET", "/api/v1/meta/branding")
    assert get.json()["logo"]["media_type"] == "image/png"
    assert get.json()["favicon"] is None

    content = await _request(app, "GET", "/api/v1/meta/branding/logo/content")
    assert content.status_code == 200
    assert content.headers["content-type"] == "image/png"
    assert content.content == _PNG
    assert content.headers["ETag"].startswith('"')
    assert content.headers["Cache-Control"] == "private, no-cache"
    assert content.headers["X-Content-Type-Options"] == "nosniff"
    assert content.headers["Content-Security-Policy"] == "sandbox"
    assert content.headers["Content-Disposition"] == "inline"
    assert content.headers["X-Brand-Scope"] == "tenant"

    again = await _request(
        app,
        "GET",
        "/api/v1/meta/branding/logo/content",
        headers={"If-None-Match": content.headers["ETag"]},
    )
    assert again.status_code == 304
    assert again.headers["ETag"] == content.headers["ETag"]

    deleted = await _request(app, "DELETE", "/api/v1/meta/branding/logo")
    assert deleted.status_code == 204
    assert (await _request(app, "GET", "/api/v1/meta/branding")).json()["logo"] is None
    assert (await _request(app, "DELETE", "/api/v1/meta/branding/logo")).status_code == 404


async def test_branding_accepts_raster_types_and_rejects_svg(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    jpeg = await _request(
        app, "PUT", "/api/v1/meta/branding/logo", files={"file": ("l.jpg", _JPEG)}
    )
    assert jpeg.json()["media_type"] == "image/jpeg"
    webp = await _request(
        app, "PUT", "/api/v1/meta/branding/logo", files={"file": ("l.webp", _WEBP)}
    )
    assert webp.json()["media_type"] == "image/webp"
    ico = await _request(
        app, "PUT", "/api/v1/meta/branding/favicon", files={"file": ("f.ico", _ICO)}
    )
    assert ico.json()["media_type"] == "image/x-icon"
    favicon = await _request(
        app,
        "PUT",
        "/api/v1/meta/branding/favicon",
        files={"file": ("f.png", _PNG, "image/png")},
    )
    assert favicon.status_code == 200
    assert favicon.json()["url"] == "/api/v1/meta/branding/favicon/content"
    # Raster only, v1: even a benign SVG states the rule plainly.
    svg = await _request(app, "PUT", "/api/v1/meta/branding/logo", files={"file": ("l.svg", _SVG)})
    assert svg.status_code == 400
    assert "SVG is not accepted" in svg.json()["errors"][0]["message"]


async def test_branding_rejects_hostile_or_oversized_uploads(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    for data, name in [
        (_GIF, "l.gif"),
        (_EVIL_SVG, "evil.svg"),
        (_SCRIPT_SVG, "script.svg"),
        (_PI_SVG, "pi.svg"),
        (_SET_SVG, "set.svg"),
        (_USE_SVG, "use.svg"),
        (_IMG_SVG, "img.svg"),
        (_IMPORT_SVG, "import.svg"),
        (_DOCTYPE_SVG, "doctype.svg"),
        (_SVG, "plain.svg"),
        (b"not an image", "l.txt"),
        (b"", "empty.png"),
        (_PNG_GIANTDIM, "giant.png"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * (256 * 1024), "big.png"),
    ]:
        response = await _request(
            app, "PUT", "/api/v1/meta/branding/logo", files={"file": (name, data)}
        )
        assert response.status_code == 400, name
        assert response.json()["errors"]
    oversized_favicon = await _request(
        app,
        "PUT",
        "/api/v1/meta/branding/favicon",
        files={"file": ("big.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * (64 * 1024))},
    )
    assert oversized_favicon.status_code == 400


async def test_branding_requires_admin(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"], roles=("Viewer",))
    readable = await _request(app, "GET", "/api/v1/meta/branding")
    assert readable.status_code == 200
    put = await _request(app, "PUT", "/api/v1/meta/branding/logo", **_upload(_PNG))
    assert put.status_code == 403
    deleted = await _request(app, "DELETE", "/api/v1/meta/branding/logo")
    assert deleted.status_code == 403


async def test_branding_is_tenant_scoped(seed: dict[str, Any]) -> None:
    app_a = _app_for(seed["tenant_a"])
    app_b = _app_for(seed["tenant_b"])
    put = await _request(app_a, "PUT", "/api/v1/meta/branding/logo", **_upload(_PNG))
    assert put.status_code == 200
    get_b = await _request(app_b, "GET", "/api/v1/meta/branding")
    assert get_b.json() == {"logo": None, "favicon": None}
    assert (await _request(app_b, "GET", "/api/v1/meta/branding/logo/content")).status_code == 404


async def test_company_branding_overrides_tenant(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    company_path = f"/api/v1/meta/branding/companies/{seed['company_a']['company_id']}"
    tenant_put = await _request(app, "PUT", "/api/v1/meta/branding/logo", **_upload(_PNG))
    assert tenant_put.status_code == 200

    empty = await _request(app, "GET", company_path)
    assert empty.status_code == 200
    assert empty.json()["company"] == {"logo": None, "favicon": None}
    assert empty.json()["tenant"]["logo"]["media_type"] == "image/png"

    put = await _request(app, "PUT", f"{company_path}/logo", files={"file": ("l.jpg", _JPEG)})
    assert put.status_code == 200
    assert put.json()["media_type"] == "image/jpeg"
    assert (
        put.json()["url"]
        == f"/api/v1/meta/branding/companies/{seed['company_a']['company_id']}/logo/content"
    )

    content = await _request(app, "GET", f"{company_path}/logo/content")
    assert content.content == _JPEG
    assert content.headers["X-Brand-Scope"] == "company"

    # Favicon falls back to the tenant file (none here); logo falls back after delete.
    assert (await _request(app, "GET", f"{company_path}/favicon/content")).status_code == 404
    deleted = await _request(app, "DELETE", f"{company_path}/logo")
    assert deleted.status_code == 204
    fallback = await _request(app, "GET", f"{company_path}/logo/content")
    assert fallback.content == _PNG
    # The fallback says so explicitly instead of silently serving the tenant file.
    assert fallback.headers["X-Brand-Scope"] == "tenant"
    assert (await _request(app, "DELETE", f"{company_path}/logo")).status_code == 404


async def test_company_branding_unknown_company_404s(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    ghost = f"/api/v1/meta/branding/companies/{uuid.uuid4()}"
    assert (await _request(app, "GET", ghost)).status_code == 404
    assert (await _request(app, "PUT", ghost + "/logo", **_upload(_PNG))).status_code == 404
    assert (await _request(app, "DELETE", ghost + "/logo")).status_code == 404
    assert (await _request(app, "GET", ghost + "/logo/content")).status_code == 404


async def test_company_branding_is_tenant_scoped(seed: dict[str, Any]) -> None:
    app_b = _app_for(seed["tenant_b"])
    path = f"/api/v1/meta/branding/companies/{seed['company_a']['company_id']}/logo"
    assert (await _request(app_b, "GET", path + "/content")).status_code == 404
    assert (await _request(app_b, "PUT", path, **_upload(_PNG))).status_code == 404


async def test_branding_write_is_audited(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    put = await _request(app, "PUT", "/api/v1/meta/branding/logo", **_upload(_PNG))
    assert put.status_code == 200
    admin = await _admin(seed["tenant_a"]["tenant_id"])
    try:
        row = await admin.fetchrow(
            "SELECT diff FROM audit.change_log WHERE tenant_id = $1"
            " AND entity = $2 ORDER BY created_at DESC LIMIT 1",
            seed["tenant_a"]["tenant_id"],
            "core.tenant_asset",
        )
    finally:
        await admin.close()
    assert row is not None, "expected an audit row for the branding write"
    import json as _json

    diff = _json.loads(row["diff"]) if isinstance(row["diff"], str) else dict(row["diff"])
    assert "data" not in diff, "audit must not log the image bytes"
    assert diff["media_type"] == "image/png"
    assert diff["byte_size"] == len(_PNG)
    assert len(diff["sha256"]) == 64
    # The redacted row stays small no matter the upload size.
    assert len(_json.dumps(diff)) < 4096


def _webp_vp8l(width: int, height: int) -> bytes:
    """Minimal VP8L header carrying the given canvas size."""
    packed = ((width - 1) & 0x3FFF) | (((height - 1) & 0x3FFF) << 14)
    body = b"\x2f" + struct.pack("<I", packed) + b"\x00" * 8
    chunk = b"VP8L" + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def _webp_vp8x(width: int, height: int) -> bytes:
    """Minimal VP8X header carrying the given canvas size."""
    body = (
        b"\x00"  # flags
        b"\x00\x00\x00"  # reserved
        + (width - 1).to_bytes(3, "little")
        + (height - 1).to_bytes(3, "little")
    )
    chunk = b"VP8X" + struct.pack("<I", len(body)) + body
    return b"RIFF" + struct.pack("<I", 4 + len(chunk)) + b"WEBP" + chunk


def _jpeg_with_size(width: int, height: int) -> bytes:
    """JPEG whose SOF0 marker claims the given dimensions."""
    sof = b"\xff\xc0\x00\x0b\x08" + struct.pack(">HH", height, width) + b"\x01\x01\x11\x00"
    return (
        b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + sof + b"\xff\xd9"
    )


async def test_branding_rejects_oversized_raster_headers(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    for data, name in [
        # WebP lossless / extended headers whose decoded canvas exceeds the cap.
        (_webp_vp8l(4096, 1), "big-vp8l.webp"),
        (_webp_vp8x(1, 4096), "big-vp8x.webp"),
        # 25 MP JPEG: within byte caps, over the pixel cap.
        (_jpeg_with_size(5000, 5000), "big.jpg"),
    ]:
        response = await _request(
            app, "PUT", "/api/v1/meta/branding/logo", files={"file": (name, data)}
        )
        assert response.status_code == 400, name
        assert response.json()["errors"][0]["field"] == "file"
    # A small VP8L/VP8X still passes (the header parser accepts both).
    for data, name in [
        (_webp_vp8l(64, 64), "small-vp8l.webp"),
        (_webp_vp8x(64, 64), "small-vp8x.webp"),
    ]:
        response = await _request(
            app, "PUT", "/api/v1/meta/branding/logo", files={"file": (name, data)}
        )
        assert response.status_code == 200, name
        assert response.json()["media_type"] == "image/webp"


async def test_branding_magic_bytes_beat_the_filename(seed: dict[str, Any]) -> None:
    app = _app_for(seed["tenant_a"])
    # A lying extension never smuggles another format in: GIF bytes named
    # .png are refused, SVG named .png is refused.
    for data, name in [(_GIF, "logo.png"), (_SVG, "logo.png")]:
        denied = await _request(
            app, "PUT", "/api/v1/meta/branding/logo", files={"file": (name, data)}
        )
        assert denied.status_code == 400, name
    # And a real PNG is stored as PNG whatever the filename or client MIME says.
    for name, mime in [("logo.txt", "text/plain"), ("logo.svg", "image/svg+xml")]:
        ok = await _request(
            app,
            "PUT",
            "/api/v1/meta/branding/logo",
            files={"file": (name, _PNG, mime)},
        )
        assert ok.status_code == 200, name
        assert ok.json()["media_type"] == "image/png"
