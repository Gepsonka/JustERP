"""Tenant provisioning: create tenants with a login, enable modules, inspect.

``erp tenant create`` is the fastest path to a working tenant: it creates
the ``core.tenant`` row, a ``Tenant Admin`` role, an admin user as an
**identity user through the auth sidecar's internal API** plus the ``core."user"``
row and membership, enables the requested modules (dependencies and
auto-install bridges first), and optionally loads demo data. The initial
password is generated and printed ONCE (never stored, never logged);
``--password-stdin`` accepts one for scripted use. Creating the same slug
twice reports the existing tenant and changes nothing.
"""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Coroutine, Mapping
from pathlib import Path
from typing import Any, Final
from uuid import UUID, uuid4

import asyncpg
import typer
import yaml
from erp_core import naming
from erp_core.data import Table, insert, insert_many
from erp_core.data.connection import TenantConnection
from erp_core.data.publish import publishing_transaction
from erp_core.db import (
    CheckedConnection,
    CommitOutcomeUnknownError,
    EngineTransaction,
    resolve_database_url,
    settled_transaction,
)
from erp_core.identity import use_sidecar
from erp_core.kernel.audit import audit_actor
from erp_core.kernel.catalog_hooks import ensure_catalog_hooks
from erp_core.kernel.directory import list_tenant_users
from erp_core.kernel.schema.writes import kernel_table
from erp_core.kernel.tenant_status import TENANT_ACTIVE, TENANT_SUSPENDED, set_tenant_status
from erp_core.metadata.compiler import CompiledEntity, get_compiled_entity
from erp_core.modules.activation import plan_disable, plan_enable
from erp_core.modules.errors import ModuleActivationError
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import Module
from erp_core.tables import ROLE, TENANT, USER, USER_ROLE

from erp_cli.common import (
    manifests_or_error,
    ordered_for,
    register_module_services,
    repo_root,
    validate_module_name,
)

tenant_app = typer.Typer(
    name="tenant",
    help="Provision tenants with a login, enable modules, inspect tenants.",
)

_ADMIN_ROLE = "Tenant Admin"
_SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")

#: How long a command waits for the sign-in service, the limit of one call to
#: it, and the pause before it is asked again (seconds).
SIGN_IN_WAIT_SECONDS: Final = 60.0
SIGN_IN_CALL_SECONDS: Final = 15.0
SIGN_IN_PAUSE_SECONDS: Final = 2.0

SAMPLE_SEED = kernel_table("meta.tenant_sample_seed")


def _validate_slug(slug: str) -> str:
    if not _SLUG_RE.match(slug) or not 2 <= len(slug) <= 63:
        raise typer.BadParameter(
            f"invalid tenant slug: {slug!r} (2-63 chars, lowercase, digits, dashes)"
        )
    return slug


def _auth_settings(auth_url: str, allow_remote: bool) -> tuple[str, str]:
    """Auth sidecar URL and internal secret (environment only); local unless allowed."""
    url = auth_url or os.environ.get("AUTH_INTERNAL_URL", "")
    key = os.environ.get("AUTH_INTERNAL_SECRET", "")
    if not url:
        raise typer.BadParameter("set AUTH_INTERNAL_URL or pass --auth-internal-url")
    if not key:
        raise typer.BadParameter("set AUTH_INTERNAL_SECRET")
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if host not in _LOCAL_HOSTS and not allow_remote:
        raise typer.BadParameter(
            f"refusing to create an auth user against non-local {url!r};"
            " pass --allow-remote if you really mean it"
        )
    return url.rstrip("/"), key


class _NoAnswerError(typer.BadParameter):
    """The sign-in service gave no answer, or could not work yet: asking again may help."""


def _auth_request(
    base_url: str,
    key: str,
    method: str,
    path: str,
    payload: dict[str, object] | None = None,
    *,
    timeout_seconds: float = SIGN_IN_CALL_SECONDS,
) -> dict[str, object]:
    """One auth sidecar internal API call (stdlib only: no new dependencies)."""
    data = json.dumps(payload or {}).encode() if payload is not None else None
    request = urllib.request.Request(  # noqa: S310 URL built from the configured API base, http(s) only
        f"{base_url}/internal/v1{path}",
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310 URL built from the configured API base, http(s) only
            body = response.read().decode()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()[:300]
        # Without the shared secret the service never works, however long one waits.
        passing = exc.code >= 500 and "internal_api_disabled" not in detail
        failure = _NoAnswerError if passing else typer.BadParameter
        raise failure(f"auth admin API {method} {path}: {exc.code} {detail}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise _NoAnswerError(f"cannot reach auth admin API at {base_url}: {exc}") from exc
    parsed = json.loads(body) if body else {}
    if not isinstance(parsed, dict):
        raise typer.BadParameter(f"auth admin API {method} {path}: unexpected response")
    return parsed


def _auth_request_until_answered(
    base_url: str,
    key: str,
    method: str,
    path: str,
    payload: dict[str, object] | None = None,
    *,
    wait_seconds: float | None = None,
) -> dict[str, object]:
    """:func:`_auth_request`, repeated while no answer comes, for up to a minute by default.

    Right after a start the service may still be on its way up. Only for calls
    that may arrive twice: the answer can be lost after the work was done.
    """
    deadline = time.monotonic() + (SIGN_IN_WAIT_SECONDS if wait_seconds is None else wait_seconds)
    told = False
    while True:
        left = max(1.0, deadline - time.monotonic())
        try:
            return _auth_request(
                *(base_url, key, method, path, payload),
                timeout_seconds=min(SIGN_IN_CALL_SECONDS, left),
            )
        except _NoAnswerError as exc:
            if time.monotonic() + SIGN_IN_PAUSE_SECONDS >= deadline:
                raise
            if not told:
                told = True
                typer.echo(f"waiting for the sign-in service: {exc}", err=True)
            time.sleep(SIGN_IN_PAUSE_SECONDS)


def _create_auth_user(base_url: str, key: str, email: str, password: str | None) -> str:
    """Create an identity user; without a password nobody can sign in with it."""
    credential = {} if password is None else {"password": password, "email_verified": True}
    # The id is chosen here, so that the service recognises a repeated request
    # and answers it with the account the first one made. It is new: whoever has
    # it was made by this call, and no account that existed before can have it.
    chosen_id = str(uuid4())
    try:
        response = _auth_request_until_answered(
            base_url,
            key,
            "POST",
            "/users",
            {"id": chosen_id, "email": email, **credential},
        )
    except _NoAnswerError:
        # A request may have made the account, or half of it, all the same. It
        # would keep the address from the next attempt.
        _delete_auth_user(base_url, key, chosen_id, wait_seconds=SIGN_IN_CALL_SECONDS)
        raise
    user_id = response.get("id")
    if not isinstance(user_id, str) or not user_id:
        raise typer.BadParameter(f"auth admin API did not return a user id: {response!r}")
    return user_id


def _delete_auth_user(
    base_url: str, key: str, user_id: str, *, wait_seconds: float | None = None
) -> None:
    """Delete an account this command made, or say which one is left and how to delete it."""
    path = f"/users/{user_id}"
    try:
        _auth_request_until_answered(base_url, key, "DELETE", path, wait_seconds=wait_seconds)
    except typer.BadParameter as exc:
        typer.echo(
            f"warning: the sign-in account {user_id} may be left over: {exc}\n"
            "Delete it before you run the command again, or the address counts as taken:"
            f" send DELETE {base_url}/internal/v1{path} with the header"
            ' "Authorization: Bearer <AUTH_INTERNAL_SECRET>".',
            err=True,
        )


def _read_password(password_stdin: bool) -> tuple[str, bool]:
    """Return (password, generated): read piped input or generate a secret."""
    if password_stdin:
        password = sys.stdin.readline().strip()
        if not password:
            raise typer.BadParameter("--password-stdin was given but stdin is empty")
        return password, False
    return secrets.token_urlsafe(18), True


async def _fetch_tenant_id(conn: asyncpg.Connection, slug: str) -> UUID | None:
    row = await conn.fetchrow("select id from core.tenant where slug = $1", slug)
    return UUID(str(row["id"])) if row else None


async def _existing_summary(conn: asyncpg.Connection, tenant_id: UUID) -> str:
    modules = await conn.fetch(
        "select module from meta.tenant_module"
        " where tenant_id = $1 and state = 'enabled' order by module",
        tenant_id,
    )
    users = await conn.fetchval(
        "select count(distinct user_id) from core.user_role where tenant_id = $1", tenant_id
    )
    names = ", ".join(r["module"] for r in modules) or "(none)"
    return f"modules: {names}; users: {int(users or 0)}"


def _enable_plan(
    requested: list[str],
    manifests: dict[str, ModuleManifest],
    installed: set[str],
    already_enabled: set[str] | None = None,
) -> list[str]:
    """Dependency-ordered enable list: deps, then auto-install bridges.

    Bridges trigger on the tenant's enabled set plus this request (so
    enabling ``inventory`` when ``sales`` is already enabled auto-enables
    ``sales_inventory``); modules the tenant already has are skipped.
    """
    for name in requested:
        validate_module_name(name)
        if name == "core":
            raise typer.BadParameter(
                "module 'core': core is the kernel and is always present"
                " (§9.11, issue #218); remove it from '--modules'."
            )
        if name not in manifests:
            raise typer.BadParameter(f"unknown module: {name!r}")
    try:
        plan = plan_enable(set(requested), already_enabled or set(), manifests)
    except ModuleActivationError as exc:
        raise typer.BadParameter(str(exc)) from exc
    full = [*plan.to_enable, *plan.already_enabled]
    ordered = ordered_for(sorted(set(full)), manifests)
    missing = [name for name in ordered if name not in installed]
    if missing:
        raise typer.BadParameter(
            f"module(s) not installed (run `erp modules install` first): {', '.join(missing)}"
        )
    return [name for name in ordered if name in set(plan.to_enable)]


async def _installed_names(conn: asyncpg.Connection) -> set[str]:
    try:
        rows = await conn.fetch("select name from meta.installed_module where state = 'installed'")
    except asyncpg.UndefinedTableError:
        return set()
    return {str(r["name"]) for r in rows}


def _module_instances() -> dict[str, Module]:
    """Installed ``Module`` objects for lifecycle hooks (empty when unavailable)."""
    try:
        from erp_core.modules.discovery import discover_modules

        return dict(discover_modules())
    except Exception:
        return {}


async def _enable_modules(
    conn: asyncpg.Connection, tenant_id: UUID, modules: list[str]
) -> list[str]:
    """Enable modules via the activation service, running ``on_install`` once.

    Inserts or re-enables the ``meta.tenant_module`` rows in order and runs
    ``on_install`` for first-time modules in the same transaction; a hook
    failure rolls everything back naming the module.
    """
    from erp_core.modules.activation import EnablePlan
    from erp_core.modules.errors import ModuleActivationError
    from erp_core.modules.lifecycle import apply_enable_plan

    await register_module_services()
    try:
        outcome = await apply_enable_plan(
            conn,
            tenant_id=tenant_id,
            plan=EnablePlan(to_enable=tuple(modules), already_enabled=()),
            modules=_module_instances(),
        )
    except ModuleActivationError as exc:
        raise typer.BadParameter(str(exc)) from exc
    return list(outcome.installed_first_time)


def _quote_ident(name: str, what: str) -> str:
    if not _IDENT_RE.match(name):
        raise typer.BadParameter(f"demo data: invalid {what} name: {name!r}")
    return f'"{name}"'


async def _compiled_demo_entity(
    engine_conn: asyncpg.Connection, tenant_id: UUID, entity_key: str, file_name: str
) -> CompiledEntity:
    """The compiled ``entity_key``, as the API reads it.

    Wraps compiler lookup failures as ``BadParameter`` so stale demo files
    fail with a usable message.
    """
    try:
        compiled, _ = await get_compiled_entity(
            EngineTransaction(engine_conn), tenant_id=tenant_id, entity_key=entity_key
        )
    except Exception as exc:
        raise typer.BadParameter(
            f"demo {file_name}: cannot compile entity {entity_key!r} ({exc})"
        ) from exc
    return compiled


def _naming_series(compiled: CompiledEntity) -> str | None:
    """The entity's naming series; without one the loader generates a unique name."""
    naming_rule = compiled.naming.get("series") if isinstance(compiled.naming, dict) else None
    return naming_rule if isinstance(naming_rule, str) and naming_rule else None


async def _resolve_demo_links(
    engine_conn: asyncpg.Connection,
    tenant_id: UUID,
    compiled: CompiledEntity,
    row: Mapping[str, object],
    file_name: str,
) -> dict[str, object]:
    """``row`` with every link value, the linked record's title, replaced by its id."""
    links = {field.name: field.target for field in compiled.fields if field.type == "link"}
    resolved = dict(row)
    for name, title in row.items():
        target_key = links.get(name)
        if target_key is None or title is None:
            continue
        target = await _compiled_demo_entity(engine_conn, tenant_id, target_key, file_name)
        table = ".".join(_quote_ident(part, "table") for part in target.table.split("."))
        column = _quote_ident(target.title_field or "name", "column")
        ids = await engine_conn.fetch(
            f"select id from {table} where tenant_id = $1 and {column} = $2"
            " and deleted_at is null limit 2",
            tenant_id,
            str(title),
        )
        if len(ids) != 1:
            found = "no" if not ids else "more than one"
            raise typer.BadParameter(
                f"demo {file_name}: {name}: {found} {target_key} is titled {title!r}"
                " (files load in name order, modules in dependency order)"
            )
        resolved[name] = ids[0]["id"]
    return resolved


async def _demo_row(
    engine_conn: asyncpg.Connection,
    tenant_id: UUID,
    user_id: UUID,
    compiled: CompiledEntity,
    row: object,
    where: str,
) -> dict[str, object]:
    """One demo row with its allocated name, resolved links and owner."""
    if not isinstance(row, dict):
        raise typer.BadParameter(f"demo {where} must be a mapping")
    if "name" in row:
        raise typer.BadParameter(
            f"demo {where} must not carry an explicit"
            " 'name' (allocated from the entity naming series)"
        )
    for column in row:
        _quote_ident(str(column), "column")
    series = _naming_series(compiled)
    if series is not None:
        name = await naming.allocate_name(engine_conn, tenant_id=tenant_id, series=series)
    else:
        name = f"SAMPLE-{uuid4().hex[:12].upper()}"
    values = await _resolve_demo_links(engine_conn, tenant_id, compiled, row, where)
    return {"name": name, **values, "owner_id": user_id, "created_by": user_id}


async def _load_sample_data(
    engine_conn: asyncpg.Connection,
    tenant_id: UUID,
    user_id: UUID,
    modules: list[str],
    root: Path,
) -> tuple[int, list[str]]:
    """Load every enabled module's ``demo/*.yaml`` rows (engine role, tenant-scoped).

    Names come from the same allocator the API uses: each row's name is
    allocated with :func:`erp_core.naming.allocate_name` from the entity's
    naming series inside this transaction, so the tenant counter advances
    and the next API-created document continues the sequence. Entities
    without a naming series fall back to a generated unique name. Demo rows
    must not carry an explicit ``name``. A link names its record by title;
    the record must be in an earlier file or module.

    Returns (rows loaded, files loaded). Guarded by
    ``meta.tenant_sample_seed``: each tenant loads sample data at most once.
    """
    # Sample rows are entity rows: the kernel's catalog hooks first.
    await ensure_catalog_hooks(engine_conn)
    async with publishing_transaction(engine_conn):
        with audit_actor(user_id):
            engine_conn = TenantConnection(engine_conn, tenant_id)
            seeded = await engine_conn.fetchval(
                "select 1 from meta.tenant_sample_seed where tenant_id = $1", tenant_id
            )
            if seeded:
                return 0, []
            total = 0
            files: list[str] = []
            for module in modules:
                demo_dir = root / "modules" / module / "demo"
                if not demo_dir.is_dir():
                    continue
                for path in sorted(demo_dir.glob("*.yaml")):
                    try:
                        data = yaml.safe_load(path.read_text())
                    except yaml.YAMLError as exc:
                        raise typer.BadParameter(f"demo {path.name}: invalid YAML ({exc})") from exc
                    if not isinstance(data, dict):
                        raise typer.BadParameter(f"demo {path.name}: expected a mapping")
                    entity_key = data.get("entity")
                    rows = data.get("rows", [])
                    if not isinstance(entity_key, str) or not entity_key:
                        raise typer.BadParameter(f"demo {path.name}: 'entity' must be a string")
                    if not isinstance(rows, list):
                        raise typer.BadParameter(f"demo {path.name}: 'rows' must be a list")
                    entity = await engine_conn.fetchrow(
                        "select table_name, is_active from meta.entity where key = $1",
                        entity_key,
                    )
                    if entity is None or not bool(entity["is_active"]):
                        raise typer.BadParameter(f"demo {path.name}: unknown entity {entity_key!r}")
                    table = str(entity["table_name"])
                    if "." not in table:
                        raise typer.BadParameter(
                            f"demo {path.name}: entity {entity_key!r} has no schema-qualified table"
                        )
                    schema, table_name = table.split(".", 1)
                    _quote_ident(schema, "schema")
                    _quote_ident(table_name, "table")
                    compiled = await _compiled_demo_entity(
                        engine_conn, tenant_id, entity_key, path.name
                    )
                    pending = [
                        await _demo_row(
                            engine_conn,
                            tenant_id,
                            user_id,
                            compiled,
                            row,
                            f"{path.name}: rows[{index}]",
                        )
                        for index, row in enumerate(rows)
                    ]
                    demo_columns = {str(column) for values in pending for column in values}
                    await insert_many(
                        engine_conn,
                        Table(
                            table, columns=demo_columns, tenant_column="tenant_id", register=False
                        ),
                        pending,
                    )
                    total += len(pending)
                    files.append(f"{module}/{path.name}")
            await insert(engine_conn, SAMPLE_SEED, {"loaded_modules": modules})
    return total, files


@tenant_app.command("create")
def create(
    slug: str = typer.Argument(..., help="Tenant slug, e.g. demo"),
    name: str = typer.Option("", "--name", help="Display name (defaults to the slug)"),
    admin_email: str = typer.Option(..., "--admin-email", help="Admin user email (identity user)"),
    with_sample_data: bool = typer.Option(
        False, "--with-sample-data", help="Load each enabled module's demo/*.yaml rows once"
    ),
    modules: str = typer.Option(
        "",
        "--modules",
        help="Comma-separated modules to enable (default: every installed module)",
    ),
    password_stdin: bool = typer.Option(
        False,
        "--password-stdin",
        help="Read the admin password from stdin instead of generating one",
    ),
    allow_remote: bool = typer.Option(
        False, "--allow-remote", help="Allow user creation against a non-local auth sidecar"
    ),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
    auth_url: str = typer.Option(
        "",
        "--auth-internal-url",
        envvar="AUTH_INTERNAL_URL",
        help="Auth sidecar internal listener URL (engine-only admin API)",
    ),
) -> None:
    """Create a tenant with a Tenant Admin login (idempotent per slug)."""
    _validate_slug(slug)
    url = resolve_database_url(database_url)
    api_url, api_key = _auth_settings(auth_url, allow_remote)
    root = repo_root()
    manifests = manifests_or_error(root)

    existing, summary, installed = asyncio.run(_create_preflight(url, slug))
    if existing is not None:
        typer.echo(f"tenant {slug!r} already exists (id {existing}); {summary}")
        return

    requested = [m.strip() for m in modules.split(",") if m.strip()]
    if not requested:
        requested = sorted(installed)
        if not requested:
            raise typer.BadParameter("no modules installed; run `erp modules install --all` first")
    plan = _enable_plan(requested, manifests, installed)
    password, generated = _read_password(password_stdin)

    auth_user_id = _create_auth_user(api_url, api_key, admin_email, password)
    try:
        user_uuid = UUID(auth_user_id)
    except ValueError as exc:
        _delete_auth_user(api_url, api_key, auth_user_id)
        raise typer.BadParameter(
            f"auth admin API returned an invalid user id: {auth_user_id!r}"
        ) from exc
    try:
        tenant_id = asyncio.run(
            _with_sidecar(
                api_url,
                api_key,
                _create_tenant_rows(url, slug, name or slug, admin_email, user_uuid, plan),
            )
        )
    except CommitOutcomeUnknownError as exc:
        # The tenant may exist: deleting its admin's account would lock it out.
        raise typer.BadParameter(
            f"{exc}; the sign-in account {auth_user_id} was kept. Run the command again:"
            " it says whether the tenant exists. If it does not, delete that account first."
        ) from exc
    except Exception:
        _delete_auth_user(api_url, api_key, auth_user_id)
        raise

    sample_note = ""
    if with_sample_data:
        rows_loaded, files = asyncio.run(
            _with_sidecar(api_url, api_key, _load_sample(url, tenant_id, user_uuid, plan, root))
        )
        if files:
            sample_note = f"; sample data: {rows_loaded} row(s) from {', '.join(files)}"
        else:
            sample_note = "; sample data already loaded, skipped"

    typer.echo(f"tenant {slug!r} created (id {tenant_id})")
    typer.echo(f"modules enabled: {', '.join(plan)}{sample_note}")
    typer.echo(f"admin: {admin_email}")
    if generated:
        typer.echo(f"admin password (shown once, never stored): {password}")


async def _with_sidecar[T](base_url: str, key: str, work: Coroutine[Any, Any, T]) -> T:
    """Run ``work`` with the kernel reading sign-in data from this command's sidecar.

    The ``core."user"`` write hook asks the sign-in service whether the id
    exists; it must ask the one ``--auth-internal-url`` names.
    """
    async with use_sidecar(base_url, key):
        return await work


async def _create_preflight(url: str, slug: str) -> tuple[UUID | None, str, set[str]]:
    """Idempotency check plus installed-module set in one connection."""
    conn = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        tenant_id = await _fetch_tenant_id(conn, slug)
        if tenant_id is None:
            return None, "", await _installed_names(conn)
        return tenant_id, await _existing_summary(conn, tenant_id), set()
    finally:
        await conn.close()


async def _create_tenant_rows(
    url: str,
    slug: str,
    display_name: str,
    admin_email: str,
    user_id: UUID,
    plan: list[str],
) -> UUID:
    """Insert tenant, Tenant Admin role, user row, membership and modules atomically."""
    conn = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        async with settled_transaction(conn, url):
            tenant = await insert(conn, TENANT, {"name": display_name, "slug": slug})
            tenant_id = UUID(str(tenant["id"]))
            role = await insert(
                conn,
                ROLE,
                {"name": _ADMIN_ROLE, "description": "Full tenant administration"},
                tenant_id=tenant_id,
            )
            await insert(
                conn,
                USER,
                {"id": user_id, "active_tenant_id": tenant_id, "display_name": admin_email},
            )
            await insert(
                conn,
                USER_ROLE,
                {"user_id": user_id, "role_id": role["id"]},
                tenant_id=tenant_id,
            )
            await _enable_modules(conn, tenant_id, plan)
            return tenant_id
    finally:
        await conn.close()


async def _load_sample(
    engine_url: str,
    tenant_id: UUID,
    user_id: UUID,
    plan: list[str],
    root: Path,
) -> tuple[int, list[str]]:
    conn = await asyncpg.connect(engine_url, connection_class=CheckedConnection)
    try:
        return await _load_sample_data(conn, tenant_id, user_id, plan, root)
    finally:
        await conn.close()


@tenant_app.command("enable")
def enable(
    tenant: str = typer.Argument(..., help="Tenant slug"),
    module: str = typer.Argument(..., help="Module name, e.g. crm"),
    preview: bool = typer.Option(
        False,
        "--preview",
        help="Show which modules would be enabled, changing nothing",
    ),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """Enable a module for a tenant (dependencies and auto-install bridges first)."""
    _validate_slug(tenant)
    validate_module_name(module)
    if module == "core":
        raise typer.BadParameter(
            "module 'core': core is the kernel and is always present"
            " (§9.11, issue #218); it needs no enablement."
        )
    url = resolve_database_url(database_url)
    plan, newly = asyncio.run(_enable_flow(url, tenant, [module], preview=preview))
    for name in plan:
        state = "enabled" if name in newly else "already enabled"
        typer.echo(f"tenant {tenant!r}: module {name} {state}")


async def _enabled_names(conn: asyncpg.Connection, tenant_id: UUID) -> set[str]:
    """Modules the tenant already has enabled (bridge triggers read this)."""
    rows = await conn.fetch(
        "select module from meta.tenant_module where tenant_id = $1 and state = 'enabled'",
        tenant_id,
    )
    return {str(r["module"]) for r in rows}


async def _enable_flow(
    url: str, slug: str, requested: list[str], *, preview: bool = False
) -> tuple[list[str], list[str]]:
    conn = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        tenant_id = await _fetch_tenant_id(conn, slug)
        if tenant_id is None:
            raise typer.BadParameter(f"unknown tenant: {slug!r}")
        installed = await _installed_names(conn)
        already = await _enabled_names(conn, tenant_id)
        plan = _enable_plan(requested, manifests_or_error(repo_root()), installed, already)
        if preview:
            return plan, []
        newly = await _enable_modules(conn, tenant_id, plan)
        return plan, newly
    finally:
        await conn.close()


@tenant_app.command("disable")
def disable(
    tenant: str = typer.Argument(..., help="Tenant slug"),
    module: str = typer.Argument(..., help="Module name, e.g. crm"),
    preview: bool = typer.Option(
        False,
        "--preview",
        help="Show which enabled modules would also be disabled, changing nothing",
    ),
    force: bool = typer.Option(
        False,
        "--force",
        help="Also disable dependents and bridges that need this module",
    ),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """Disable a module for a tenant (data is kept, the module can be re-enabled).

    Disabling previews every enabled module that would also be disabled
    (dependents plus ``auto_install`` bridges whose triggers break) and
    needs ``--force`` to proceed while others are affected.
    """
    _validate_slug(tenant)
    validate_module_name(module)
    if module == "core":
        raise typer.BadParameter(
            "module 'core': core is the kernel and is always present"
            " (§9.11, issue #218); it cannot be disabled."
        )
    url = resolve_database_url(database_url)
    asyncio.run(_disable_flow(url, tenant, module, preview=preview, force=force))


async def _disable_flow(url: str, slug: str, module: str, *, preview: bool, force: bool) -> None:
    conn = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        tenant_id = await _fetch_tenant_id(conn, slug)
        if tenant_id is None:
            raise typer.BadParameter(f"unknown tenant: {slug!r}")
        enabled = await _enabled_names(conn, tenant_id)
        if module not in enabled:
            typer.echo(f"tenant {slug!r}: module {module} already disabled")
            return
        try:
            plan = plan_disable(module, enabled, manifests_or_error(repo_root()))
        except ModuleActivationError as exc:
            raise typer.BadParameter(str(exc)) from exc
        extra = [name for name in plan.to_disable if name != module]
        if preview or (extra and not force):
            cascade = ", ".join(extra) if extra else "(nothing else)"
            unaffected = ", ".join(plan.unaffected) if plan.unaffected else "(none)"
            typer.echo(f"tenant {slug!r}: disabling {module} would also disable: {cascade}")
            typer.echo(f"unaffected: {unaffected}")
            if preview:
                return
            raise typer.BadParameter(
                f"refusing to disable {module!r} while {', '.join(extra)} need it;"
                " re-run with --force to disable them too (data is kept)"
            )
        from erp_core.modules.lifecycle import apply_disable_plan

        await apply_disable_plan(conn, tenant_id=tenant_id, plan=plan)
        typer.echo(f"tenant {slug!r}: module {module} disabled (data kept)")
        for name in extra:
            typer.echo(f"tenant {slug!r}: module {name} disabled (needed {module})")
    finally:
        await conn.close()


@tenant_app.command("list")
def list_tenants(
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """List tenants with enabled-module and user counts."""
    url = resolve_database_url(database_url)
    rows = asyncio.run(_list_flow(url))
    typer.echo("slug\tname\tstatus\tmodules\tusers")
    for record in rows:
        typer.echo(
            f"{record['slug']}\t{record['name']}\t{record['status']}"
            f"\t{record['modules']}\t{record['users']}"
        )


async def _list_flow(url: str) -> list[asyncpg.Record]:
    conn = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        rows = await conn.fetch(
            "select t.slug, t.name, t.status,"
            " (select count(*) from meta.tenant_module m"
            " where m.tenant_id = t.id and m.state = 'enabled') as modules,"
            " (select count(distinct user_id) from core.user_role r"
            " where r.tenant_id = t.id) as users"
            " from core.tenant t order by t.slug"
        )
        return list(rows)
    finally:
        await conn.close()


@tenant_app.command("show")
def show(
    slug: str = typer.Argument(..., help="Tenant slug"),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
    auth_url: str = typer.Option(
        "",
        "--auth-internal-url",
        envvar="AUTH_INTERNAL_URL",
        help="Auth sidecar internal listener URL (the users' addresses)",
    ),
) -> None:
    """Show one tenant: modules, users and roles."""
    _validate_slug(slug)
    url = resolve_database_url(database_url)
    # Only reads, so a sidecar elsewhere needs no extra permission.
    api_url, api_key = _auth_settings(auth_url, allow_remote=True)
    asyncio.run(_with_sidecar(api_url, api_key, _show_flow(url, slug)))


@tenant_app.command("suspend")
def suspend(
    slug: str = typer.Argument(..., help="Tenant slug"),
    reason: str = typer.Option(
        ..., "--reason", help="Why; goes to the audit log, which the tenant's administrators read"
    ),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """Stop all work in a tenant: people, service accounts, jobs and emails. Deletes nothing."""
    _change_status(slug, TENANT_SUSPENDED, reason, database_url)


@tenant_app.command("resume")
def resume(
    slug: str = typer.Argument(..., help="Tenant slug"),
    reason: str = typer.Option(
        ..., "--reason", help="Why; goes to the audit log, which the tenant's administrators read"
    ),
    database_url: str = typer.Option(
        "", "--database-url", envvar="DATABASE_URL", help="Postgres URL (platform owner)"
    ),
) -> None:
    """Reopen a suspended tenant. Jobs that waited run now; missed schedules are not made up."""
    _change_status(slug, TENANT_ACTIVE, reason, database_url)


def _change_status(slug: str, status: str, reason: str, database_url: str) -> None:
    _validate_slug(slug)
    if not reason.strip():
        raise typer.BadParameter("--reason must not be empty")
    url = resolve_database_url(database_url)
    changed = asyncio.run(_status_flow(url, slug, status, reason.strip()))
    typer.echo(f"tenant {slug!r} is {'now' if changed else 'already'} {status}")


async def _status_flow(url: str, slug: str, status: str, reason: str) -> bool:
    conn = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        async with publishing_transaction(conn):
            tenant_id = await _fetch_tenant_id(conn, slug)
            if tenant_id is None:
                raise typer.BadParameter(f"unknown tenant: {slug!r}")
            return await set_tenant_status(conn, tenant_id, status, reason=reason)
    finally:
        await conn.close()


async def _show_flow(url: str, slug: str) -> None:
    conn = await asyncpg.connect(url, connection_class=CheckedConnection)
    try:
        tenant = await conn.fetchrow(
            "select id, name, status from core.tenant where slug = $1", slug
        )
        if tenant is None:
            raise typer.BadParameter(f"unknown tenant: {slug!r}")
        tenant_id = UUID(str(tenant["id"]))
        typer.echo(f"slug: {slug}")
        typer.echo(f"name: {tenant['name']}")
        typer.echo(f"status: {tenant['status']}")
        modules = await conn.fetch(
            "select module, state from meta.tenant_module where tenant_id = $1 order by module",
            tenant_id,
        )
        typer.echo("modules:")
        if not modules:
            typer.echo("  (none)")
        for record in modules:
            typer.echo(f"  {record['module']}: {record['state']}")
        # Addresses are the sign-in service's: the kernel directory asks it
        # (issue #362); the CLI never reads the identity database itself.
        users = await list_tenant_users(conn, tenant_id)
        typer.echo("users:")
        if not users:
            typer.echo("  (none)")
        for record in users:
            typer.echo(f"  {record['email']} ({record['display_name']})")
        roles = await conn.fetch(
            "select name from core.role where tenant_id = $1 order by name", tenant_id
        )
        typer.echo("roles:")
        if not roles:
            typer.echo("  (none)")
        for record in roles:
            typer.echo(f"  {record['name']}")
    finally:
        await conn.close()
