"""Every entity, two tenants: A never reads, lists, counts, updates, deletes or links to B (#343).

Tenant isolation is the engine's job (no row-level security): this suite
proves it for **every** installed entity through the generic API, which is
the one handler every entity is served by. For each active, non-child,
non-singleton entity a row is seeded for tenant A and for tenant B (directly,
as the table owner, with type-appropriate values for the required columns),
then tenant A's Tenant Admin:

- reads B's row by id: never 2xx, never B's data;
- lists, searches and aggregates (count): B's row never appears;
- patches and deletes B's row: never 2xx, B's row unchanged;
- points each link field of its own row at B's row of the target entity:
  never 2xx, A's row unchanged;
- reads B's children, ancestors, timeline and comments: never 2xx.

A's own row is read back first (200), so a refusal is never vacuous: an
entity Tenant Admin cannot read at all fails the suite instead of passing it.
Child entities are covered through their parent's ``/children`` route and
singletons by the settings isolation tests in ``test_isolation.py``.
"""

from __future__ import annotations

import json
import os
import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.main import create_app
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI

ROOT = Path(__file__).resolve().parents[3]
#: The kernel plus every module shipped in this repository (scratch modules
#: other suites register for a moment are not part of the product).
SHIPPED_MODULES = {"core"} | {p.parent.name for p in (ROOT / "modules").glob("*/module.yaml")}

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db

#: Entities the generic API refuses to Tenant Admin by design (served by
#: dedicated, caller-scoped routes instead). B's row must still be refused.
NOT_GENERICALLY_READABLE: dict[str, str] = {
    "core.UserViewSettings": (
        "per-user view settings, served only by the caller-scoped preferences and "
        "theme routes (covered in test_isolation.py)"
    ),
}

_FIRST_LITERAL = re.compile(r"'((?:[^']|'')*)'")
_SHAPE = re.compile(r"~ '\^\[(A-Z|0-9)\]\{(\d+)\}\$'")


@pytest_asyncio.fixture(autouse=True)
async def _close_engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


async def _make_member(admin: asyncpg.Connection, tag: str) -> dict[str, UUID]:
    tenant_id, user_id, role_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await create_identity_user(admin, user_id, f"iso343-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Iso343 {tag}",
        f"iso343-{tag}-{tenant_id.hex[:12]}",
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
    await admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
        " SELECT $1, name, 'enabled' FROM meta.installed_module"
        " ON CONFLICT (tenant_id, module) DO NOTHING",
        tenant_id,
    )
    return {"tenant_id": tenant_id, "user_id": user_id}


async def _entities(admin: asyncpg.Connection) -> list[dict[str, Any]]:
    """Every active top-level entity of the kernel and the installed modules."""
    rows = await admin.fetch(
        "SELECT e.key, e.module, e.table_name, e.definition FROM meta.entity e"
        " WHERE e.is_active AND NOT e.is_child AND NOT coalesce(e.is_singleton, false)"
        " AND (e.module = 'core' OR e.module IN (SELECT name FROM meta.installed_module))"
        " ORDER BY e.key"
    )
    rows = [row for row in rows if str(row["module"]) in SHIPPED_MODULES]
    entities = []
    for row in rows:
        definition = row["definition"]
        if isinstance(definition, str):
            definition = json.loads(definition)
        links = {
            str(f["name"]): str(f["target"])
            for f in (definition or {}).get("fields", [])
            if f.get("type") == "link" and f.get("target")
        }
        entities.append({"key": str(row["key"]), "table": str(row["table_name"]), "links": links})
    return entities


def _value_for(data_type: str, checks: list[str], marker: str) -> Any:
    """A value that satisfies the column's type and simple CHECK constraints."""
    for check in checks:
        shape = _SHAPE.search(check)
        if shape:
            return ("9" if shape.group(1) == "0-9" else "Z") * int(shape.group(2))
    for check in checks:
        literal = _FIRST_LITERAL.search(check)
        if literal and "~" not in check and ("ANY" in check or " IN " in check or "= '" in check):
            return literal.group(1).replace("''", "'")
    if data_type == "uuid":
        return uuid.uuid4()
    if data_type in {"integer", "smallint", "bigint"}:
        return 1
    if data_type == "numeric":
        return Decimal(1)
    if data_type in {"double precision", "real"}:
        return 1.0
    if data_type == "boolean":
        return False
    if data_type == "date":
        return date.today()
    if data_type.startswith("timestamp"):
        return datetime.now(UTC)
    if data_type in {"jsonb", "json"}:
        return "[]" if any("array" in c for c in checks) else "{}"
    if data_type == "ARRAY":
        return []
    if data_type == "bytea":
        return b"x"
    return marker


async def _seed_row(admin: asyncpg.Connection, table: str, tenant_id: UUID, marker: str) -> UUID:
    """Insert one row for ``tenant_id`` with every required column filled.

    Runs with triggers and foreign-key checks off (``session_replication_role
    = replica``): the row only has to exist for the isolation checks.
    """
    schema, name = table.split(".", 1)
    columns = await admin.fetch(
        "SELECT c.column_name, c.data_type FROM information_schema.columns c"
        " WHERE c.table_schema = $1 AND c.table_name = $2 AND c.is_nullable = 'NO'"
        " AND c.column_default IS NULL AND c.is_generated = 'NEVER'"
        " AND c.column_name NOT IN ('tenant_id', 'id', 'name')",
        schema,
        name,
    )
    checks = await admin.fetch(
        "SELECT pg_get_constraintdef(oid) AS def FROM pg_constraint"
        " WHERE conrelid = $1::regclass AND contype = 'c'",
        f'"{schema}"."{name}"',
    )
    row_id = uuid.uuid4()
    names = ["tenant_id", "id", "name"]
    values: list[Any] = [tenant_id, row_id, f"{marker}-{row_id.hex[:8]}"]
    for column in columns:
        column_name = str(column["column_name"])
        related = [str(c["def"]) for c in checks if column_name in str(c["def"])]
        names.append(column_name)
        values.append(_value_for(str(column["data_type"]), related, marker))
    placeholders = ", ".join(f"${i}" for i in range(1, len(values) + 1))
    quoted = ", ".join(f'"{n}"' for n in names)
    sql = f'INSERT INTO "{schema}"."{name}" ({quoted}) VALUES ({placeholders})'
    # Multi-column CHECKs (debit xor credit, ...): retry with the numeric
    # columns the failing constraint names set to 0, then one of them to 1.
    for attempt in range(8):
        try:
            async with admin.transaction():
                await admin.execute(sql, *values)
            return row_id
        except asyncpg.CheckViolationError as exc:
            if attempt == 7:
                raise
            definition = next(
                (
                    str(c["def"])
                    for c in checks
                    if exc.constraint_name and exc.constraint_name in str(c["def"])
                ),
                "",
            )
            constraint = await admin.fetchval(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
                " WHERE conrelid = $1::regclass AND conname = $2",
                f'"{schema}"."{name}"',
                exc.constraint_name,
            )
            definition = str(constraint or definition)
            # A nullable column the constraint needs (customer or contact):
            # fill the first missing one the constraint names.
            all_columns = await admin.fetch(
                "SELECT column_name, data_type FROM information_schema.columns"
                " WHERE table_schema = $1 AND table_name = $2",
                schema,
                name,
            )
            missing = [
                c
                for c in all_columns
                if str(c["column_name"]) not in names
                and re.search(rf"\b{re.escape(str(c['column_name']))}\b", definition)
            ]
            if missing:
                names.append(str(missing[0]["column_name"]))
                values.append(_value_for(str(missing[0]["data_type"]), [], marker))
                placeholders = ", ".join(f"${i}" for i in range(1, len(values) + 1))
                quoted = ", ".join(f'"{n}"' for n in names)
                sql = f'INSERT INTO "{schema}"."{name}" ({quoted}) VALUES ({placeholders})'
                continue
            numeric = [
                i
                for i, n in enumerate(names)
                if isinstance(values[i], (int, Decimal))
                and not isinstance(values[i], bool)
                and n in definition
            ]
            if not numeric:
                raise
            for i in numeric:
                values[i] = Decimal(0) if isinstance(values[i], Decimal) else 0
            pick = numeric[attempt % len(numeric)]
            values[pick] = Decimal(1) if isinstance(values[pick], Decimal) else 1
    raise AssertionError("unreachable")


async def _cleanup(admin: asyncpg.Connection, tenant_ids: list[UUID]) -> None:
    tables = await admin.fetch(
        "SELECT c.table_schema, c.table_name FROM information_schema.columns c"
        " JOIN information_schema.tables t ON t.table_schema = c.table_schema"
        " AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE'"
        " WHERE c.column_name = 'tenant_id'"
        " AND c.table_schema NOT IN ('pg_catalog', 'information_schema')"
    )
    async with admin.transaction():
        await admin.execute("SET LOCAL session_replication_role = replica")
        for row in tables:
            await admin.execute(
                f'DELETE FROM "{row["table_schema"]}"."{row["table_name"]}"'
                " WHERE tenant_id = ANY($1::uuid[])",
                tenant_ids,
            )
        await admin.execute('DELETE FROM core."user" WHERE id = ANY($1::uuid[])', tenant_ids)
        await admin.execute("DELETE FROM core.tenant WHERE id = ANY($1::uuid[])", tenant_ids)


@pytest_asyncio.fixture
async def world() -> AsyncIterator[dict[str, Any]]:
    """Two tenants with every installed module enabled and one row per entity each."""
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_a = await _make_member(admin, "a")
    tenant_b = await _make_member(admin, "b")
    rows: dict[str, dict[str, UUID]] = {}
    entities = await _entities(admin)
    try:
        async with admin.transaction():
            await admin.execute("SET LOCAL session_replication_role = replica")
            for entity in entities:
                rows[entity["key"]] = {
                    "a": await _seed_row(admin, entity["table"], tenant_a["tenant_id"], "ISOA"),
                    "b": await _seed_row(admin, entity["table"], tenant_b["tenant_id"], "ISOB"),
                }
        invalidate_all_cached()
        yield {"a": tenant_a, "b": tenant_b, "entities": entities, "rows": rows, "admin": admin}
    finally:
        try:
            await _cleanup(admin, [tenant_a["tenant_id"], tenant_b["tenant_id"]])
            for tenant in (tenant_a, tenant_b):
                await delete_identity_user(admin, tenant["user_id"])
        finally:
            invalidate_all_cached()
            await admin.close()


def _app_for(member: dict[str, UUID]) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=("Tenant Admin",),
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def _snapshot(admin: asyncpg.Connection, table: str, row_id: UUID) -> object:
    schema, name = table.split(".", 1)
    row = await admin.fetchrow(f'SELECT * FROM "{schema}"."{name}" WHERE id = $1', row_id)
    return None if row is None else {k: str(v) for k, v in dict(row).items()}


async def test_every_entity_is_isolated_between_tenants(world: dict[str, Any]) -> None:
    admin: asyncpg.Connection = world["admin"]
    rows: dict[str, dict[str, UUID]] = world["rows"]
    problems: list[str] = []
    links_checked = links_controlled = 0
    assert len(world["entities"]) >= 30, "the entity enumeration went hollow"
    transport = httpx.ASGITransport(app=_app_for(world["a"]))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for entity in world["entities"]:
            key, table = entity["key"], entity["table"]
            own, foreign = rows[key]["a"], rows[key]["b"]
            base = f"/api/v1/resource/{key}"

            mine = await client.get(f"{base}/{own}")
            readable = mine.status_code == 200
            if not readable and key not in NOT_GENERICALLY_READABLE:
                problems.append(f"{key}: A cannot read its own row ({mine.status_code})")
                continue
            if readable and key in NOT_GENERICALLY_READABLE:
                problems.append(f"{key}: now readable; drop it from NOT_GENERICALLY_READABLE")

            response = await client.get(f"{base}/{foreign}")
            if response.is_success or response.status_code >= 500:
                problems.append(f"{key}: GET B's row by id -> {response.status_code}")

            for path, params in (
                (base, {"limit": 200}),
                (f"{base}/search", {"q": "ISO"}),
                (f"{base}/aggregate", {"group_by": "name", "measure": "count"}),
            ):
                response = await client.get(path, params=params)
                if str(foreign) in response.text or "ISOB-" in response.text:
                    problems.append(f"{key}: {path} leaks B's row")
            listed = await client.get(base, params={"limit": 200})
            if readable and listed.status_code == 200 and str(own) not in listed.text:
                problems.append(f"{key}: the list does not show A's own row")

            for suffix in ("children", "ancestors", "timeline", "comments"):
                response = await client.get(f"{base}/{foreign}/{suffix}")
                if response.is_success:
                    problems.append(f"{key}: GET B's {suffix} -> {response.status_code}")

            before = await _snapshot(admin, table, foreign)
            response = await client.patch(
                f"{base}/{foreign}", json={"name": "HIJACKED", "version": 1}
            )
            if response.is_success:
                problems.append(f"{key}: PATCH B's row -> {response.status_code}")
            response = await client.delete(f"{base}/{foreign}")
            if response.is_success:
                problems.append(f"{key}: DELETE B's row -> {response.status_code}")
            if await _snapshot(admin, table, foreign) != before:
                problems.append(f"{key}: B's row changed through tenant A")

            for field, target in entity["links"].items():
                target_rows = rows.get(target)
                if target_rows is None:
                    continue
                links_checked += 1
                # Control: linking to A's own target row is accepted, so the
                # refusal below is about the tenant, not about the payload.
                current = await client.get(f"{base}/{own}")
                version = current.json().get("version", 1) if current.is_success else 1
                control = await client.patch(
                    f"{base}/{own}", json={field: str(target_rows["a"]), "version": version}
                )
                if control.is_success:
                    links_controlled += 1
                    version = control.json().get("version", version + 1)
                before = await _snapshot(admin, table, own)
                response = await client.patch(
                    f"{base}/{own}", json={field: str(target_rows["b"]), "version": version}
                )
                if response.is_success:
                    problems.append(f"{key}.{field}: linking to B's {target} -> 2xx")
                if await _snapshot(admin, table, own) != before:
                    problems.append(f"{key}.{field}: A's row now links to B's {target}")

    assert not problems, "tenant isolation broken:\n" + "\n".join(problems)
    # The link checks must not go vacuous: most own-tenant links are accepted.
    assert links_checked >= 20
    assert links_controlled * 2 >= links_checked, (
        f"only {links_controlled} of {links_checked} own-tenant link controls were accepted"
    )


_PATH_PARAM = re.compile(r"\{([^{}:]+)(?::[^{}]*)?\}")
#: Module routes that stream or long-poll: a sweep request would block.
_SWEEP_SKIP = re.compile(r"/stream$|/events$|/sse$")


async def _tenant_fingerprint(admin: asyncpg.Connection, tenant_id: UUID) -> list[str]:
    """Every row tenant B owns in any tenant table, as text (change detector)."""
    tables = await admin.fetch(
        "SELECT c.table_schema, c.table_name FROM information_schema.columns c"
        " JOIN information_schema.tables t ON t.table_schema = c.table_schema"
        " AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE'"
        " WHERE c.column_name = 'tenant_id' AND c.table_schema NOT IN ('audit', 'events')"
        " AND c.table_schema NOT IN ('pg_catalog', 'information_schema')"
        " ORDER BY 1, 2"
    )
    snapshot: list[str] = []
    for row in tables:
        rows = await admin.fetch(
            f'SELECT * FROM "{row["table_schema"]}"."{row["table_name"]}"'
            " WHERE tenant_id = $1 ORDER BY 1",
            tenant_id,
        )
        snapshot.extend(f"{row['table_name']}:{sorted(dict(r).items())!s}" for r in rows)
    return snapshot


async def test_every_module_route_is_isolated_between_tenants(world: dict[str, Any]) -> None:
    """Sweep every mounted module route as tenant A with tenant B's ids.

    Each path parameter is filled with every B row id (and name) of the
    route's module; collection routes get no parameters. A response may never
    be a success that carries B's data, and B's rows must be byte-identical
    after the sweep (no write route reaches them). Module suites add the
    scenario-level checks (``modules/*/tests/*isolation*``).
    """
    from erp_api.module_routers import iter_served_routes

    admin: asyncpg.Connection = world["admin"]
    rows: dict[str, dict[str, UUID]] = world["rows"]
    b_tenant = world["b"]["tenant_id"]
    b_ids = {str(r["b"]) for r in rows.values()}
    b_names: dict[str, str] = {}
    for entity in world["entities"]:
        schema, name = entity["table"].split(".", 1)
        b_names[entity["key"]] = str(
            await admin.fetchval(
                f'SELECT name FROM "{schema}"."{name}" WHERE id = $1', rows[entity["key"]]["b"]
            )
        )
    before = await _tenant_fingerprint(admin, b_tenant)

    app = _app_for(world["a"])
    module_keys = set(getattr(app.state, "module_route_paths", frozenset()))
    routes = sorted(
        (method, path)
        for path, methods in iter_served_routes(app.routes)
        for method in methods
        if f"{method} {path}" in module_keys and method in {"GET", "POST", "PATCH", "PUT", "DELETE"}
    )
    assert len(routes) >= 50, "the module route enumeration went hollow"

    problems: list[str] = []
    swept = 0
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for method, template in routes:
            if _SWEEP_SKIP.search(template):
                continue
            params = _PATH_PARAM.findall(template)
            # ``/api/v1/m/<module>/...`` or the stable ``/api/v1/<module>/...`` alias.
            module = template.removeprefix("/api/v1/").removeprefix("m/").split("/", 1)[0]
            candidates = [
                (str(rows[e["key"]]["b"]), b_names[e["key"]])
                for e in world["entities"]
                if e["key"].split(".", 1)[0] == module
            ] or [(next(iter(b_ids)), "ISOB")]
            fills: list[str] = []
            if not params:
                fills.append(template)
            else:
                for row_id, row_name in candidates:
                    for value in (row_id, row_name):
                        fills.append(_PATH_PARAM.sub(value, template))
            for url in dict.fromkeys(fills):
                body = None if method in {"GET", "DELETE"} else {}
                response = await client.request(method, url, json=body)
                swept += 1
                # An error may echo the caller's own path input; anything
                # else of B's in the body is a leak.
                text = response.text
                for fragment in url.split("/"):
                    if fragment:
                        text = text.replace(fragment, "")
                leaked = any(b_id in text for b_id in b_ids) or "ISOB-" in text
                if response.status_code >= 500:
                    # A TenantScopeError (unscoped statement) surfaces here.
                    problems.append(f"{method} {template} ({url}) -> {response.status_code}")
                elif response.is_success and params:
                    # The path names one of B's rows: any success reached it.
                    problems.append(f"{method} {template} ({url}) -> {response.status_code}")
                elif response.is_success and leaked:
                    problems.append(f"{method} {template} ({url}) returned B's data")
                elif leaked and response.status_code < 500:
                    problems.append(f"{method} {template} ({url}) echoed B's data in an error")
    after = await _tenant_fingerprint(admin, b_tenant)
    if after != before:
        problems.append("tenant B's rows changed during the sweep")
    assert swept >= len(routes)
    assert not problems, "module route isolation broken:\n" + "\n".join(problems)
