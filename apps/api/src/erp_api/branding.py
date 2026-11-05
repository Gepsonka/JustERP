"""Tenant and company brand assets (issue #109, ``ARCHITECTURE.md`` §17.7).

``GET /api/v1/meta/branding`` describes the tenant logo and favicon;
``PUT/DELETE`` manage each file (Tenant Admin only); ``/content``
serves the bytes with an ``ETag`` for the app shell's logo and the
browser favicon. ``/companies/{company_id}`` mirrors the company theme
layering: a company asset overrides the tenant one for that company's
users, and removing it falls back to the tenant file.

Files live in ``core.tenant_asset`` (tenant-scoped RLS, audited like
theme rows), not in the document attachment flow: brand assets belong
to the tenant or company, not to a document. Only raster images
(PNG/JPEG/WebP, sniffed from magic bytes, never trusted from the
client) and structurally safe SVG (no scripts, handlers, or
``javascript:`` URLs) are accepted, and both are size-capped so one
upload cannot bloat the table or the audit row.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Any, Final
from uuid import UUID
from xml.etree import ElementTree

from erp_core import errors
from erp_core.attachments import sniff_image_type
from erp_core.deps import CurrentContext, TransactionContext
from fastapi import Depends, File, Response, UploadFile, status
from fastapi.routing import APIRouter
from pydantic import BaseModel, ConfigDict

from erp_api.ratelimit import require_rate_limit

router = APIRouter(
    prefix="/api/v1/meta/branding",
    tags=["branding"],
    dependencies=[Depends(require_rate_limit)],
)

_ADMIN_ROLE: Final = "Tenant Admin"

_LOGO_TYPES: Final = frozenset({"image/png", "image/jpeg", "image/webp", "image/svg+xml"})
_FAVICON_TYPES: Final = frozenset({"image/png", "image/svg+xml"})

_MAX_LOGO_BYTES: Final = 256 * 1024
_MAX_FAVICON_BYTES: Final = 64 * 1024

_KINDS: Final = ("logo", "favicon")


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


def _require_admin(ctx: CurrentContext) -> None:
    if _ADMIN_ROLE not in ctx.roles:
        raise errors.PermissionDenied("Brand asset writes need the Tenant Admin role")


def _parse_company_id(company_id: str) -> UUID:
    try:
        return UUID(company_id)
    except ValueError:
        raise errors.ValidationError(
            f"Unknown company {company_id!r}",
            field_errors=[{"field": "company_id", "message": "must be a UUID"}],
        ) from None


async def _require_live_company(
    company_id: UUID, ctx: CurrentContext, tx: TransactionContext
) -> None:
    exists = await tx.connection.fetchval(
        "select 1 from core.company"
        " where tenant_id = $1::uuid and id = $2 and deleted_at is null",
        ctx.tenant_id,
        company_id,
    )
    if exists is None:
        raise errors.NotFound(f"Unknown company {company_id}")


def _check_svg(data: bytes, *, kind: str) -> None:
    """Accept only script-free SVG: parsed XML, an ``svg`` root, no event
    handlers and no ``javascript:`` URLs. Anything else is a 400."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _asset_error(kind, "SVG must be UTF-8 text") from None
    if len(text) > _MAX_LOGO_BYTES:
        raise _asset_error(kind, "file is too large")
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError:
        raise _asset_error(kind, "SVG does not parse as XML") from None
    tag = root.tag.rpartition("}")[2] if "}" in root.tag else root.tag
    if tag.lower() != "svg":
        raise _asset_error(kind, "SVG root element must be <svg>")
    for element in root.iter():
        name = element.tag.rpartition("}")[2] if "}" in element.tag else element.tag
        if "script" in name.lower():
            raise _asset_error(kind, "SVG must not contain scripts")
        for attr, value in element.attrib.items():
            local = attr.rpartition("}")[2] if "}" in attr else attr
            if local.lower().startswith("on"):
                raise _asset_error(kind, "SVG must not carry event handlers")
            if "javascript:" in value.lower().replace(" ", ""):
                raise _asset_error(kind, "SVG must not contain javascript: URLs")


def _asset_error(kind: str, message: str) -> errors.ValidationError:
    return errors.ValidationError(
        f"Invalid {kind}: {message}",
        field_errors=[{"field": "file", "message": message}],
    )


async def _read_upload(kind: str, file: UploadFile) -> tuple[bytes, str]:
    """Read and validate one brand upload; returns ``(bytes, media_type)``."""
    allowed = _LOGO_TYPES if kind == "logo" else _FAVICON_TYPES
    cap = _MAX_LOGO_BYTES if kind == "logo" else _MAX_FAVICON_BYTES
    data = await file.read()
    if len(data) > cap or not data:
        raise _asset_error(kind, f"file must be 1-{cap // 1024} KiB")
    sniffed = sniff_image_type(data[:16])
    if sniffed is not None:
        if sniffed not in allowed:
            raise _asset_error(kind, f"{sniffed} is not accepted for {kind}")
        return data, sniffed
    stripped = data.lstrip()[:200].lower()
    if stripped.startswith(b"<svg") or stripped.startswith(b"<?xml"):
        if "image/svg+xml" not in allowed:
            raise _asset_error(kind, "SVG is not accepted for favicon")
        _check_svg(data, kind=kind)
        return data, "image/svg+xml"
    raise _asset_error(kind, "file is not a PNG, JPEG, WebP, or SVG image")


def _meta(kind: str, row: Any, *, company_id: UUID | None) -> AssetMeta:
    base = f"/api/v1/meta/branding/companies/{company_id}/{kind}/content"
    if company_id is None:
        base = f"/api/v1/meta/branding/{kind}/content"
    return AssetMeta(
        media_type=str(row["media_type"]),
        byte_size=len(bytes(row["data"])),
        updated_at=row["updated_at"],
        url=base,
    )


async def _load_asset(
    kind: str, ctx: CurrentContext, tx: TransactionContext, company_id: UUID | None
) -> Any | None:
    if company_id is None:
        return await tx.connection.fetchrow(
            "select media_type, data, updated_at from core.tenant_asset"
            " where tenant_id = $1::uuid and kind = $2 and company_id is null",
            ctx.tenant_id,
            kind,
        )
    return await tx.connection.fetchrow(
        "select media_type, data, updated_at from core.tenant_asset"
        " where tenant_id = $1::uuid and kind = $2 and company_id = $3",
        ctx.tenant_id,
        kind,
        company_id,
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
) -> None:
    await tx.connection.execute(
        "insert into core.tenant_asset (tenant_id, company_id, kind, media_type, data)"
        " values ($1::uuid, null, $2, $3, $4)"
        " on conflict (tenant_id, kind) where company_id is null do update"
        " set media_type = excluded.media_type, data = excluded.data, updated_at = now()",
        ctx.tenant_id,
        kind,
        media_type,
        data,
    )


async def _store_company_asset(
    kind: str,
    data: bytes,
    media_type: str,
    company_id: UUID,
    ctx: CurrentContext,
    tx: TransactionContext,
) -> None:
    await tx.connection.execute(
        "insert into core.tenant_asset (tenant_id, company_id, kind, media_type, data)"
        " values ($1::uuid, $2, $3, $4, $5)"
        " on conflict (tenant_id, company_id, kind) where company_id is not null do update"
        " set media_type = excluded.media_type, data = excluded.data, updated_at = now()",
        ctx.tenant_id,
        company_id,
        kind,
        media_type,
        data,
    )


async def _delete_asset(
    kind: str, ctx: CurrentContext, tx: TransactionContext, company_id: UUID | None
) -> None:
    if company_id is None:
        deleted = await tx.connection.execute(
            "delete from core.tenant_asset"
            " where tenant_id = $1::uuid and kind = $2 and company_id is null",
            ctx.tenant_id,
            kind,
        )
    else:
        deleted = await tx.connection.execute(
            "delete from core.tenant_asset"
            " where tenant_id = $1::uuid and kind = $2 and company_id = $3",
            ctx.tenant_id,
            kind,
            company_id,
        )
    if deleted.split()[-1] == "0":
        raise errors.NotFound(f"No {kind} is stored")


@router.get("", response_model=BrandingResponse, summary="Describe the tenant's logo and favicon")
async def read_branding(ctx: CurrentContext, tx: TransactionContext) -> BrandingResponse:
    """Return the tenant brand files (``None`` where nothing is uploaded)."""
    return await _branding(ctx, tx)


@router.put(
    "/logo",
    response_model=AssetMeta,
    summary="Upload the tenant logo (Tenant Admin only)",
    responses={400: {"description": "Not an accepted image, or too large."}},
)
async def write_logo(
    file: Annotated[UploadFile, File(...)], ctx: CurrentContext, tx: TransactionContext
) -> AssetMeta:
    """Validate and store the tenant logo; replaces any previous upload."""
    _require_admin(ctx)
    data, media_type = await _read_upload("logo", file)
    await _store_asset("logo", data, media_type, ctx, tx)
    row = await _load_asset("logo", ctx, tx, None)
    assert row is not None
    return _meta("logo", row, company_id=None)


@router.delete(
    "/logo",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove the tenant logo (Tenant Admin only)",
    responses={404: {"description": "No logo is stored."}},
)
async def delete_logo(ctx: CurrentContext, tx: TransactionContext) -> None:
    """Remove the tenant logo; the shell falls back to the tenant name."""
    _require_admin(ctx)
    await _delete_asset("logo", ctx, tx, None)
    return None


@router.put(
    "/favicon",
    response_model=AssetMeta,
    summary="Upload the tenant favicon (Tenant Admin only)",
    responses={400: {"description": "Not an accepted image, or too large."}},
)
async def write_favicon(
    file: Annotated[UploadFile, File(...)], ctx: CurrentContext, tx: TransactionContext
) -> AssetMeta:
    """Validate and store the tenant favicon; replaces any previous upload."""
    _require_admin(ctx)
    data, media_type = await _read_upload("favicon", file)
    await _store_asset("favicon", data, media_type, ctx, tx)
    row = await _load_asset("favicon", ctx, tx, None)
    assert row is not None
    return _meta("favicon", row, company_id=None)


@router.delete(
    "/favicon",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove the tenant favicon (Tenant Admin only)",
    responses={404: {"description": "No favicon is stored."}},
)
async def delete_favicon(ctx: CurrentContext, tx: TransactionContext) -> None:
    """Remove the tenant favicon; the browser default applies again."""
    _require_admin(ctx)
    await _delete_asset("favicon", ctx, tx, None)
    return None


@router.get(
    "/logo/content",
    summary="Serve the tenant logo bytes",
    responses={404: {"description": "No logo is stored."}},
)
async def read_logo_content(ctx: CurrentContext, tx: TransactionContext) -> Any:
    """Serve the stored logo with its media type and an ETag."""
    row = await _load_asset("logo", ctx, tx, None)
    if row is None:
        raise errors.NotFound("No logo is stored")
    data = bytes(row["data"])
    return Response(
        content=data,
        media_type=str(row["media_type"]),
        headers={
            "ETag": f'"{hashlib.sha256(data).hexdigest()}"',
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.get(
    "/favicon/content",
    summary="Serve the tenant favicon bytes",
    responses={404: {"description": "No favicon is stored."}},
)
async def read_favicon_content(ctx: CurrentContext, tx: TransactionContext) -> Any:
    """Serve the stored favicon with its media type and an ETag."""
    row = await _load_asset("favicon", ctx, tx, None)
    if row is None:
        raise errors.NotFound("No favicon is stored")
    data = bytes(row["data"])
    return Response(
        content=data,
        media_type=str(row["media_type"]),
        headers={
            "ETag": f'"{hashlib.sha256(data).hexdigest()}"',
            "Cache-Control": "private, max-age=3600",
        },
    )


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
    parsed = _parse_company_id(company_id)
    await _require_live_company(parsed, ctx, tx)
    company_logo = await _load_asset("logo", ctx, tx, parsed)
    company_favicon = await _load_asset("favicon", ctx, tx, parsed)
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
    "/companies/{company_id}/logo",
    response_model=AssetMeta,
    summary="Upload a company's logo (Tenant Admin only)",
    responses={
        400: {"description": "Not an accepted image, or too large."},
        404: {"description": "Unknown company."},
    },
)
async def write_company_logo(
    company_id: str,
    file: Annotated[UploadFile, File(...)],
    ctx: CurrentContext,
    tx: TransactionContext,
) -> AssetMeta:
    """Validate and store the company logo; it overrides the tenant logo."""
    _require_admin(ctx)
    parsed = _parse_company_id(company_id)
    await _require_live_company(parsed, ctx, tx)
    data, media_type = await _read_upload("logo", file)
    await _store_company_asset("logo", data, media_type, parsed, ctx, tx)
    row = await _load_asset("logo", ctx, tx, parsed)
    assert row is not None
    return _meta("logo", row, company_id=parsed)


@router.delete(
    "/companies/{company_id}/logo",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a company's logo (Tenant Admin only)",
    responses={404: {"description": "Unknown company or no logo is stored."}},
)
async def delete_company_logo(
    company_id: str, ctx: CurrentContext, tx: TransactionContext
) -> None:
    """Remove the company logo; the tenant logo applies again."""
    _require_admin(ctx)
    parsed = _parse_company_id(company_id)
    await _require_live_company(parsed, ctx, tx)
    await _delete_asset("logo", ctx, tx, parsed)
    return None


@router.put(
    "/companies/{company_id}/favicon",
    response_model=AssetMeta,
    summary="Upload a company's favicon (Tenant Admin only)",
    responses={
        400: {"description": "Not an accepted image, or too large."},
        404: {"description": "Unknown company."},
    },
)
async def write_company_favicon(
    company_id: str,
    file: Annotated[UploadFile, File(...)],
    ctx: CurrentContext,
    tx: TransactionContext,
) -> AssetMeta:
    """Validate and store the company favicon; it overrides the tenant one."""
    _require_admin(ctx)
    parsed = _parse_company_id(company_id)
    await _require_live_company(parsed, ctx, tx)
    data, media_type = await _read_upload("favicon", file)
    await _store_company_asset("favicon", data, media_type, parsed, ctx, tx)
    row = await _load_asset("favicon", ctx, tx, parsed)
    assert row is not None
    return _meta("favicon", row, company_id=parsed)


@router.delete(
    "/companies/{company_id}/favicon",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a company's favicon (Tenant Admin only)",
    responses={404: {"description": "Unknown company or no favicon is stored."}},
)
async def delete_company_favicon(
    company_id: str, ctx: CurrentContext, tx: TransactionContext
) -> None:
    """Remove the company favicon; the tenant favicon applies again."""
    _require_admin(ctx)
    parsed = _parse_company_id(company_id)
    await _require_live_company(parsed, ctx, tx)
    await _delete_asset("favicon", ctx, tx, parsed)
    return None


@router.get(
    "/companies/{company_id}/logo/content",
    summary="Serve a company's effective logo (company, else tenant)",
    responses={404: {"description": "Unknown company or no logo is stored."}},
)
async def read_company_logo_content(
    company_id: str, ctx: CurrentContext, tx: TransactionContext
) -> Any:
    """Serve the company logo, falling back to the tenant logo."""
    parsed = _parse_company_id(company_id)
    await _require_live_company(parsed, ctx, tx)
    row = await _load_asset("logo", ctx, tx, parsed)
    if row is None:
        row = await _load_asset("logo", ctx, tx, None)
    if row is None:
        raise errors.NotFound("No logo is stored")
    data = bytes(row["data"])
    return Response(
        content=data,
        media_type=str(row["media_type"]),
        headers={
            "ETag": f'"{hashlib.sha256(data).hexdigest()}"',
            "Cache-Control": "private, max-age=3600",
        },
    )


@router.get(
    "/companies/{company_id}/favicon/content",
    summary="Serve a company's effective favicon (company, else tenant)",
    responses={404: {"description": "Unknown company or no favicon is stored."}},
)
async def read_company_favicon_content(
    company_id: str, ctx: CurrentContext, tx: TransactionContext
) -> Any:
    """Serve the company favicon, falling back to the tenant favicon."""
    parsed = _parse_company_id(company_id)
    await _require_live_company(parsed, ctx, tx)
    row = await _load_asset("favicon", ctx, tx, parsed)
    if row is None:
        row = await _load_asset("favicon", ctx, tx, None)
    if row is None:
        raise errors.NotFound("No favicon is stored")
    data = bytes(row["data"])
    return Response(
        content=data,
        media_type=str(row["media_type"]),
        headers={
            "ETag": f'"{hashlib.sha256(data).hexdigest()}"',
            "Cache-Control": "private, max-age=3600",
        },
    )
