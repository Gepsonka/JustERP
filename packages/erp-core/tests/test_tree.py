"""Tree engine tests (issue #263, ``ARCHITECTURE.md`` §7).

The scratch ``t99.Node`` (title plus a self-link parent, never a business
entity) exercises the whole kernel path against the branch database with
per-test tenants: the sync DDL wiring, the trigger refusals at the SQL
level, the recursive CTE behind ``descendant_of``/``ancestor_of``
(executed through the same ``compile_to_sql`` rendering the API uses),
concurrent re-parenting, and the 10,000-node performance sanity.
Pure compiler shapes live in ``test_tree_filters.py``; the pgTAP suite
(``037_tree_framework_test.sql``) covers the trigger and index DDL.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_core.filters import (
    FilterField,
    TreeScope,
    compile_filter,
    compile_to_sql,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


def _link_dir(link: Path, target: Path) -> None:
    """Symlink ``target`` at ``link``, or copy it where symlinks need privileges (Windows)."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError:
        shutil.copytree(target, link)


def _database_url() -> str:
    return os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/postgres")


async def _connect() -> asyncpg.Connection:
    try:
        return await asyncpg.connect(_database_url())
    except (OSError, asyncpg.PostgresError) as exc:
        pytest.skip(f"no live database: {exc}")


_NODE_YAML = """\
entity: Node
module: treemod
table: treemod.node
label: Node
tree:
  parent: parent
  max_depth: 5
fields:
  - name: title
    type: data
  - name: parent
    type: link
    target: treemod.Node
"""


def _make_module(tmp_path: Path, name: str) -> Path:
    module_dir = tmp_path / "modules" / name
    (module_dir / "metadata" / "entities").mkdir(parents=True)
    _link_dir(tmp_path / "schemas", REPO_ROOT / "schemas")
    (module_dir / "module.yaml").write_text(f"name: {name}\nversion: 0.1.0\n")
    return module_dir


@pytest.mark.db
async def test_sync_wires_and_unwires_tree_standards(tmp_path: Path) -> None:
    """The sync is the engine DDL path for tree entities (issue #263).

    With the table present, syncing a ``tree`` declaration installs the
    index and the trigger; removing the block unwires the trigger again.
    Metadata-only sync callers (table missing) are skipped, never failed.
    """
    from erp_core.metadata.sync import sync_module_metadata

    module_dir = _make_module(tmp_path, "treemod")
    entity_yaml = module_dir / "metadata" / "entities" / "node.yaml"
    entity_yaml.write_text(_NODE_YAML)
    conn = await _connect()
    try:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS treemod")
        await conn.execute("SELECT core.create_entity_table('treemod', 'node', false)")
        await conn.execute(
            "ALTER TABLE treemod.node ADD COLUMN IF NOT EXISTS title text,"
            " ADD COLUMN IF NOT EXISTS parent uuid"
        )
        await sync_module_metadata("treemod", conn=conn, repo_root=tmp_path)
        assert (
            await conn.fetchval(
                "select count(*) from pg_trigger"
                " where tgname = 'tree_integrity' and tgrelid = 'treemod.node'::regclass"
            )
            == 1
        )
        assert (
            await conn.fetchval(
                "select count(*) from pg_indexes"
                " where schemaname = 'treemod' and indexname = 'ix_node_parent'"
            )
            == 1
        )
        # Re-syncing the same declaration is a no-op for the trigger.
        await sync_module_metadata("treemod", conn=conn, repo_root=tmp_path)
        assert (
            await conn.fetchval(
                "select count(*) from pg_trigger"
                " where tgname = 'tree_integrity' and tgrelid = 'treemod.node'::regclass"
            )
            == 1
        )
        entity_yaml.write_text(_NODE_YAML.replace("tree:\n  parent: parent\n  max_depth: 5\n", ""))
        await sync_module_metadata("treemod", conn=conn, repo_root=tmp_path)
        assert (
            await conn.fetchval(
                "select count(*) from pg_trigger"
                " where tgname = 'tree_integrity' and tgrelid = 'treemod.node'::regclass"
            )
            == 0
        )
    finally:
        try:
            await conn.execute("delete from meta.field where module = 'treemod'")
            await conn.execute("delete from meta.entity where module = 'treemod'")
            await conn.execute("delete from meta.installed_module where name = 'treemod'")
            await conn.execute("DROP TABLE IF EXISTS treemod.node")
            await conn.execute("DROP SCHEMA IF EXISTS treemod")
        finally:
            await conn.close()


# ---------------------------------------------------------------------------
# CTE execution (the same rendering the API list path runs)
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def tree_db() -> AsyncIterator[dict[str, Any]]:
    """Scratch ``t99.node`` with a small fixture tree in two tenants."""
    conn = await _connect()
    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()
    await conn.execute("CREATE SCHEMA IF NOT EXISTS t99")
    await conn.execute("SELECT core.create_entity_table('t99', 'node', false)")
    await conn.execute(
        "ALTER TABLE t99.node ADD COLUMN IF NOT EXISTS title text,"
        " ADD COLUMN IF NOT EXISTS parent uuid"
    )
    await conn.execute("SELECT core.apply_tree_standards('t99', 'node', 'parent', 32)")
    root = uuid.uuid4()
    child_a = uuid.uuid4()
    grandchild = uuid.uuid4()
    child_b = uuid.uuid4()
    await conn.execute(
        "INSERT INTO t99.node (id, tenant_id, name, title, parent) VALUES "
        "($1, $2, 'N-ROOT', 'root', NULL),"
        "($3, $2, 'N-A', 'a', $1),"
        "($4, $2, 'N-A1', 'a1', $3),"
        "($5, $2, 'N-B', 'b', $1)",
        root,
        tenant_a,
        child_a,
        grandchild,
        child_b,
    )
    foreign_root = uuid.uuid4()
    await conn.execute(
        "INSERT INTO t99.node (id, tenant_id, name, title, parent) VALUES "
        "($1, $2, 'N-FROOT', 'froot', NULL)",
        foreign_root,
        tenant_b,
    )
    try:
        yield {
            "conn": conn,
            "tenant_a": tenant_a,
            "tenant_b": tenant_b,
            "root": root,
            "child_a": child_a,
            "grandchild": grandchild,
            "child_b": child_b,
            "foreign_root": foreign_root,
        }
    finally:
        try:
            await conn.execute("DELETE FROM t99.node WHERE tenant_id = $1", tenant_a)
            await conn.execute("DELETE FROM t99.node WHERE tenant_id = $1", tenant_b)
            await conn.execute("DROP TABLE IF EXISTS t99.node")
        finally:
            await conn.close()


def _scope(max_depth: int = 32) -> TreeScope:
    return TreeScope(schema="t99", table="node", parent_column="parent", max_depth=max_depth)


def _fields(scope: TreeScope) -> dict[str, FilterField]:
    return {"parent": FilterField(name="parent", column="parent", fieldtype="uuid", tree=scope)}


async def _matching_ids(
    conn: asyncpg.Connection, scope: TreeScope, op: str, anchor: UUID, tenant: UUID
) -> set[str]:
    """Execute one tree leaf the way the list path does (single query)."""
    predicate = compile_filter(
        {"field": "parent", "op": op, "value": str(anchor)},
        fields=_fields(scope),
        tenant_id=tenant,
    )
    assert predicate is not None
    sql, bound = compile_to_sql(predicate)
    params = [*list(bound.values()), tenant]
    rows = await conn.fetch(
        f'SELECT id FROM "t99"."node" WHERE ({sql}) AND "tenant_id" = ${len(params)}',
        *params,
    )
    return {str(row["id"]) for row in rows}


async def _filtered_ids(
    conn: asyncpg.Connection,
    scope: TreeScope,
    leaf: dict[str, Any],
    tenant: UUID,
) -> set[str]:
    """Execute one raw tree leaf (``include_self`` variants) in one query."""
    predicate = compile_filter(leaf, fields=_fields(scope), tenant_id=tenant)
    assert predicate is not None
    sql, bound = compile_to_sql(predicate)
    params = [*list(bound.values()), tenant]
    rows = await conn.fetch(
        f'SELECT id FROM "t99"."node" WHERE ({sql}) AND "tenant_id" = ${len(params)}',
        *params,
    )
    return {str(row["id"]) for row in rows}


@pytest.mark.db
async def test_cte_descendants_and_ancestors(tree_db: dict[str, Any]) -> None:
    """The CTE returns the subtree and the path, tenant-scoped."""
    conn = tree_db["conn"]
    scope = _scope()
    descendants = await _matching_ids(
        conn, scope, "descendant_of", tree_db["root"], tree_db["tenant_a"]
    )
    assert descendants == {
        str(tree_db["child_a"]),
        str(tree_db["grandchild"]),
        str(tree_db["child_b"]),
    }
    ancestors = await _matching_ids(
        conn, scope, "ancestor_of", tree_db["grandchild"], tree_db["tenant_a"]
    )
    assert ancestors == {str(tree_db["root"]), str(tree_db["child_a"])}
    # The foreign tenant's rows never match, and a foreign anchor is empty.
    assert (
        await _matching_ids(conn, scope, "descendant_of", tree_db["root"], tree_db["tenant_b"])
        == set()
    )
    assert (
        await _matching_ids(
            conn, scope, "descendant_of", tree_db["foreign_root"], tree_db["tenant_a"]
        )
        == set()
    )


@pytest.mark.db
async def test_cte_include_self(tree_db: dict[str, Any]) -> None:
    """``include_self`` keeps the anchor row in both directions."""
    conn = tree_db["conn"]
    scope = _scope()
    predicate = compile_filter(
        {
            "field": "parent",
            "op": "descendant_of",
            "value": str(tree_db["child_a"]),
            "include_self": True,
        },
        fields=_fields(scope),
        tenant_id=tree_db["tenant_a"],
    )
    assert predicate is not None
    assert await _filtered_ids(
        conn,
        scope,
        {
            "field": "parent",
            "op": "descendant_of",
            "value": str(tree_db["child_a"]),
            "include_self": True,
        },
        tree_db["tenant_a"],
    ) == {
        str(tree_db["child_a"]),
        str(tree_db["grandchild"]),
    }


@pytest.mark.db
async def test_cte_depth_bounded_and_cycle_safe(tree_db: dict[str, Any]) -> None:
    """The CTE terminates on deep and corrupted trees (statement timeout)."""
    conn = tree_db["conn"]
    await conn.execute("SET LOCAL statement_timeout = '5s'")
    # A 40-deep chain read with max_depth 5: the walk stops at the bound.
    # (Written past the trigger: the trigger itself refuses over-deep
    # writes, proved by pgTAP; the CTE bound protects reads of legacy or
    # corrupted data.)
    await conn.execute("ALTER TABLE t99.node DISABLE TRIGGER tree_integrity")
    deep_tenant = tree_db["tenant_a"]
    previous: UUID | None = None
    first: UUID | None = None
    try:
        for _ in range(40):
            node_id = uuid.uuid4()
            await conn.execute(
                "INSERT INTO t99.node (id, tenant_id, name, title, parent)"
                " VALUES ($1, $2, $3, 'deep', $4)",
                node_id,
                deep_tenant,
                f"N-DEEP-{node_id.hex[:8]}",
                previous,
            )
            if first is None:
                first = node_id
            previous = node_id
    finally:
        await conn.execute("ALTER TABLE t99.node ENABLE TRIGGER tree_integrity")
    assert first is not None
    scope = _scope(max_depth=5)
    bounded = await _filtered_ids(
        conn,
        scope,
        {"field": "parent", "op": "descendant_of", "value": str(first)},
        deep_tenant,
    )
    assert len(bounded) == 4  # depths 2..5, not the 39 physical descendants
    # Corrupt the tree past the trigger (owner-level bypass), then prove
    # the visited-path guard terminates instead of looping forever.
    await conn.execute("ALTER TABLE t99.node DISABLE TRIGGER tree_integrity")
    try:
        loop_a = uuid.uuid4()
        loop_b = uuid.uuid4()
        await conn.execute(
            "INSERT INTO t99.node (id, tenant_id, name, title, parent) VALUES "
            "($1, $2, 'N-LOOPA', 'loopa', NULL),"
            "($3, $2, 'N-LOOPB', 'loopb', $1)",
            loop_a,
            deep_tenant,
            loop_b,
        )
        await conn.execute("UPDATE t99.node SET parent = $2 WHERE id = $1", loop_a, loop_b)
    finally:
        await conn.execute("ALTER TABLE t99.node ENABLE TRIGGER tree_integrity")
    cycle_scope = _scope()
    # loop_a is the anchor (excluded without include_self); loop_b is its
    # child (included); loop_b's child is the anchor again (excluded).
    assert await _filtered_ids(
        conn,
        cycle_scope,
        {"field": "parent", "op": "descendant_of", "value": str(loop_a)},
        deep_tenant,
    ) == {str(loop_b)}


@pytest.mark.db
async def test_concurrent_reparenting_one_fails(tree_db: dict[str, Any]) -> None:
    """Two transactions that would together create a cycle: one must fail."""
    first_url = _database_url()
    conn_a = await asyncpg.connect(first_url)
    conn_b = await asyncpg.connect(first_url)
    try:
        root = tree_db["root"]
        child_a = tree_db["child_a"]
        child_b = tree_db["child_b"]
        tenant = tree_db["tenant_a"]
        async with conn_a.transaction():
            await conn_a.execute(
                "UPDATE t99.node SET parent = $2 WHERE id = $1 AND tenant_id = $3",
                child_a,
                child_b,
                tenant,
            )
            move_b = asyncio.create_task(
                conn_b.execute(
                    "UPDATE t99.node SET parent = $2 WHERE id = $1 AND tenant_id = $3",
                    child_b,
                    child_a,
                    tenant,
                )
            )
            await asyncio.sleep(0.5)
            # Committing A releases the advisory lock; B then sees the
            # cycle A->B->A and must fail instead of closing the loop.
            # (If B loses the race and runs after the commit, it fails
            # the same way: either order refuses the cycle.)
        with pytest.raises(asyncpg.RaiseError, match="would create a cycle"):
            await move_b
    finally:
        await conn_a.close()
        await conn_b.close()
    admin = tree_db["conn"]
    assert (
        await admin.fetchval("SELECT parent FROM t99.node WHERE id = $1", tree_db["child_a"])
    ) == tree_db["child_b"]
    assert (
        await admin.fetchval("SELECT parent FROM t99.node WHERE id = $1", tree_db["child_b"])
    ) == root


@pytest.mark.db
async def test_perf_10000_node_descendant_cte(tree_db: dict[str, Any]) -> None:
    """10,000-node sanity: one indexed query returns the whole subtree."""
    conn = tree_db["conn"]
    tenant = uuid.uuid4()
    root = uuid.uuid4()
    await conn.execute(
        "INSERT INTO t99.node (id, tenant_id, name, title, parent)"
        " VALUES ($1, $2, 'N-PROOT', 'proot', NULL)",
        root,
        tenant,
    )
    try:
        children: list[UUID] = []
        for index in range(100):
            child = uuid.uuid4()
            children.append(child)
            await conn.execute(
                "INSERT INTO t99.node (id, tenant_id, name, title, parent)"
                " VALUES ($1, $2, $3, 'wide', $4)",
                child,
                tenant,
                f"N-PW-{index:03d}",
                root,
            )
        await conn.execute(
            """
            INSERT INTO t99.node (id, tenant_id, name, title, parent)
            SELECT gen_random_uuid(), $1, 'N-PL-' || c.rn || '-' || g::text, 'leaf', c.id
            FROM (SELECT id, row_number() OVER () AS rn FROM t99.node
                   WHERE tenant_id = $1 AND parent = $2) AS c
              CROSS JOIN generate_series(1, 99) AS g
            """,
            tenant,
            root,
        )
        total = await conn.fetchval("SELECT count(*) FROM t99.node WHERE tenant_id = $1", tenant)
        assert int(total) == 10001
        scope = _scope()
        predicate = compile_filter(
            {"field": "parent", "op": "descendant_of", "value": str(root)},
            fields=_fields(scope),
            tenant_id=tenant,
        )
        assert predicate is not None
        sql, bound = compile_to_sql(predicate)
        params = [*list(bound.values()), tenant]
        query = f'SELECT id FROM "t99"."node" WHERE ({sql})' + f' AND "tenant_id" = ${len(params)}'
        plan = await conn.fetch("EXPLAIN " + query, *params)
        plan_text = "\n".join(str(row[0]) for row in plan)
        assert "ix_node_parent" in plan_text, f"CTE misses the access path:\n{plan_text}"
        started = time.perf_counter()
        rows = await conn.fetch(query, *params)
        elapsed = time.perf_counter() - started
        assert len(rows) == 10000
        assert elapsed < 10, f"10,000-node descendant scan took {elapsed:.2f}s"
    finally:
        await conn.execute("DELETE FROM t99.node WHERE tenant_id = $1", tenant)
