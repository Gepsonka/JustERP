"""The tenant-scope analysis behind the runtime and CI guards (issue #343)."""

from __future__ import annotations

import os
from uuid import UUID, uuid4

import asyncpg
import pytest
from erp_core.data import (
    GLOBAL_TABLES,
    MEMBER_TABLES,
    TenantConnection,
    TenantScopeError,
    analyze,
    check_tenant_scope,
)

CASES: list[tuple[str, bool]] = [
    (
        (
            "SELECT a.x FROM sales.order a"
            " JOIN crm.party p ON p.tenant_id = a.tenant_id AND p.id=a.party"
            " WHERE a.tenant_id = $1::uuid"
        ),
        True,
    ),
    (
        "SELECT a.x FROM sales.order a JOIN crm.party p ON p.id=a.party WHERE a.tenant_id = $1",
        False,
    ),
    ("SELECT * FROM sales.order WHERE id = $1", False),
    ("SELECT * FROM sales.order WHERE tenant_id = $2 AND id = $1", True),
    ("SELECT * FROM sales.order WHERE tenant_id = $2 OR id = $1", False),
    (
        (
            "INSERT INTO core.role (tenant_id, name) VALUES ($1, $2)"
            " ON CONFLICT (tenant_id, name) DO NOTHING"
        ),
        True,
    ),
    ("INSERT INTO core.role (name) VALUES ($2)", False),
    ("INSERT INTO s.t (tenant_id, a) VALUES ($1,$2),($1,$3)", True),
    ("INSERT INTO s.t (tenant_id, a) SELECT $1, b FROM s.u WHERE tenant_id=$1", True),
    ("INSERT INTO s.t (tenant_id, a) SELECT u.tenant_id, b FROM s.u u WHERE u.tenant_id=$1", True),
    ("INSERT INTO s.t (tenant_id, a) SELECT u.tenant_id, b FROM s.u u", False),
    ("UPDATE s.t SET a = 1 WHERE tenant_id = $1 AND id = $2", True),
    ("UPDATE s.t SET a = 1 WHERE id = $2", False),
    ("DELETE FROM s.t WHERE id = ANY($1)", False),
    ("DELETE FROM s.t WHERE tenant_id = $3 AND id = ANY($1)", True),
    (
        (
            "SELECT * FROM s.t t WHERE t.tenant_id=$1"
            " AND EXISTS (SELECT 1 FROM s.u u WHERE u.tenant_id = t.tenant_id AND u.x = t.id)"
        ),
        True,
    ),
    (
        (
            "SELECT * FROM s.t t"
            " WHERE t.tenant_id=$1 AND EXISTS (SELECT 1 FROM s.u u WHERE u.x = t.id)"
        ),
        False,
    ),
    ("WITH x AS (SELECT * FROM s.t WHERE tenant_id=$1) SELECT * FROM x", True),
    ('SELECT * FROM core."user" WHERE id = $1', True),
    ("SELECT * FROM core.tenant WHERE id = $1", True),
    ("SELECT * FROM core.tenant", False),
    ("SELECT * FROM core.managed_index WHERE (tenant_id = $1 OR tenant_id IS NULL)", True),
    ("SELECT 1 FROM s.a a JOIN s.b b USING (tenant_id, id) WHERE a.tenant_id=$1", True),
    ("SELECT * FROM __fx0__ WHERE tenant_id = $1", True),
    ("SELECT * FROM __fx0__ WHERE __fx1__", False),
    ("SELECT count(*) FROM s.t WHERE tenant_id = $1 UNION ALL SELECT count(*) FROM s.u", False),
    ("SELECT x FROM s.t WHERE tenant_id = $1 AND d ? 'k' FOR UPDATE SKIP LOCKED", True),
    ("SELECT set_config('app.user_id', $1, true)", True),
    ("TRUNCATE s.t", False),
    ("SELECT * FROM unnest($1::uuid[]) AS u(id)", True),
    ('SELECT id, display_name FROM core."user" WHERE id = ANY($1::uuid[])', False),
    (
        (
            'SELECT u.display_name FROM core.user_role ur JOIN core."user" u ON u.id = ur.user_id'
            " WHERE ur.tenant_id = $1"
        ),
        True,
    ),
    (
        (
            'SELECT u.display_name FROM core."user" u WHERE EXISTS'
            " (SELECT 1 FROM core.user_role ur"
            " WHERE ur.tenant_id = $1 AND ur.user_id = u.id)"
        ),
        True,
    ),
    ('SELECT u.display_name FROM core."user" u', False),
    ('UPDATE core."user" SET active_tenant_id = $1 WHERE id = $2', True),
]


@pytest.mark.parametrize(("sql", "scoped"), CASES)
def test_analysis_proves_or_refuses_tenant_scope(sql: str, scoped: bool) -> None:
    result = analyze(sql)
    assert result.ok is scoped, result.violations


def test_tenant_params_are_the_anchoring_placeholders() -> None:
    result = analyze("SELECT * FROM sales.order WHERE tenant_id = $2 AND id = $1")
    assert result.tenant_params == frozenset({2})


def test_directory_lookup_by_id_binds_no_tenant_param() -> None:
    result = analyze('UPDATE core."user" SET active_tenant_id = $1 WHERE id = $2')
    assert result.ok
    assert result.tenant_params == frozenset()


def test_check_refuses_a_predicate_bound_to_another_tenant() -> None:
    tenant, other = uuid4(), uuid4()
    sql = "SELECT * FROM crm.customer WHERE tenant_id = $1"
    check_tenant_scope(sql, [tenant], tenant)
    check_tenant_scope(sql, [str(tenant)], tenant)
    with pytest.raises(TenantScopeError, match="not the scoped tenant"):
        check_tenant_scope(sql, [other], tenant)
    with pytest.raises(TenantScopeError, match="no bound value"):
        check_tenant_scope(sql, [], tenant)


def test_check_refuses_an_unscoped_statement() -> None:
    with pytest.raises(TenantScopeError, match="no tenant predicate"):
        check_tenant_scope("DELETE FROM crm.customer WHERE id = $1", [uuid4()], uuid4())


def test_unparseable_sql_on_a_tenant_table_is_refused() -> None:
    result = analyze("SELECT FROM crm.customer WHERE (")
    assert not result.ok


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []

    async def fetch(self, query: str, *args: object) -> list[object]:
        self.calls.append((query, args))
        return []

    async def executemany(self, query: str, rows: list[tuple[object, ...]]) -> None:
        self.calls.append((query, tuple(rows)))


async def test_tenant_connection_enforces_when_the_guard_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = UUID(int=1)
    raw = _Recorder()
    connection = TenantConnection(raw, tenant)
    monkeypatch.setenv("ERP_TENANT_SQL_GUARD", "enforce")
    await connection.fetch("SELECT * FROM crm.customer WHERE tenant_id = $1", tenant)
    with pytest.raises(TenantScopeError):
        await connection.fetch("SELECT * FROM crm.customer")
    with pytest.raises(TenantScopeError):
        await connection.executemany(
            "INSERT INTO crm.customer (tenant_id, name) VALUES ($1, $2)",
            [(tenant, "a"), (UUID(int=2), "b")],
        )
    assert len(raw.calls) == 1
    monkeypatch.setenv("ERP_TENANT_SQL_GUARD", "off")
    await connection.fetch("SELECT * FROM crm.customer")
    assert len(raw.calls) == 2


def test_global_tables_are_schema_qualified() -> None:
    assert all("." in name for name in GLOBAL_TABLES)


ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")


@pytest.mark.db
async def test_global_tables_match_the_catalogue() -> None:
    """Every relation without ``tenant_id`` is declared global (or a directory).

    The guard treats any other relation as a tenant table; this keeps the
    declared list honest in both directions after every migration.
    """
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        rows = await connection.fetch(
            "SELECT n.nspname || '.' || c.relname AS name"
            " FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
            " WHERE c.relkind IN ('r', 'p', 'v', 'm') AND NOT c.relispartition"
            " AND n.nspname NOT IN ('pg_catalog', 'information_schema',"
            " 'queue', 'pg_toast', 'extensions')"
            " AND n.nspname NOT LIKE 'pg\\_%'"
            " AND NOT EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid"
            " AND a.attname = 'tenant_id' AND NOT a.attisdropped)"
        )
    finally:
        await connection.close()
    catalogue = {str(row["name"]) for row in rows} - {"core.tenant"}
    declared = set(GLOBAL_TABLES) | set(MEMBER_TABLES)
    assert catalogue == declared, (
        f"undeclared global relations: {sorted(catalogue - declared)}; "
        f"declared but not global: {sorted(declared - catalogue)}"
    )
