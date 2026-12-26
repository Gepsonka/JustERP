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
  never 2xx, A's row unchanged (and at A's own row of the target first, the
  control: most must be accepted, or the refusals prove nothing);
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
from collections import Counter
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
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


def _entity(key: str, table: str, definition: dict[str, Any]) -> dict[str, Any]:
    """What the checks need to know about one entity, from its metadata."""
    fields = definition.get("fields", [])
    links = [f for f in fields if f.get("type") == "link" and f.get("target")]
    return {
        "key": key,
        "table": table,
        "links": {str(f["name"]): str(f["target"]) for f in links},
        "read_only": {str(f["name"]) for f in links if f.get("read_only")},
        "permlevels": {str(f["name"]): int(f.get("permlevel") or 0) for f in links},
        "tables": {str(f["name"]): str(f["target"]) for f in fields if f.get("type") == "table"},
        "tree": bool(definition.get("tree")),
        "amounts": {str(f["name"]) for f in fields if f.get("type") in {"currency", "decimal"}},
    }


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
        entities.append(_entity(str(row["key"]), str(row["table_name"]), definition or {}))
    return entities


_TYPE_VALUES: dict[str, Callable[[], Any]] = {
    "uuid": uuid.uuid4,
    "integer": lambda: 1,
    "smallint": lambda: 1,
    "bigint": lambda: 1,
    "numeric": lambda: Decimal(1),
    "double precision": lambda: 1.0,
    "real": lambda: 1.0,
    "boolean": lambda: False,
    "date": lambda: datetime.now(UTC).date(),
    "ARRAY": list,
    "bytea": lambda: b"x",
}


def _value_from_checks(checks: list[str], variant: int = 0) -> Any | None:
    """A value a single-column CHECK dictates (a digit/letter shape or the first literal)."""
    for check in checks:
        shape = _SHAPE.search(check)
        if shape:
            letters = "98765" if shape.group(1) == "0-9" else "ZYXWV"
            return letters[variant] * int(shape.group(2))
    for check in checks:
        literal = _FIRST_LITERAL.search(check)
        if literal and "~" not in check and ("ANY" in check or " IN " in check or "= '" in check):
            return literal.group(1).replace("''", "'")
    return None


def _value_for(data_type: str, checks: list[str], marker: str, variant: int = 0) -> Any:
    """A value that satisfies the column's type and simple CHECK constraints."""
    from_checks = _value_from_checks(checks, variant)
    if from_checks is not None:
        return from_checks
    if data_type in _TYPE_VALUES:
        return _TYPE_VALUES[data_type]()
    if data_type.startswith("timestamp"):
        return datetime.now(UTC)
    if data_type in {"jsonb", "json"}:
        return "[]" if any("array" in c for c in checks) else "{}"
    return f"{marker}{variant}" if variant else marker


@dataclass
class _RowDraft:
    """The INSERT being built for one seeded row (columns grow as CHECKs demand)."""

    schema: str
    name: str
    marker: str
    checks: list[asyncpg.Record]
    names: list[str]
    values: list[Any]

    @property
    def row_id(self) -> UUID:
        return self.values[1]  # type: ignore[no-any-return]

    @property
    def sql(self) -> str:
        placeholders = ", ".join(f"${i}" for i in range(1, len(self.values) + 1))
        quoted = ", ".join(f'"{n}"' for n in self.names)
        return f'INSERT INTO "{self.schema}"."{self.name}" ({quoted}) VALUES ({placeholders})'  # noqa: S608 identifiers come from the entity catalogue


async def _draft_row(
    admin: asyncpg.Connection, table: str, tenant_id: UUID, marker: str, variant: int = 0
) -> _RowDraft:
    """The INSERT for ``table`` with every required column filled with a plausible value."""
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
    draft = _RowDraft(
        schema=schema,
        name=name,
        marker=marker,
        checks=list(checks),
        names=["tenant_id", "id", "name"],
        values=[tenant_id, row_id, f"{marker}-{row_id.hex[:8]}"],
    )
    for column in columns:
        column_name = str(column["column_name"])
        # Whole names outside texts: neither a CHECK on ``rate_type`` nor the
        # option 'Cross rate' says anything about ``rate``.
        named = re.compile(rf"\b{re.escape(column_name)}\b")
        related = [
            str(c["def"]) for c in checks if named.search(re.sub(r"'[^']*'", "", str(c["def"])))
        ]
        draft.names.append(column_name)
        draft.values.append(_value_for(str(column["data_type"]), related, marker, variant))
    return draft


async def _violated_definition(
    admin: asyncpg.Connection, draft: _RowDraft, exc: asyncpg.CheckViolationError
) -> str:
    """The definition of the CHECK constraint ``exc`` reports."""
    definition = next(
        (
            str(c["def"])
            for c in draft.checks
            if exc.constraint_name and exc.constraint_name in str(c["def"])
        ),
        "",
    )
    constraint = await admin.fetchval(
        "SELECT pg_get_constraintdef(oid) FROM pg_constraint"
        " WHERE conrelid = $1::regclass AND conname = $2",
        f'"{draft.schema}"."{draft.name}"',
        exc.constraint_name,
    )
    return str(constraint or definition)


async def _add_missing_column(admin: asyncpg.Connection, draft: _RowDraft, definition: str) -> bool:
    """Fill the first nullable column the constraint names (customer or contact)."""
    all_columns = await admin.fetch(
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = $1 AND table_name = $2",
        draft.schema,
        draft.name,
    )
    missing = [
        c
        for c in all_columns
        if str(c["column_name"]) not in draft.names
        and re.search(rf"\b{re.escape(str(c['column_name']))}\b", definition)
    ]
    if not missing:
        return False
    draft.names.append(str(missing[0]["column_name"]))
    draft.values.append(_value_for(str(missing[0]["data_type"]), [], draft.marker))
    return True


def _flip_numeric_columns(draft: _RowDraft, definition: str, attempt: int) -> bool:
    """Zero the numeric columns the constraint names, then set one of them to 1."""
    numeric = [
        i
        for i, n in enumerate(draft.names)
        if isinstance(draft.values[i], (int, Decimal))
        and not isinstance(draft.values[i], bool)
        and n in definition
    ]
    if not numeric:
        return False
    for i in numeric:
        draft.values[i] = Decimal(0) if isinstance(draft.values[i], Decimal) else 0
    pick = numeric[attempt % len(numeric)]
    draft.values[pick] = Decimal(1) if isinstance(draft.values[pick], Decimal) else 1
    return True


async def _repair_draft(
    admin: asyncpg.Connection,
    draft: _RowDraft,
    exc: asyncpg.CheckViolationError,
    attempt: int,
) -> bool:
    """Adjust the draft after a CHECK violation; ``False`` when nothing can be changed."""
    definition = await _violated_definition(admin, draft, exc)
    if await _add_missing_column(admin, draft, definition):
        return True
    return _flip_numeric_columns(draft, definition, attempt)


async def _seed_row(
    admin: asyncpg.Connection,
    table: str,
    tenant_id: UUID,
    marker: str,
    *,
    variant: int = 0,
    values: dict[str, Any] | None = None,
) -> UUID:
    """Insert one row for ``tenant_id`` with every required column filled.

    Runs with triggers and foreign-key checks off (``session_replication_role
    = replica``): the row only has to exist for the isolation checks.
    """
    draft = await _draft_row(admin, table, tenant_id, marker, variant)
    for column, value in (values or {}).items():
        if column in draft.names:
            draft.values[draft.names.index(column)] = value
        else:
            draft.names.append(column)
            draft.values.append(value)
    # Multi-column CHECKs (debit xor credit, ...): retry with the numeric
    # columns the failing constraint names set to 0, then one of them to 1.
    for attempt in range(8):
        try:
            async with admin.transaction():
                await admin.execute(draft.sql, *draft.values)
        except asyncpg.CheckViolationError as exc:
            if attempt == 7 or not await _repair_draft(admin, draft, exc, attempt):
                raise
        else:
            return draft.row_id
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
                f'DELETE FROM "{row["table_schema"]}"."{row["table_name"]}"'  # noqa: S608 catalogue identifiers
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


def _link_rows(entity: dict[str, Any]) -> dict[str, tuple[int, int]]:
    """Per link field: which row of its target the control picks, and which it starts on.

    Rows are numbered per target and tenant. No two link fields of a row share one, a
    field never points at its own row, and the control always changes the value.
    """
    seen: Counter[str] = Counter()
    picks: dict[str, tuple[int, int]] = {}
    for field, target in entity["links"].items():
        first = (1 if target == entity["key"] else 0) + 2 * seen[target]
        seen[target] += 1
        picks[field] = (first, first + 1)
    return picks


async def _columns(admin: asyncpg.Connection, table: str) -> set[str]:
    schema, name = table.split(".", 1)
    rows = await admin.fetch(
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = $1 AND table_name = $2",
        schema,
        name,
    )
    return {str(row["column_name"]) for row in rows}


async def _seed_targets(
    admin: asyncpg.Connection, world: dict[str, Any], entities: dict[str, dict[str, Any]]
) -> dict[str, dict[str, list[UUID]]]:
    """The rows of each entity and tenant, with as many as the link controls need."""
    needed: Counter[str] = Counter()
    for entity in entities.values():
        for field, (_, start) in _link_rows(entity).items():
            target = entity["links"][field]
            needed[target] = max(needed[target], start + 1)
    pool = {key: {side: [world["rows"][key][side]] for side in ("a", "b")} for key in entities}
    for key, entity in entities.items():
        # A parent in a tree has to be a group.
        group = entity["tree"] and "is_group" in await _columns(admin, entity["table"])
        for side, marker in (("a", "ISOA"), ("b", "ISOB")):
            for variant in range(1, needed[key]):
                row_id = await _seed_row(
                    admin,
                    entity["table"],
                    world[side]["tenant_id"],
                    marker,
                    variant=variant,
                    values={"is_group": True} if group else None,
                )
                pool[key][side].append(row_id)
    return pool


async def _set_links(
    admin: asyncpg.Connection,
    entity: dict[str, Any],
    row_id: UUID,
    targets: dict[str, UUID],
) -> None:
    """Write the link columns of one row (``targets``: field to row id)."""
    columns = await _columns(admin, entity["table"])
    for field, target_id in targets.items():
        if field in columns:
            await admin.execute(
                f'UPDATE {entity["table"]} SET "{field}" = $1 WHERE id = $2',  # noqa: S608 catalogue identifiers
                target_id,
                row_id,
            )


@pytest_asyncio.fixture
async def linked(world: dict[str, Any]) -> dict[str, Any]:
    """Data a link change is accepted on, the same for both tenants.

    Each tenant gets the further rows of the link targets its controls need, valid values
    in the link columns of its rows, and one line in every child table of a document.
    """
    admin: asyncpg.Connection = world["admin"]
    entities = {e["key"]: e for e in world["entities"]}
    children = {
        str(row["key"]): _entity(str(row["key"]), str(row["table_name"]), json.loads(row["d"]))
        for row in await admin.fetch(
            "SELECT key, table_name, definition::text AS d FROM meta.entity"
            " WHERE is_active AND is_child"
        )
    }
    async with admin.transaction():
        await admin.execute("SET LOCAL session_replication_role = replica")
        pool = await _seed_targets(admin, world, entities)
        # Documents without a currency of their own are in USD, which has to be active.
        await admin.execute(
            "UPDATE masterdata.currency SET code = 'USD' WHERE id = ANY($1::uuid[])",
            [world["rows"]["masterdata.Currency"][side] for side in ("a", "b")],
        )
        for key, entity in entities.items():
            for side, marker in (("a", "ISOA"), ("b", "ISOB")):
                row_id = world["rows"][key][side]
                starts = {
                    field: pool[entity["links"][field]][side][start]
                    for field, (_, start) in _link_rows(entity).items()
                    if entity["links"][field] in pool and field not in entity["read_only"]
                }
                await _set_links(admin, entity, row_id, starts)
                for field, child_key in entity["tables"].items():
                    child = children[child_key]
                    line = await _seed_row(
                        admin,
                        child["table"],
                        world[side]["tenant_id"],
                        marker,
                        values={
                            "parent_id": row_id,
                            "parent_field": field,
                            "idx": 1,
                            **{name: Decimal(1) for name in child["amounts"]},
                        },
                    )
                    firsts = {
                        name: pool[target][side][0]
                        for name, target in child["links"].items()
                        if target in pool
                    }
                    await _set_links(admin, child, line, firsts)
    invalidate_all_cached()
    return {**world, "pool": pool}


async def _editor_roles(admin: asyncpg.Connection) -> tuple[str, ...]:
    """Tenant Admin, plus the roles a workflow lets edit a document (its metadata)."""
    rows = await admin.fetch("SELECT definition::text AS d FROM meta.workflow WHERE is_active")
    roles = {
        role
        for row in rows
        for state in json.loads(row["d"]).get("states", [])
        for role in state.get("edit_roles") or []
    }
    return ("Tenant Admin", *sorted(roles))


async def _writable(admin: asyncpg.Connection, roles: tuple[str, ...]) -> set[tuple[str, int]]:
    """The (entity, permlevel) pairs ``roles`` may write."""
    rows = await admin.fetch(
        "SELECT entity_key, permlevel FROM meta.permission"
        " WHERE can_write AND role = ANY($1::text[])",
        list(roles),
    )
    return {(str(row["entity_key"]), int(row["permlevel"])) for row in rows}


def _can_be_set(entity: dict[str, Any], field: str, writable: set[tuple[str, int]]) -> bool:
    """Whether the metadata allows writing the link: only then is it a control."""
    levels = {0, entity["permlevels"][field]}
    return field not in entity["read_only"] and all((entity["key"], n) in writable for n in levels)


def _app_for(member: dict[str, UUID], roles: tuple[str, ...] = ("Tenant Admin",)) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return RequestContext(
            user_id=str(member["user_id"]),
            tenant_id=str(member["tenant_id"]),
            roles=roles,
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )

    app.dependency_overrides[get_request_context] = _override
    return app


async def _snapshot(admin: asyncpg.Connection, table: str, row_id: UUID) -> object:
    schema, name = table.split(".", 1)
    row = await admin.fetchrow(
        f'SELECT * FROM "{schema}"."{name}" WHERE id = $1',  # noqa: S608 catalogue identifiers
        row_id,
    )
    return None if row is None else {k: str(v) for k, v in dict(row).items()}


def _failing_client(app: FastAPI, problems: list[str]) -> httpx.AsyncClient:
    """A client that records every 5xx as a problem, whatever the request.

    A runtime guard refusal (``TenantScopeError``, an unscoped statement)
    surfaces as a 500; no request in these suites may pass with one.
    """

    async def _record_server_error(response: httpx.Response) -> None:
        if response.status_code >= 500:
            request = response.request
            problems.append(f"{request.method} {request.url.path} -> {response.status_code}")

    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        event_hooks={"response": [_record_server_error]},
    )


async def _check_own_row(
    client: httpx.AsyncClient, key: str, own: UUID, problems: list[str]
) -> bool | None:
    """Whether A reads its own row; ``None`` when that is wrongly refused (skip the entity)."""
    mine = await client.get(f"/api/v1/resource/{key}/{own}")
    readable = mine.status_code == 200
    if not readable and key not in NOT_GENERICALLY_READABLE:
        problems.append(f"{key}: A cannot read its own row ({mine.status_code})")
        return None
    if readable and key in NOT_GENERICALLY_READABLE:
        problems.append(f"{key}: now readable; drop it from NOT_GENERICALLY_READABLE")
    return readable


async def _check_reads(
    client: httpx.AsyncClient,
    key: str,
    rows: dict[str, UUID],
    readable: bool,
    problems: list[str],
) -> None:
    """A never reads, lists, searches, aggregates or traverses B's row."""
    own, foreign = rows["a"], rows["b"]
    base = f"/api/v1/resource/{key}"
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


async def _check_foreign_writes(
    client: httpx.AsyncClient,
    admin: asyncpg.Connection,
    entity: dict[str, Any],
    foreign: UUID,
    problems: list[str],
) -> None:
    """A's PATCH and DELETE of B's row are refused and leave it unchanged."""
    key, table = entity["key"], entity["table"]
    base = f"/api/v1/resource/{key}"
    before = await _snapshot(admin, table, foreign)
    response = await client.patch(f"{base}/{foreign}", json={"name": "HIJACKED", "version": 1})
    if response.is_success:
        problems.append(f"{key}: PATCH B's row -> {response.status_code}")
    response = await client.delete(f"{base}/{foreign}")
    if response.is_success:
        problems.append(f"{key}: DELETE B's row -> {response.status_code}")
    if await _snapshot(admin, table, foreign) != before:
        problems.append(f"{key}: B's row changed through tenant A")


async def _check_link(
    client: httpx.AsyncClient,
    admin: asyncpg.Connection,
    entity: dict[str, Any],
    field: str,
    *,
    own: UUID,
    target_rows: dict[str, UUID],
    problems: list[str],
) -> bool:
    """Point ``field`` of A's row at B's target row (refused); whether the control passed."""
    key, table, target = entity["key"], entity["table"], entity["links"][field]
    base = f"/api/v1/resource/{key}"
    # Control: linking to A's own target row is accepted, so the refusal
    # below is about the tenant, not about the payload.
    current = await client.get(f"{base}/{own}")
    version = current.json().get("version", 1) if current.is_success else 1
    control = await client.patch(
        f"{base}/{own}", json={field: str(target_rows["a"]), "version": version}
    )
    if control.is_success:
        version = control.json().get("version", version + 1)
    before = await _snapshot(admin, table, own)
    response = await client.patch(
        f"{base}/{own}", json={field: str(target_rows["b"]), "version": version}
    )
    if response.is_success:
        problems.append(f"{key}.{field}: linking to B's {target} -> 2xx")
    if await _snapshot(admin, table, own) != before:
        problems.append(f"{key}.{field}: A's row now links to B's {target}")
    return control.is_success


async def _check_links(
    client: httpx.AsyncClient,
    admin: asyncpg.Connection,
    entity: dict[str, Any],
    pool: dict[str, dict[str, list[UUID]]],
    *,
    writable: set[tuple[str, int]],
    problems: list[str],
) -> tuple[int, int]:
    """Run the link checks of one entity; returns (controls, controls accepted)."""
    checked = controlled = 0
    picks = _link_rows(entity)
    for field, target in entity["links"].items():
        if target not in pool:
            continue
        own = pool[entity["key"]]["a"][0]
        target_rows = {side: pool[target][side][picks[field][0]] for side in ("a", "b")}
        accepted = await _check_link(
            client, admin, entity, field, own=own, target_rows=target_rows, problems=problems
        )
        if _can_be_set(entity, field, writable):
            checked += 1
            controlled += accepted
    return checked, controlled


async def test_every_entity_is_isolated_between_tenants(linked: dict[str, Any]) -> None:
    admin: asyncpg.Connection = linked["admin"]
    rows: dict[str, dict[str, UUID]] = linked["rows"]
    problems: list[str] = []
    links_checked = links_controlled = 0
    assert len(linked["entities"]) >= 30, "the entity enumeration went hollow"
    roles = await _editor_roles(admin)
    writable = await _writable(admin, roles)
    async with (
        _failing_client(_app_for(linked["a"]), problems) as client,
        _failing_client(_app_for(linked["a"], roles), problems) as editor,
    ):
        for entity in linked["entities"]:
            key = entity["key"]
            readable = await _check_own_row(client, key, rows[key]["a"], problems)
            if readable is None:
                continue
            await _check_reads(client, key, rows[key], readable, problems)
            await _check_foreign_writes(client, admin, entity, rows[key]["b"], problems)
            checked, controlled = await _check_links(
                editor, admin, entity, linked["pool"], writable=writable, problems=problems
            )
            links_checked += checked
            links_controlled += controlled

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
            f'SELECT * FROM "{row["table_schema"]}"."{row["table_name"]}"'  # noqa: S608 catalogue identifiers
            " WHERE tenant_id = $1 ORDER BY 1",
            tenant_id,
        )
        snapshot.extend(f"{row['table_name']}:{sorted(dict(r).items())!s}" for r in rows)
    return snapshot


async def _b_names(admin: asyncpg.Connection, world: dict[str, Any]) -> dict[str, str]:
    """The ``name`` of tenant B's seeded row of every entity."""
    names: dict[str, str] = {}
    for entity in world["entities"]:
        schema, name = entity["table"].split(".", 1)
        names[entity["key"]] = str(
            await admin.fetchval(
                f'SELECT name FROM "{schema}"."{name}" WHERE id = $1',  # noqa: S608 identifiers come from the entity catalogue
                world["rows"][entity["key"]]["b"],
            )
        )
    return names


def _module_routes(app: FastAPI) -> list[tuple[str, str]]:
    """Every (method, path) of the mounted module routes."""
    from erp_api.module_routers import iter_served_routes

    module_keys = set(getattr(app.state, "module_route_paths", frozenset()))
    return sorted(
        (method, path)
        for path, methods in iter_served_routes(app.routes)
        for method in methods
        if f"{method} {path}" in module_keys and method in {"GET", "POST", "PATCH", "PUT", "DELETE"}
    )


def _sweep_urls(
    template: str, world: dict[str, Any], b_names: dict[str, str], b_ids: set[str]
) -> list[str]:
    """The URLs to request for ``template``: path parameters filled with B's ids and names."""
    params = _PATH_PARAM.findall(template)
    if not params:
        return [template]
    # ``/api/v1/m/<module>/...`` or the stable ``/api/v1/<module>/...`` alias.
    module = template.removeprefix("/api/v1/").removeprefix("m/").split("/", 1)[0]
    candidates = [
        (str(world["rows"][e["key"]]["b"]), b_names[e["key"]])
        for e in world["entities"]
        if e["key"].split(".", 1)[0] == module
    ] or [(next(iter(b_ids)), "ISOB")]
    fills = [
        _PATH_PARAM.sub(value, template)
        for row_id, row_name in candidates
        for value in (row_id, row_name)
    ]
    return list(dict.fromkeys(fills))


def _sweep_problem(
    method: str, template: str, url: str, response: httpx.Response, b_ids: set[str]
) -> str | None:
    """What is wrong with ``response`` to a sweep request, or ``None`` when it is fine."""
    # An error may echo the caller's own path input; anything else of B's in
    # the body is a leak.
    text = response.text
    for fragment in url.split("/"):
        if fragment:
            text = text.replace(fragment, "")
    leaked = any(b_id in text for b_id in b_ids) or "ISOB-" in text
    described = f"{method} {template} ({url})"
    # 5xx (a TenantScopeError surfaces as one) is recorded by _failing_client.
    if response.is_success and _PATH_PARAM.search(template):
        # The path names one of B's rows: any success reached it.
        return f"{described} -> {response.status_code}"
    if response.is_success and leaked:
        return f"{described} returned B's data"
    if leaked:
        return f"{described} echoed B's data in an error"
    return None


async def test_every_module_route_is_isolated_between_tenants(world: dict[str, Any]) -> None:
    """Sweep every mounted module route as tenant A with tenant B's ids.

    Each path parameter is filled with every B row id (and name) of the
    route's module; collection routes get no parameters. A response may never
    be a success that carries B's data, and B's rows must be byte-identical
    after the sweep (no write route reaches them). Module suites add the
    scenario-level checks (``modules/*/tests/*isolation*``).
    """
    admin: asyncpg.Connection = world["admin"]
    rows: dict[str, dict[str, UUID]] = world["rows"]
    b_tenant = world["b"]["tenant_id"]
    b_ids = {str(r["b"]) for r in rows.values()}
    b_names = await _b_names(admin, world)
    before = await _tenant_fingerprint(admin, b_tenant)

    app = _app_for(world["a"])
    routes = _module_routes(app)
    assert len(routes) >= 50, "the module route enumeration went hollow"

    problems: list[str] = []
    swept = 0
    async with _failing_client(app, problems) as client:
        for method, template in routes:
            if _SWEEP_SKIP.search(template):
                continue
            for url in _sweep_urls(template, world, b_names, b_ids):
                body: dict[str, Any] | None = None if method in {"GET", "DELETE"} else {}
                response = await client.request(method, url, json=body)
                swept += 1
                problem = _sweep_problem(method, template, url, response, b_ids)
                if problem:
                    problems.append(problem)
    after = await _tenant_fingerprint(admin, b_tenant)
    if after != before:
        problems.append("tenant B's rows changed during the sweep")
    assert swept >= len(routes)
    assert not problems, "module route isolation broken:\n" + "\n".join(problems)
