"""Tenant and company brand assets (issue #109, ``ARCHITECTURE.md`` §17.7).

``GET /api/v1/meta/branding`` describes the tenant logo and favicon;
``PUT/DELETE /{kind}`` manage each file (Tenant Admin only);
``/{kind}/content`` serves the bytes with an ``ETag`` for the app
shell's logo and the browser favicon. ``/companies/{company_id}``
reports the company files over the tenant files, and
``/companies/{company_id}/{kind}`` (+ ``/content``) mirror the company
theme layering: a company file overrides the tenant one for that
company's users, and removing it falls back to the tenant file.

Files live in ``core.tenant_asset`` (tenant-scoped, audited like
theme rows), not in the document attachment flow: brand assets belong
to the tenant or company, not to a document. Only raster images are
accepted (PNG, JPEG, WebP and ICO, sniffed from magic bytes, never
trusted from the client); SVG is refused with a clear message, because
even a sanitized allowlist cannot prove a borrowed SVG carries no
script or external reference. Uploads are size- and dimension-capped
so one upload cannot bloat the table or the audit row.
"""

from __future__ import annotations

import hashlib
import struct
from datetime import datetime
from typing import Annotated, Any, Final
from uuid import UUID

from erp_core import errors
from erp_core.attachments import sniff_image_type
from erp_core.data import Table, delete_where, raw_write
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.metadata.theme import fetch_brand_asset
from fastapi import Depends, File, Request, Response, UploadFile, status
from fastapi.routing import APIRouter
from pydantic import BaseModel, ConfigDict

from erp_api.companies import parse_company_id, require_admin, require_live_company
from erp_api.ratelimit import require_rate_limit

router = APIRouter(
    prefix="/api/v1/meta/branding",
    tags=["branding"],
    dependencies=[Depends(require_rate_limit)],
)

_LOGO_TYPES: Final = frozenset({"image/png", "image/jpeg", "image/webp", "image/x-icon"})
_FAVICON_TYPES: Final = frozenset({"image/png", "image/x-icon"})

_MAX_LOGO_BYTES: Final = 256 * 1024
_MAX_FAVICON_BYTES: Final = 64 * 1024

#: Decoded-pixel limits (issue #109): a logo is displayed at tens of
#: pixels, so anything larger only wastes table, audit and render
#: budget (and Raff-era bombs stay out).
_MAX_IMAGE_DIMENSION: Final = 2048
_MAX_IMAGE_PIXELS: Final = 8_388_608

_KINDS: Final = ("logo", "favicon")

TENANT_ASSET: Final = Table(
    "core.tenant_asset",
    columns=(
        "company_id",
        "kind",
        "media_type",
        "data",
        "byte_size",
        "sha256",
        "updated_at",
    ),
)


class AssetMeta(BaseModel):
    """One stored brand file; ``url`` serves the bytes."""

    model_config = ConfigDict(extra="forbid")

    media_type: str
    byte_size: int
    updated_at: datetime
    url: str


class BrandingResponse(BaseModel):
    """The tenant's brand files (``None`` where nothing is uploaded)."""

    model_config = ConfigDict(extra="forbid")

    logo: AssetMeta | None = None
    favicon: AssetMeta | None = None


class CompanyBrandingResponse(BaseModel):
    """Company assets over the tenant files they fall back to."""

    model_config = ConfigDict(extra="forbid")

    company_id: str
    company: BrandingResponse
    tenant: BrandingResponse


def _check_kind(kind: str) -> str:
    """Brand asset kinds (logo, favicon); anything else is a 404."""
    if kind not in _KINDS:
        raise errors.NotFound(f"Unknown brand asset {kind!r}")
    return kind


def _content_response(request: Request, row: Any, *, scope: str) -> Response:
    """Serve stored bytes with hardening headers, a real ETag and 304s.

    ``nosniff`` + a sandboxed CSP + explicit inline disposition (raster
    bytes carry no active content, and the headers state that); a
    matching ``If-None-Match`` answers 304 instead of resending up to
    256 KiB. ``X-Brand-Scope`` names which scope served the bytes, so a
    company URL falling back to the tenant file says so explicitly.
    """
    etag = f'"{row["sha256"]}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return Response(
        content=bytes(row["data"]),
        media_type=str(row["media_type"]),
        headers={
            "ETag": etag,
            "Cache-Control": "private, no-cache",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
            "Content-Disposition": "inline",
            "X-Brand-Scope": scope,
        },
    )


def _require_admin(ctx: CurrentContext) -> None:
    require_admin(ctx, action="Brand asset writes")


def _asset_error(kind: str, message: str) -> errors.ValidationError:
    return errors.ValidationError(
        f"Invalid {kind}: {message}",
        field_errors=[{"field": "file", "message": message}],
    )


def _sniff_ico(head: bytes) -> bool:
    """ICO magic: reserved zero word, type one, at least one entry."""
    return len(head) >= 6 and head[0:4] == b"\x00\x00\x01\x00" and head[4] > 0


def _image_dimensions(data: bytes, media_type: str) -> tuple[int, int]:
    """Decoded pixel dimensions from the image header (issue #109).

    Bounds what the server will ever decode: a tiny file claiming
    gigapixel dimensions (a decompression bomb) is a 400 naming the
    file. Raises :class:`errors.ValidationError` via ``_asset_error``.
    """
    kind = "logo" if media_type != "image/x-icon" else "favicon"
    try:
        if media_type == "image/png":
            if len(data) < 24 or data[12:16] != b"IHDR":
                raise ValueError("missing IHDR")
            width, height = struct.unpack(">II", data[16:24])
        elif media_type == "image/jpeg":
            width, height = _jpeg_dimensions(data)
        elif media_type == "image/webp":
            width, height = _webp_dimensions(data)
        elif media_type == "image/x-icon":
            if len(data) < 8:
                raise ValueError("truncated")
            width, height = data[6] or 256, data[7] or 256
        else:  # pragma: no cover - allowlist pins the types above
            raise ValueError("unsupported")
    except (ValueError, struct.error) as exc:
        raise _asset_error(kind, f"image header is corrupt ({exc})") from exc
    if width < 1 or height < 1:
        raise _asset_error(kind, "image has no pixels")
    if (
        width > _MAX_IMAGE_DIMENSION
        or height > _MAX_IMAGE_DIMENSION
        or width * height > _MAX_IMAGE_PIXELS
    ):
        raise _asset_error(
            kind,
            f"image is too large: at most {_MAX_IMAGE_DIMENSION}px per side"
            f" and {_MAX_IMAGE_PIXELS // 1_000_000}MP",
        )
    return width, height


def _jpeg_dimensions(data: bytes) -> tuple[int, int]:
    """Dimensions from the first baseline/progressive SOF marker."""
    pos = 2  # skip SOI
    while pos + 4 < len(data):
        if data[pos] != 0xFF:
            pos += 1
            continue
        marker = data[pos + 1]
        if marker in (0xC0, 0xC1, 0xC2, 0xC3):
            height = struct.unpack(">H", data[pos + 5 : pos + 7])[0]
            width = struct.unpack(">H", data[pos + 7 : pos + 9])[0]
            return width, height
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        length = struct.unpack(">H", data[pos + 2 : pos + 4])[0]
        if length < 2:
            break
        pos += 2 + length
    raise ValueError("no SOF marker")


def _webp_dimensions(data: bytes) -> tuple[int, int]:
    """Canvas dimensions for lossy, lossless and extended WebP."""
    if len(data) < 12 or data[0:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("not a WebP")
    chunk = data[12:16]
    if chunk == b"VP8 ":
        # Payload: 3-byte frame tag, 3-byte start code, then width/height.
        if len(data) < 30 or data[23:26] != b"\x9d\x01\x2a":
            raise ValueError("truncated VP8 header")
        width = struct.unpack("<H", data[26:28])[0] & 0x3FFF
        height = struct.unpack("<H", data[28:30])[0] & 0x3FFF
        return width, height
    if chunk == b"VP8L":
        # Payload: 0x2F signature, then 14-bit width-1 / height-1.
        if len(data) < 25 or data[20] != 0x2F:
            raise ValueError("truncated VP8L header")
        packed = struct.unpack("<I", data[21:25])[0]
        return (packed & 0x3FFF) + 1, ((packed >> 14) & 0x3FFF) + 1
    if chunk == b"VP8X":
        # Payload: flags(1) + reserved(3) + canvas width-1 / height-1 (3 each).
        if len(data) < 30:
            raise ValueError("truncated VP8X header")
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        return width, height
    raise ValueError("unsupported chunk")


async def _read_upload(kind: str, file: UploadFile) -> tuple[bytes, str]:
    """Read and validate one brand upload; returns ``(bytes, media_type)``.

    Raster only (PNG, JPEG, WebP, ICO): SVG is refused with a clear
    message, because even a sanitized allowlist cannot prove a borrowed
    SVG carries no script or external reference. The read is bounded at
    ``cap + 1`` bytes so an oversized body is rejected without
    buffering it whole; magic bytes (not the client MIME) decide the
    type, and the header dimensions cap what the server will decode.
    """
    allowed = _LOGO_TYPES if kind == "logo" else _FAVICON_TYPES
    cap = _MAX_LOGO_BYTES if kind == "logo" else _MAX_FAVICON_BYTES
    data = await file.read(cap + 1)
    if not data:
        raise _asset_error(kind, "file is empty")
    if len(data) > cap:
        raise _asset_error(kind, f"file must be at most {cap // 1024} KiB")
    sniffed = sniff_image_type(data[:16])
    media_type: str | None = sniffed if sniffed in allowed else None
    if media_type is None and _sniff_ico(data[:16]) and "image/x-icon" in allowed:
        media_type = "image/x-icon"
    if media_type is None:
        if data.lstrip()[:200].lower().startswith((b"<svg", b"<?xml")):
            raise _asset_error(kind, "SVG is not accepted: upload a PNG, JPEG, WebP or ICO file")
        raise _asset_error(kind, "file is not a PNG, JPEG, WebP or ICO image")
    _image_dimensions(data, media_type)
    return data, media_type


def _meta(kind: str, row: Any, *, company_id: UUID | None) -> AssetMeta:
    base = f"/api/v1/meta/branding/companies/{company_id}/{kind}/content"
    if company_id is None:
        base = f"/api/v1/meta/branding/{kind}/content"
    return AssetMeta(
        media_type=str(row["media_type"]),
        byte_size=int(row["byte_size"]),
        updated_at=row["updated_at"],
        url=base,
    )


async def _load_asset(
    kind: str,
    ctx: CurrentContext,
    tx: TransactionContext,
    company_id: UUID | None,
    *,
    exact: bool = False,
) -> Any | None:
    """One brand row via the shared kernel fetcher (no second SQL dialect)."""
    return await fetch_brand_asset(
        tx.connection,
        tenant_id=ctx.tenant_id,
        kind=kind,
        company_id=company_id,
        exact=exact,
    )


async def _branding(ctx: CurrentContext, tx: TransactionContext) -> BrandingResponse:
    logo = await _load_asset("logo", ctx, tx, None)
    favicon = await _load_asset("favicon", ctx, tx, None)
    return BrandingResponse(
        logo=_meta("logo", logo, company_id=None) if logo is not None else None,
        favicon=_meta("favicon", favicon, company_id=None) if favicon is not None else None,
    )


async def _store_asset(
    kind: str, data: bytes, media_type: str, ctx: CurrentContext, tx: TransactionContext
) -> Any:
    # The conflict target is a partial unique index, which the write
    # layer's upsert cannot name: a raw upsert, still firing the hooks.
    rows = await raw_write(
        tx.connection,
        TENANT_ASSET,
        "insert into core.tenant_asset"
        " (tenant_id, company_id, kind, media_type, data, byte_size, sha256)"
        " values ($1::uuid, null, $2, $3, $4, $5, $6)"
        " on conflict (tenant_id, kind) where company_id is null do update"
        " set media_type = excluded.media_type, data = excluded.data,"
        " byte_size = excluded.byte_size, sha256 = excluded.sha256, updated_at = now()"
        " returning *",
        ctx.tenant_id,
        kind,
        media_type,
        data,
        len(data),
        hashlib.sha256(data).hexdigest(),
        op="upsert",
        pre_read={"kind": kind, "company_id": None},
    )
    if not rows:  # pragma: no cover - INSERT ... RETURNING always yields a row
        raise errors.IntegrationError("Brand upload did not persist")
    return rows[0]


async def _store_company_asset(
    kind: str,
    data: bytes,
    media_type: str,
    company_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
) -> Any:
    # Partial unique index again (see _store_asset): a raw upsert.
    rows = await raw_write(
        tx.connection,
        TENANT_ASSET,
        "insert into core.tenant_asset"
        " (tenant_id, company_id, kind, media_type, data, byte_size, sha256)"
        " values ($1::uuid, $2, $3, $4, $5, $6, $7)"
        " on conflict (tenant_id, company_id, kind) where company_id is not null do update"
        " set media_type = excluded.media_type, data = excluded.data,"
        " byte_size = excluded.byte_size, sha256 = excluded.sha256, updated_at = now()"
        " returning *",
        ctx.tenant_id,
        company_id,
        kind,
        media_type,
        data,
        len(data),
        hashlib.sha256(data).hexdigest(),
        op="upsert",
        pre_read={"company_id": company_id, "kind": kind},
    )
    if not rows:  # pragma: no cover - INSERT ... RETURNING always yields a row
        raise errors.IntegrationError("Brand upload did not persist")
    return rows[0]


async def _delete_asset(kind: str, tx: TransactionContext, company_id: UUID | None) -> None:
    deleted = await delete_where(
        tx.connection, TENANT_ASSET, {"kind": kind, "company_id": company_id}
    )
    if not deleted:
        raise errors.NotFound(f"No {kind} is stored")


@router.get("", response_model=BrandingResponse, summary="Describe the tenant's logo and favicon")
async def read_branding(ctx: CurrentContext, tx: TransactionContext) -> BrandingResponse:
    """Return the tenant brand files (``None`` where nothing is uploaded)."""
    return await _branding(ctx, tx)


@router.put(
    "/{kind}",
    response_model=AssetMeta,
    summary="Upload the tenant logo or favicon (Tenant Admin only)",
    responses={
        400: {"description": "Not an accepted image, or too large."},
        404: {"description": "Unknown asset kind."},
    },
)
async def write_asset(
    kind: str,
    file: Annotated[UploadFile, File(...)],
    ctx: CurrentContext,
    tx: TransactionContext,
) -> AssetMeta:
    """Validate and store one tenant brand file; replaces any previous upload."""
    _require_admin(ctx)
    _check_kind(kind)
    data, media_type = await _read_upload(kind, file)
    row = await _store_asset(kind, data, media_type, ctx, tx)
    return _meta(kind, row, company_id=None)


@router.delete(
    "/{kind}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove the tenant logo or favicon (Tenant Admin only)",
    responses={404: {"description": "Unknown kind or nothing is stored."}},
)
async def delete_asset(kind: str, ctx: CurrentContext, tx: TransactionContext) -> None:
    """Remove one tenant brand file; the shell falls back to the default."""
    _require_admin(ctx)
    _check_kind(kind)
    await _delete_asset(kind, tx, None)


@router.get(
    "/{kind}/content",
    summary="Serve the tenant logo or favicon bytes",
    responses={
        404: {"description": "Unknown kind or nothing is stored."},
    },
)
async def read_asset_content(
    kind: str, request: Request, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """Serve the stored brand file with its media type and an ETag."""
    _check_kind(kind)
    row = await _load_asset(kind, ctx, tx, None)
    if row is None:
        raise errors.NotFound(f"No {kind} is stored")
    return _content_response(request, row, scope="tenant")


@router.get(
    "/companies/{company_id}",
    response_model=CompanyBrandingResponse,
    summary="Describe a company's brand files over the tenant files",
    responses={404: {"description": "Unknown company."}},
)
async def read_company_branding(
    company_id: str, ctx: CurrentContext, tx: TransactionContext
) -> CompanyBrandingResponse:
    """Return the company assets plus the tenant files they fall back to."""
    parsed = parse_company_id(company_id)
    await require_live_company(parsed, ctx, tx)
    company_logo = await _load_asset("logo", ctx, tx, parsed, exact=True)
    company_favicon = await _load_asset("favicon", ctx, tx, parsed, exact=True)
    return CompanyBrandingResponse(
        company_id=str(parsed),
        company=BrandingResponse(
            logo=_meta("logo", company_logo, company_id=parsed)
            if company_logo is not None
            else None,
            favicon=_meta("favicon", company_favicon, company_id=parsed)
            if company_favicon is not None
            else None,
        ),
        tenant=await _branding(ctx, tx),
    )


@router.put(
    "/companies/{company_id}/{kind}",
    response_model=AssetMeta,
    summary="Upload a company's logo or favicon (Tenant Admin only)",
    responses={
        400: {"description": "Not an accepted image, or too large."},
        404: {"description": "Unknown company or asset kind."},
    },
)
async def write_company_asset(
    company_id: str,
    kind: str,
    file: Annotated[UploadFile, File(...)],
    ctx: CurrentContext,
    tx: TransactionContext,
) -> AssetMeta:
    """Validate and store one company brand file; it overrides the tenant one."""
    _require_admin(ctx)
    _check_kind(kind)
    parsed = parse_company_id(company_id)
    await require_live_company(parsed, ctx, tx)
    data, media_type = await _read_upload(kind, file)
    row = await _store_company_asset(kind, data, media_type, parsed, ctx, tx)
    return _meta(kind, row, company_id=parsed)


@router.delete(
    "/companies/{company_id}/{kind}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a company's logo or favicon (Tenant Admin only)",
    responses={404: {"description": "Unknown company, kind, or nothing is stored."}},
)
async def delete_company_asset(
    company_id: str, kind: str, ctx: CurrentContext, tx: TransactionContext
) -> None:
    """Remove one company brand file; the tenant file applies again."""
    _require_admin(ctx)
    _check_kind(kind)
    parsed = parse_company_id(company_id)
    await require_live_company(parsed, ctx, tx)
    await _delete_asset(kind, tx, parsed)


@router.get(
    "/companies/{company_id}/{kind}/content",
    summary="Serve a company's effective brand file (company, else tenant)",
    responses={404: {"description": "Unknown company, kind, or nothing is stored."}},
)
async def read_company_asset_content(
    company_id: str, kind: str, request: Request, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """Serve the company brand file, falling back to the tenant file."""
    _check_kind(kind)
    parsed = parse_company_id(company_id)
    await require_live_company(parsed, ctx, tx)
    row = await _load_asset(kind, ctx, tx, parsed, exact=True)
    scope = "company"
    if row is None:
        row = await _load_asset(kind, ctx, tx, None)
        scope = "tenant"
    if row is None:
        raise errors.NotFound(f"No {kind} is stored")
    return _content_response(request, row, scope=scope)
