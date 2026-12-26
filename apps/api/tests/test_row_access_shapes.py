# ruff: noqa: S608 - table names come from the constants below, values are bound.
"""Row access for child types with unusual shapes (issue #415).

Scratch entities in ``t415``: ``Row`` is a child type of both ``Alpha`` and
``Beta`` (and sits in two fields of ``Alpha``, one above permission level 0),
``Part`` is a child of the child ``Row``, ``Loop`` nests in itself, and
``Gamma`` holds no rows until a module patch gives it a table field. ``Beta``
belongs to a module of its own, ``t415b``. The two
shipped child types are covered path by path in ``test_row_access.py``.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.controllers import ControllerRegistry
from erp_core.db import close_pool, engine_transaction_for
from erp_core.engine import EngineHandle
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.registries import EngineRegistries
from erp_core.sdk.query import sees_every_row
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.schema import create_entity_table
from pilot_fixture import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

ALPHA, BETA, GAMMA = "t415.Alpha", "t415b.Beta", "t415.Gamma"
ROW, PART, LOOP = "t415.Row", "t415.Part", "t415.Loop"

#: Entity -> (is child, its table fields as (name, target, permlevel)).
SHAPES: dict[str, tuple[bool, tuple[tuple[str, str, int], ...]]] = {
    ALPHA: (False, (("lines", ROW, 0), ("extras", ROW, 1), ("loops", LOOP, 0))),
    BETA: (False, (("lines", ROW, 0),)),
    GAMMA: (False, ()),
    ROW: (True, (("parts", PART, 0),)),
    PART: (True, ()),
    LOOP: (True, (("nested", LOOP, 0),)),
}

READER, SENIOR, ALPHA_ONLY, OUTSIDER = "R415", "S415", "A415", "O415"
#: Everything of Alpha, nothing of Beta.
ALPHA_ALL = "AA415"
#: Role -> {entity: permission levels it reads}.
GRANTS: dict[str, dict[str, tuple[int, ...]]] = {
    READER: dict.fromkeys(SHAPES, (0,)),
    SENIOR: {**dict.fromkeys(SHAPES, (0,)), ALPHA: (0, 1)},
    ALPHA_ONLY: dict.fromkeys((ALPHA, ROW, PART), (0,)),
    ALPHA_ALL: {ALPHA: (0, 1), ROW: (0,), PART: (0,)},
}


def _table(entity: str) -> str:
    return f"t415.{entity.partition('.')[2].lower()}"


async def _drop_shapes(admin: asyncpg.Connection) -> None:
    for table in ("meta.permission", "meta.field"):
        await admin.execute(f"DELETE FROM {table} WHERE entity_key = ANY($1)", list(SHAPES))
    await admin.execute("DELETE FROM meta.patch WHERE target = ANY($1)", list(SHAPES))
    await admin.execute("DELETE FROM meta.entity WHERE key = ANY($1)", list(SHAPES))
    await admin.execute("DROP SCHEMA IF EXISTS t415 CASCADE")


async def _create_shapes(admin: asyncpg.Connection) -> None:
    await admin.execute("CREATE SCHEMA t415")
    for entity, (is_child, tables) in SHAPES.items():
        module, _, name = entity.partition(".")
        own = "qty" if is_child else "title"
        own_type = "int" if is_child else "data"
        parents = tuple(
            _table(key).partition(".")[2]
            for key, (_, held) in SHAPES.items()
            if any(target == entity for _, target, _ in held)
        )
        await create_entity_table(admin, "t415", name.lower(), parent=parents)
        column = "integer NOT NULL DEFAULT 1" if is_child else "text"
        await admin.execute(f"ALTER TABLE {_table(entity)} ADD COLUMN {own} {column}")
        fields: list[dict[str, Any]] = [{"name": own, "type": own_type}]
        fields += [
            {"name": field_name, "type": "table", "target": target, "permlevel": level}
            for field_name, target, level in tables
        ]
        await admin.execute(
            "INSERT INTO meta.entity (key, module, table_name, label, is_child, definition)"
            " VALUES ($1, $2, $3, $4, $5, $6::jsonb)",
            entity,
            module,
            _table(entity),
            name,
            is_child,
            json.dumps({"entity": name, "fields": fields}),
        )
        for item in fields:
            await admin.execute(
                "INSERT INTO meta.field"
                " (entity_key, fieldname, module, fieldtype, label, storage, permlevel)"
                " VALUES ($1, $2, $3, $4, $2, $5, $6)",
                entity,
                item["name"],
                module,
                item["type"],
                "virtual" if item["type"] == "table" else "column",
                item.get("permlevel", 0),
            )
    for role, entities in GRANTS.items():
        for entity, levels in entities.items():
            for level in levels:
                await admin.execute(
                    "INSERT INTO meta.permission (entity_key, role, permlevel, module, can_read)"
                    " VALUES ($1, $2, $3, 't415', TRUE)",
                    entity,
                    role,
                    level,
                )


@dataclass(slots=True)
class Shapes:
    """One tenant's scratch documents, with every row named for the assertions."""

    admin: asyncpg.Connection
    tenant_id: UUID
    user_id: UUID
    ids: dict[str, UUID] = field(default_factory=dict)

    async def add(self, entity: str, name: str, parent: str = "", at: str = "lines") -> None:
        columns: dict[str, Any] = {"tenant_id": self.tenant_id, "name": name}
        if parent:
            columns |= {"parent_id": self.ids[parent], "parent_field": at}
        else:
            columns["title"] = name
        marks = ", ".join(f"${index}" for index in range(1, len(columns) + 1))
        self.ids[name] = await self.admin.fetchval(
            f"INSERT INTO {_table(entity)} ({', '.join(columns)}) VALUES ({marks}) RETURNING id",
            *columns.values(),
        )

    async def rule(self, entity: str, node: dict[str, Any]) -> None:
        await self.admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'record_rule', $3::jsonb)",
            self.tenant_id,
            entity,
            json.dumps({"entity": entity, "roles": [], "apply_to": ["read"], "filter": node}),
        )
        invalidate_all_cached()

    async def share(self, entity: str, name: str) -> None:
        await self.admin.execute(
            "INSERT INTO core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
            " VALUES ($1, $2, $3, $4)",
            self.tenant_id,
            entity,
            self.ids[name],
            self.user_id,
        )

    async def seen(self, entity: str, *roles: str) -> set[str]:
        """Names of the rows ``roles`` can list; reading each by id must agree."""
        app = app_for({"tenant_id": self.tenant_id, "user_id": self.user_id}, roles)
        base = f"/api/v1/resource/{entity}"
        listed = await api_request(app, "GET", base, params={"limit": "200"})
        if listed.status_code == 403:
            names: set[str] = set()
        else:
            assert listed.status_code == 200, listed.text
            names = {item["name"] for item in listed.json()["items"]}
        rows = await self.admin.fetch(
            f"SELECT id, name FROM {_table(entity)} WHERE tenant_id = $1", self.tenant_id
        )
        for row in rows:
            got = await api_request(app, "GET", f"{base}/{row['id']}")
            assert (got.status_code == 200) == (row["name"] in names), (row["name"], got.text)
        return names


@pytest_asyncio.fixture
async def shapes() -> AsyncIterator[Shapes]:
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    await _drop_shapes(admin)
    await _create_shapes(admin)
    await create_identity_user(admin, user_id, f"rows415-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Rows 415', $2)",
        tenant_id,
        f"rows415-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    role_id = await admin.fetchval(
        "INSERT INTO core.role (tenant_id, name) VALUES ($1, $2) RETURNING id", tenant_id, READER
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    invalidate_all_cached()
    made = Shapes(admin, tenant_id, user_id)
    for entity, name in ((ALPHA, "open"), (ALPHA, "closed"), (BETA, "beta")):
        await made.add(entity, name)
        await made.add(ROW, f"{name}.line", name)
        await made.add(PART, f"{name}.line.part", f"{name}.line", "parts")
    await made.add(ROW, "open.extra", "open", "extras")
    await made.add(PART, "open.extra.part", "open.extra", "parts")
    try:
        yield made
    finally:
        await admin.execute("DELETE FROM meta.customization WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM meta.tenant_module WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.doc_share WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.user_module_profile WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.module_profile WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
        await admin.execute("DELETE FROM core.role WHERE tenant_id = $1", tenant_id)
        await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await delete_identity_user(admin, user_id)
        await _drop_shapes(admin)
        invalidate_all_cached()
        await admin.close()
        await close_pool()


async def test_a_shared_child_type_follows_the_parent_of_each_row(shapes: Shapes) -> None:
    assert await shapes.seen(ROW, READER) == {"open.line", "closed.line", "beta.line"}
    # No grant on Beta: its rows are hidden, though the type itself is readable.
    assert await shapes.seen(ROW, ALPHA_ONLY) == {"open.line", "closed.line"}
    # Nor do they show to somebody from whom nothing of Alpha is hidden (the cheaper filter).
    assert await shapes.seen(ROW, ALPHA_ALL) == {"open.line", "open.extra", "closed.line"}
    # A rule of one parent says nothing about the rows of the other.
    await shapes.rule(ALPHA, {"field": "title", "op": "=", "value": "open"})
    assert await shapes.seen(ROW, READER) == {"open.line", "beta.line"}


async def test_rows_in_a_hidden_table_field_are_hidden(shapes: Shapes) -> None:
    assert "open.extra" not in await shapes.seen(ROW, READER)
    assert "open.extra" in await shapes.seen(ROW, SENIOR)
    assert "open.extra.part" not in await shapes.seen(PART, READER)
    assert "open.extra.part" in await shapes.seen(PART, SENIOR)


async def test_a_child_of_a_child_follows_the_document_at_the_root(shapes: Shapes) -> None:
    assert await shapes.seen(PART, READER) == {
        "open.line.part",
        "closed.line.part",
        "beta.line.part",
    }
    assert await shapes.seen(PART, ALPHA_ONLY) == {"open.line.part", "closed.line.part"}
    await shapes.rule(ALPHA, {"field": "title", "op": "=", "value": "open"})
    assert await shapes.seen(PART, READER) == {"open.line.part", "beta.line.part"}


async def test_a_type_nested_in_itself_shows_only_the_first_level(shapes: Shapes) -> None:
    """No fixed depth to follow, so deeper rows stay hidden rather than unchecked."""
    await shapes.add(LOOP, "loop", "open", "loops")
    await shapes.add(LOOP, "loop.nested", "loop", "nested")
    assert await shapes.seen(LOOP, READER) == {"loop"}


async def test_rows_without_a_live_known_parent_are_hidden(shapes: Shapes) -> None:
    await shapes.add(ROW, "stray", "open", "no_such_field")
    await shapes.admin.execute(
        "UPDATE t415.alpha SET deleted_at = now() WHERE id = $1", shapes.ids["closed"]
    )
    assert await shapes.seen(ROW, READER) == {"open.line", "beta.line"}
    assert await shapes.seen(PART, READER) == {"open.line.part", "beta.line.part"}
    # Also for a caller nothing else is hidden from (the cheaper filter).
    assert await shapes.seen(ROW, SENIOR) == {"open.line", "open.extra", "beta.line"}


async def test_a_share_opens_the_visible_rows_of_one_document(shapes: Shapes) -> None:
    assert await shapes.seen(ROW, OUTSIDER) == set()
    await shapes.share(ALPHA, "open")
    # Shares carry permission level 0: the extra row stays closed.
    assert await shapes.seen(ROW, OUTSIDER) == {"open.line"}


async def test_a_blocked_parent_module_hides_its_rows(shapes: Shapes) -> None:
    """The type of the rows is in another module, which stays open."""
    profile = await shapes.admin.fetchval(
        "INSERT INTO core.module_profile (tenant_id, name, blocked_modules)"
        " VALUES ($1, 'No beta', $2) RETURNING id",
        shapes.tenant_id,
        ["t415b"],
    )
    await shapes.admin.execute(
        "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id) VALUES ($1, $2, $3)",
        shapes.tenant_id,
        shapes.user_id,
        profile,
    )
    assert await shapes.seen(ROW, SENIOR) == {"open.line", "open.extra", "closed.line"}
    # Neither does a share open what the profile blocks.
    await shapes.share(BETA, "beta")
    assert "beta.line" not in await shapes.seen(ROW, READER)
    assert await shapes.seen(ROW, OUTSIDER) == set()


async def test_who_may_run_sql_that_cannot_carry_the_filter(shapes: Shapes) -> None:
    """``sees_every_row`` says yes only where no document and no row can be hidden."""

    async def sees(entity: str, role: str) -> bool:
        async with engine_transaction_for(
            user_id=str(shapes.user_id), tenant_id=str(shapes.tenant_id), principal_type="user"
        ) as tx:
            registries = EngineRegistries(controllers=ControllerRegistry(), hooks=HookRegistry())
            engine = EngineHandle(tx, registries, shapes.tenant_id, shapes.user_id, (role,))
            return await sees_every_row(engine, entity)

    assert await sees(ROW, SENIOR)
    assert await sees(ALPHA, READER)
    assert not await sees(ROW, READER)  # The extra rows of Alpha are above their level.
    assert not await sees(ROW, ALPHA_ALL)  # Nothing of Beta.
    # A share opens one document, not the type.
    await shapes.share(ALPHA, "open")
    assert not await sees(ALPHA, OUTSIDER)
    assert not await sees(ROW, OUTSIDER)
    await shapes.rule(ALPHA, {"field": "title", "op": "=", "value": "open"})
    assert not await sees(ALPHA, READER)
    assert not await sees(ROW, SENIOR)


async def test_rules_on_the_child_type_narrow_and_never_open(shapes: Shapes) -> None:
    await shapes.rule(ALPHA, {"field": "title", "op": "=", "value": "open"})
    await shapes.rule(ROW, {"field": "name", "op": "in", "value": ["beta.line"]})
    assert await shapes.seen(ROW, READER) == {"beta.line"}
    # A share of the document stands outside the rules, on the rows as well.
    await shapes.share(ALPHA, "closed")
    assert await shapes.seen(ROW, READER) == {"closed.line", "beta.line"}
    assert "closed.line.part" in await shapes.seen(PART, READER)


async def test_a_table_field_added_by_a_module_patch_counts(shapes: Shapes) -> None:
    await shapes.add(GAMMA, "gamma")
    await shapes.add(ROW, "patched", "gamma", "added")
    assert "patched" not in await shapes.seen(ROW, READER)
    await shapes.admin.execute(
        "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, 't415', 'enabled')",
        shapes.tenant_id,
    )
    await shapes.admin.execute(
        "INSERT INTO meta.patch (module, target, kind, payload)"
        " VALUES ('t415', $1, 'entity_patch', $2::jsonb)",
        GAMMA,
        json.dumps(
            {"target": GAMMA, "add_fields": [{"name": "added", "type": "table", "target": ROW}]}
        ),
    )
    invalidate_all_cached()
    assert "patched" in await shapes.seen(ROW, READER)
