"""Tenant configuration as code over the public API (issues #106, #224).

``GET /api/v1/config/export`` returns the caller's tenant as one JSON
document (the merged shape of an export directory: ``config.yaml`` plus
every kind file); ``POST /api/v1/config/plan`` dry-runs an uploaded
document and returns the change plan with conflict detection;
``POST /api/v1/config/apply`` runs the plan transactionally per kind.

Owned by the optional ``config_as_code`` module (``ARCHITECTURE.md``
§9.11): the routes below are relative — the module registers this
router, and the API mounts it at the stable ``api_prefix``
(``/api/v1/config``) plus the default module mount
(``/api/v1/m/config_as_code``).

Tenant Admin only and tenant-scoped: the tenant always comes from the
request context, never from a parameter, so one tenant can never export
or apply another's. The uploaded document is untrusted input — it is
size-limited, validated against the module's
``schemas/config.schema.json`` first, then parsed and applied by
:mod:`erp_config_as_code.engine` (safe YAML is a CLI concern; the API
speaks JSON only). Secret references (``env:VAR``) are resolved from
the API process environment; secret values never appear in any
response.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Any, Final
from uuid import UUID

import jsonschema
from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.modules.registration import Module
from erp_core.sdk import EngineHandle, EngineRegistries, get_engine_registries
from erp_core.sdk.http import require_rate_limit
from fastapi import Depends, Query, Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRouter

from erp_config_as_code.engine import (
    apply_plan,
    export_tenant,
    parse_desired,
    plan_for_apply,
)
from erp_config_as_code.files import to_document

#: Module router with paths relative to the mount point (``ARCHITECTURE.md``
#: §10.6): authentication, tenant scoping, rate limits and the per-tenant
#: enablement guard come from the mount itself, so routes only declare
#: their own permission grants.
router = APIRouter(dependencies=[Depends(require_rate_limit)])

_ADMIN_ROLE: Final = "Tenant Admin"

#: Largest uploaded config document (single JSON body). Larger uploads
#: are rejected before parsing so a hostile body cannot exhaust memory.
MAX_CONFIG_BODY_BYTES: Final = 2_000_000


def _require_admin(ctx: CurrentContext) -> None:
    if _ADMIN_ROLE not in ctx.roles:
        raise errors.PermissionDenied("Configuration export and apply need the Tenant Admin role")


def _load_module_instances() -> dict[str, Module]:
    """Installed ``Module`` objects for the ``modules`` kind hooks."""
    try:
        from erp_core.modules.discovery import discover_modules

        return dict(discover_modules())
    except Exception:
        return {}


def _schema_path() -> Path:
    """Locate the module's ``schemas/config.schema.json`` (repo or image)."""
    module_schemas = Path(__file__).resolve().parents[2] / "schemas" / "config.schema.json"
    if module_schemas.is_file():
        return module_schemas
    return Path("/app/modules/config_as_code/schemas/config.schema.json")


def _validate_against_schema(document: Any) -> None:
    """Validate the uploaded document against the config JSON schema first."""
    try:
        schema = json.loads(_schema_path().read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise errors.IntegrationError(f"Config schema is unavailable: {exc}") from exc
    try:
        jsonschema.Draft7Validator(schema).validate(document)
    except jsonschema.ValidationError as exc:
        raise errors.ValidationError(
            f"Config document does not match schemas/config.schema.json: {exc.message}",
            field_errors=[
                {"field": ".".join(str(p) for p in exc.path) or "$", "message": exc.message}
            ],
        ) from exc


async def _read_document(request: Request) -> dict[str, Any]:
    """Read, size-limit, schema-check and parse one uploaded config document."""
    raw = await request.body()
    if len(raw) > MAX_CONFIG_BODY_BYTES:
        raise errors.ValidationError(
            f"Config document exceeds {MAX_CONFIG_BODY_BYTES} bytes",
            field_errors=[{"field": "$", "message": "document too large"}],
        )
    try:
        parsed: Any = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise errors.ValidationError(
            f"Config document must be JSON: {exc}",
            field_errors=[{"field": "$", "message": "must be JSON"}],
        ) from exc
    _validate_against_schema(parsed)
    if not isinstance(parsed, dict):
        raise errors.ValidationError(
            "Config document must be a JSON object",
            field_errors=[{"field": "$", "message": "must be an object"}],
        )
    return parsed


def _actor_for(ctx: CurrentContext) -> UUID | None:
    try:
        return UUID(ctx.user_id)
    except ValueError:
        return None


def _plan_to_json(plan: Any) -> dict[str, Any]:
    return {
        "tenant_id": str(plan.tenant_id),
        "has_changes": plan.has_changes,
        "errors": list(plan.errors),
        "actions": [
            {
                "kind": action.kind,
                "identifier": action.identifier,
                "action": action.action,
                "detail": action.detail,
                "current_fingerprint": action.current_fingerprint,
                "desired_fingerprint": action.desired_fingerprint,
                "base_fingerprint": action.base_fingerprint,
                "secret_ref": action.secret_ref,
                "secret_ok": action.secret_ok,
                "will_apply": action.will_apply,
            }
            for action in plan.actions
        ],
    }


def _report_to_json(report: Any) -> dict[str, Any]:
    return {
        "ok": report.ok,
        "applied": {kind: list(names) for kind, names in report.applied.items()},
        "skipped": list(report.skipped),
        "errors": list(report.errors),
        "failed_kind": report.failed_kind,
    }


@router.get(
    "/export",
    summary="Export the caller's tenant configuration as one JSON document",
    responses={
        403: {"description": "Missing the Tenant Admin role."},
    },
)
async def export_config(ctx: CurrentContext, tx: TransactionContext) -> JSONResponse:
    """Export every kind (customizations, roles, profiles, settings, webhooks, modules)."""
    _require_admin(ctx)
    config = await export_tenant(tx.connection, tenant_id=UUID(ctx.tenant_id))
    return JSONResponse(content=to_document(config))


@router.post(
    "/plan",
    summary="Dry-run a config document against the caller's tenant (change plan)",
    responses={
        400: {"description": "Invalid document, or an unresolvable secret reference."},
        403: {"description": "Missing the Tenant Admin role."},
    },
)
async def plan_config(
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    registries: Annotated[EngineRegistries, Depends(get_engine_registries)],
    *,
    force: Annotated[bool, Query(description="Overwrite conflicted items")] = False,
    prune: Annotated[bool, Query(description="Report deletions as applying")] = False,
) -> JSONResponse:
    """Diff the uploaded document against the tenant; never writes anything."""
    _require_admin(ctx)
    desired = parse_desired(await _read_document(request))
    plan = await plan_for_apply(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        desired=desired,
        force=force,
        prune=prune,
        caller=EngineHandle.for_request(ctx, tx, registries),
    )
    return JSONResponse(content=_plan_to_json(plan))


@router.post(
    "/apply",
    summary="Apply a config document to the caller's tenant (transactional per kind)",
    responses={
        400: {"description": "Invalid document, conflict, or a failed layer."},
        403: {"description": "Missing the Tenant Admin role."},
    },
)
async def apply_config(
    request: Request,
    ctx: CurrentContext,
    tx: TransactionContext,
    # An apply writes like the resource API: the modules' write guards and the
    # services they ask must be registered, even on the first request (#443).
    registries: Annotated[EngineRegistries, Depends(get_engine_registries)],
    *,
    force: Annotated[bool, Query(description="Overwrite conflicted items")] = False,
    prune: Annotated[bool, Query(description="Delete items absent in the document")] = False,
) -> JSONResponse:
    """Validate (schema, then each kind), plan, and apply; reports what was applied."""
    _require_admin(ctx)
    desired = parse_desired(await _read_document(request))
    caller = EngineHandle.for_request(ctx, tx, registries)
    plan = await plan_for_apply(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        desired=desired,
        force=force,
        prune=prune,
        caller=caller,
    )
    if plan.errors:
        return JSONResponse(status_code=400, content=_plan_to_json(plan))
    report = await apply_plan(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        plan=plan,
        prune=prune,
        actor=_actor_for(ctx),
        modules=_load_module_instances(),
        caller=caller,
    )
    content = _report_to_json(report)
    content["plan"] = _plan_to_json(plan)
    return JSONResponse(status_code=200 if report.ok else 400, content=content)
