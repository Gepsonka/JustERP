"""Per-tenant OpenAPI document (``ARCHITECTURE.md`` §12).

``GET /api/v1/openapi.json`` serves an OpenAPI document generated from
the compiled metadata of the tenant's enabled entities, so tenant
custom fields appear exactly where the endpoints validate them. The
create/update schemas are the write-spec models themselves
(``WriteSpec.model`` / ``partial_model``) rendered to JSON Schema, and
the read schema is built from the same compiled fields plus the
readable standard columns. The global ``/openapi.json`` keeps working
untouched; this route only ever describes the caller's tenant.

Entities appear only with the ``read`` grant; write operations only
with their matching grant (create/write/delete/submit/cancel), so the
document never advertises an operation the caller cannot call.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection
from typing import Any
from uuid import UUID

from erp_core.custom_entities.applied import applied_entities
from erp_core.custom_entities.names import NAMESPACE
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity
from erp_core.modules.registration import RouterRegistration
from erp_core.permissions import PermissionStore
from fastapi import Request
from fastapi.responses import JSONResponse, Response
from fastapi.routing import APIRouter
from pydantic import BaseModel, create_model

from erp_api.models import READABLE_STANDARD_FIELDS, WriteSpec, get_write_spec, python_type_for
from erp_api.module_routers import module_openapi_paths
from erp_api.navigation import NavigationResponse, enabled_modules_for

router = APIRouter(prefix="/api/v1", tags=["meta"])

_BULK_CAP = 200


_PATCH_RULE = (
    "A field that is not sent stays as it is; null empties an optional field, also in a table row."
)
_NEEDS_VALUE = {"description": "A field that needs a value was sent as null; the error names it"}
#: What says something about a property rather than about its value.
_ANNOTATIONS = frozenset({"title", "description", "default", "examples", "deprecated"})


def _safe_name(entity_key: str) -> str:
    """Turn ``acme.Widget`` into a component-safe ``AcmeWidget``."""
    return "".join(part[:1].upper() + part[1:] for part in entity_key.replace(".", "_").split("_"))


def _read_schema(entity: CompiledEntity) -> dict[str, Any]:
    """JSON Schema for documents the endpoints return."""
    definitions: dict[str, Any] = {
        name: (annotation, None) for name, annotation in READABLE_STANDARD_FIELDS.items()
    }
    for item in entity.fields:
        definitions[item.name] = (python_type_for(item), None)
    model = create_model(f"{_safe_name(entity.key)}Read", **definitions)
    schema: dict[str, Any] = model.model_json_schema(ref_template="#/components/schemas/{model}")
    schema["required"] = ["id", "name", "version", "docstatus"]
    return schema


def _write_schema(spec: WriteSpec, model: type[BaseModel]) -> dict[str, Any]:
    """The schema of a write body: every optional field also takes ``null``, which empties it."""
    schema = model.model_json_schema(ref_template="#/components/schemas/{model}")
    for name, field in schema.get("properties", {}).items():
        # A schema without a type takes any JSON, null included.
        if name in spec.required or not field.keys() & {"type", "anyOf", "$ref", "enum"}:
            continue
        choices = field.pop("anyOf", None)
        if choices is None:
            shape = {key: field.pop(key) for key in list(field) if key not in _ANNOTATIONS}
            choices = [shape]
        if {"type": "null"} not in choices:
            choices = [*choices, {"type": "null"}]
        field["anyOf"] = choices
    return schema


def _schema_ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/schemas/{name}"}


def _entity_paths(entity_key: str, *, rights: frozenset[str], submittable: bool) -> dict[str, Any]:
    """OpenAPI paths for one entity, honouring the caller's grants."""
    safe = _safe_name(entity_key)
    paths: dict[str, Any] = {}
    if "read" in rights:
        paths[f"/api/v1/resource/{entity_key}"] = {
            "get": {
                "summary": f"List {entity_key} documents",
                "responses": {
                    "200": {
                        "description": "Keyset page of documents",
                        "content": {
                            "application/json": {
                                "schema": {
                                    "type": "object",
                                    "properties": {
                                        "items": {
                                            "type": "array",
                                            "items": _schema_ref(_safe_name(entity_key)),
                                        },
                                        "next_cursor": {"type": ["string", "null"]},
                                    },
                                }
                            }
                        },
                    }
                },
            }
        }
    if "create" in rights:
        paths.setdefault(f"/api/v1/resource/{entity_key}", {})["post"] = {
            "summary": f"Create a {entity_key} document",
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": _schema_ref(f"{safe}Create")}},
            },
            "responses": {
                "201": {
                    "description": "The stored document",
                    "content": {
                        "application/json": {"schema": _schema_ref(_safe_name(entity_key))}
                    },
                }
            },
        }
    if "create" in rights or "write" in rights:
        paths[f"/api/v1/resource/{entity_key}/bulk"] = {
            "post": {
                "summary": f"Bulk create/update {entity_key} documents (max {_BULK_CAP})",
                "requestBody": {
                    "required": True,
                    "content": {
                        "application/json": {
                            "schema": {
                                "type": "object",
                                "required": ["mode", "items"],
                                "properties": {
                                    "mode": {"type": "string", "enum": ["create", "update"]},
                                    "items": {
                                        "type": "array",
                                        "maxItems": _BULK_CAP,
                                        "items": {"type": "object"},
                                    },
                                },
                            }
                        }
                    },
                },
                "responses": {
                    "200": {"description": "Per-item results"},
                    "201": {"description": "All items stored (atomic create)"},
                    "207": {"description": "Some items failed (?atomic=false)"},
                },
            }
        }
    if "read" in rights:
        paths[f"/api/v1/resource/{entity_key}/search"] = {
            "get": {
                "summary": f"Autocomplete search over {entity_key}",
                "responses": {"200": {"description": "Matching documents"}},
            }
        }
        paths[f"/api/v1/resource/{entity_key}/aggregate"] = {
            "get": {
                "summary": f"Aggregate {entity_key} rows by a groupable field",
                "description": (
                    "An amount that names its currency has one group per key and currency; "
                    "`totals` has each currency, and `total` is null when there are several."
                ),
                "responses": {"200": {"description": "Groups plus the overall total"}},
            }
        }
        paths[f"/api/v1/resource/{entity_key}/{{document_id}}"] = {
            "get": {
                "summary": f"Read one {entity_key} document",
                "responses": {
                    "200": {
                        "description": "The document",
                        "content": {
                            "application/json": {"schema": _schema_ref(_safe_name(entity_key))}
                        },
                    }
                },
            }
        }
    if "write" in rights:
        paths.setdefault(f"/api/v1/resource/{entity_key}/{{document_id}}", {})["patch"] = {
            "summary": f"Patch a {entity_key} document (carries ``version``)",
            "description": _PATCH_RULE,
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": _schema_ref(f"{safe}Update")}},
            },
            "responses": {
                "200": {
                    "description": "The patched document",
                    "content": {
                        "application/json": {"schema": _schema_ref(_safe_name(entity_key))}
                    },
                },
                "422": _NEEDS_VALUE,
            },
        }
    if "delete" in rights:
        paths.setdefault(f"/api/v1/resource/{entity_key}/{{document_id}}", {})["delete"] = {
            "summary": f"Delete a {entity_key} document (carries ``version``)",
            "responses": {
                "204": {"description": "Hard-deleted draft"},
                "200": {"description": "Soft-deleted document"},
            },
        }
    if "read" in rights:
        paths[f"/api/v1/resource/{entity_key}/{{document_id}}/timeline"] = {
            "get": {
                "summary": f"History of one {entity_key} document",
                "responses": {"200": {"description": "Versions and transitions"}},
            }
        }
        paths[f"/api/v1/resource/{entity_key}/{{document_id}}/comments"] = {
            "get": {
                "summary": f"Comments on one {entity_key} document",
                "responses": {"200": {"description": "Keyset page of comments, newest first"}},
            },
            "post": {
                "summary": f"Comment on one {entity_key} document",
                "responses": {"201": {"description": "The stored comment"}},
            },
        }
        paths[f"/api/v1/resource/{entity_key}/{{document_id}}/comments/{{comment_id}}"] = {
            "patch": {
                "summary": f"Edit a comment on one {entity_key} document",
                "responses": {"200": {"description": "The edited comment"}},
            },
            "delete": {
                "summary": f"Delete a comment on one {entity_key} document",
                "responses": {"204": {"description": "Soft-deleted comment"}},
            },
        }
    for action, right in (("submit", "submit"), ("cancel", "cancel"), ("amend", "create")):
        if submittable and right in rights and "read" in rights:
            paths[f"/api/v1/resource/{entity_key}/{{document_id}}/actions/{action}"] = {
                "post": {
                    "summary": f"{action} a {entity_key} document",
                    "responses": {"200": {"description": "The transitioned document"}},
                }
            }
    if "read" in rights:
        paths[f"/api/v1/meta/{entity_key}"] = {
            "get": {
                "summary": f"Compiled metadata for {entity_key}",
                "responses": {"200": {"description": "The compiled document"}},
            }
        }
    return paths


def _settings_paths(entity_key: str, *, rights: frozenset[str]) -> dict[str, Any]:
    """OpenAPI paths for one singleton entity's settings endpoints (issue #37)."""
    safe = _safe_name(entity_key)
    path = f"/api/v1/settings/{entity_key}"
    operations: dict[str, Any] = {}
    if "read" in rights:
        operations["get"] = {
            "summary": f"Read the {entity_key} settings document",
            "responses": {
                "200": {
                    "description": "The tenant's settings document",
                    "content": {"application/json": {"schema": _schema_ref(safe)}},
                }
            },
        }
    if "write" in rights:
        operations["patch"] = {
            "summary": f"Update the {entity_key} settings document",
            "description": _PATCH_RULE,
            "requestBody": {
                "required": True,
                "content": {"application/json": {"schema": _schema_ref(f"{safe}Update")}},
            },
            "responses": {
                "200": {
                    "description": "The updated settings document",
                    "content": {"application/json": {"schema": _schema_ref(safe)}},
                },
                "422": _NEEDS_VALUE,
            },
        }
    return {path: operations} if operations else {}


async def build_tenant_openapi(
    tx: TransactionContext,
    *,
    tenant_id: UUID,
    roles: tuple[str, ...],
    user_id: UUID,
    module_routers: Collection[RouterRegistration] | None = None,
) -> dict[str, Any]:
    """Assemble the tenant-scoped OpenAPI document (no HTTP concerns)."""
    if module_routers is None:
        from erp_api.module_routers import get_module_router_registrations

        module_routers = get_module_router_registrations()
    enabled = await enabled_modules_for(tx, tenant_id)
    from erp_core.kernel import KERNEL_NAME as _KERNEL_NAME

    entity_rows = await tx.connection.fetch(
        "SELECT key FROM meta.entity WHERE is_active AND NOT is_child"
    )
    made = await applied_entities(tx.connection, tenant_id=tenant_id)
    keys = [str(row["key"]) for row in entity_rows]
    keys += [key for key, entity in made.items() if not entity.is_child]
    store = PermissionStore()
    blocked = await store.for_blocked_modules(tx.connection, tenant_id=tenant_id, user_id=user_id)
    role_set = set(roles)
    paths: dict[str, Any] = {}
    schemas: dict[str, Any] = {}
    for key in keys:
        bundle = await store.for_entity(tx.connection, tenant_id=tenant_id, entity_key=key)
        rights = frozenset(
            right for perm in bundle.permissions if perm.role in role_set for right in perm.rights
        )
        if "read" not in rights:
            continue
        compiled, etag = await get_compiled_entity(tx, tenant_id=tenant_id, entity_key=key)
        if compiled.module not in (_KERNEL_NAME, NAMESPACE) and compiled.module not in enabled:
            continue
        if compiled.module in blocked:
            continue
        spec = get_write_spec(str(tenant_id), key, compiled, etag)
        safe = _safe_name(key)
        for name, model in (
            (f"{safe}Create", spec.model),
            (f"{safe}Update", spec.partial_model),
        ):
            rendered = _write_schema(spec, model)
            for def_name, definition in rendered.pop("$defs", {}).items():
                schemas.setdefault(def_name, definition)
            schemas[name] = rendered
        read_rendered = _read_schema(compiled)
        for def_name, definition in read_rendered.pop("$defs", {}).items():
            schemas.setdefault(def_name, definition)
        schemas[_safe_name(key)] = read_rendered
        paths.update(_entity_paths(key, rights=rights, submittable=compiled.is_submittable))
        if compiled.singleton:
            paths.update(_settings_paths(key, rights=rights))
    paths["/api/v1/meta/navigation"] = {
        "get": {
            "summary": "Menu for the tenant's enabled modules",
            "responses": {"200": {"description": "Navigation entries"}},
        }
    }
    paths.update(module_openapi_paths(module_routers, enabled=frozenset(enabled)))
    schemas["NavigationResponse"] = NavigationResponse.model_json_schema(
        ref_template="#/components/schemas/{model}"
    )
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "JustERP tenant API",
            "version": "1.0",
            "description": (
                "Tenant-scoped generic API: entities, fields and grants for this tenant. "
                "Custom fields appear exactly where validation enforces them."
            ),
        },
        "paths": paths,
        "components": {"schemas": schemas},
    }


@router.get(
    "/openapi.json",
    responses={304: {"description": "Document unchanged (ETag match)"}},
)
async def read_tenant_openapi(
    request: Request, ctx: CurrentContext, tx: TransactionContext
) -> Response:
    """Return the OpenAPI document for the caller's tenant (§12)."""
    document = await build_tenant_openapi(
        tx,
        tenant_id=UUID(ctx.tenant_id),
        roles=tuple(ctx.roles),
        user_id=UUID(ctx.user_id),
        module_routers=getattr(request.app.state, "module_routers", None),
    )
    version = await tx.connection.fetchval("SELECT version FROM meta.metadata_version WHERE id = 1")
    fingerprint = hashlib.sha256(
        json.dumps(document, sort_keys=True, default=str).encode()
    ).hexdigest()[:16]
    etag = f'"{int(version or 0)}:{fingerprint}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    return JSONResponse(content=document, headers={"ETag": etag})
