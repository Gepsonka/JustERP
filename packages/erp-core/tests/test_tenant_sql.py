"""The tenant-scope analysis behind the runtime and CI guards (issue #343)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import UUID, uuid4

import asyncpg
import pytest
from erp_core.data import (
    GLOBAL_TABLES,
    MEMBER_TABLES,
    NULLABLE_TENANT_TABLES,
    TenantConnection,
    TenantScopeError,
    analyze,
    check_tenant_scope,
    guard_mode,
    register_tenant_function,
    tenant_sql,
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
    # A cast of a custom value, bare and under the tenant (issue #474).
    ("SELECT 1 FROM s.t WHERE tenant_id = $1 AND (custom ->> 'tier')::int = 3", False),
    ("SELECT 1 FROM s.t WHERE tenant_id = $1 AND CAST(custom #>> '{tier}' AS numeric) = 3", False),
    ("SELECT sum((custom -> 'tier')::numeric) FROM s.t WHERE tenant_id = $1", False),
    (
        (
            "SELECT 1 FROM s.t WHERE tenant_id = $1"
            " AND CASE WHEN tenant_id = $1 THEN (custom ->> 'tier')::int END = 3"
        ),
        True,
    ),
    (
        (
            "SELECT 1 FROM s.t WHERE tenant_id = $1"
            " AND CASE WHEN custom ? 'tier' THEN (custom ->> 'tier')::int END = 3"
        ),
        False,
    ),
    (
        (
            "SELECT 1 FROM s.t WHERE tenant_id = $1"
            " AND CASE WHEN tenant_id = $1 THEN 1 ELSE (custom ->> 'tier')::int END = 3"
        ),
        False,
    ),
    (
        (
            "SELECT 1 FROM s.t a JOIN s.u b ON b.tenant_id = a.tenant_id WHERE a.tenant_id = $1"
            " AND CASE WHEN a.tenant_id = $1 THEN (b.custom ->> 'tier')::int END = 3"
        ),
        False,
    ),
    ("SELECT 1 FROM s.t WHERE tenant_id = $1 AND (custom ->> 'tier')::text = 'gold'", True),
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


#: Shapes the analysis must REFUSE (issue #343 review): each would let a
#: statement reach another tenant's rows if it were accepted.
REFUSED: dict[str, str] = {
    # Outer joins: ON anchors only the nullable side, nothing of a FULL join.
    "left join anchors the preserved side": (
        "SELECT a.* FROM sales.sales_order a"
        " LEFT JOIN crm.customer b ON a.tenant_id = $1 AND b.tenant_id = $1"
    ),
    "left join edge without WHERE": (
        "SELECT o.* FROM sales.sales_order o LEFT JOIN crm.customer c"
        " ON c.id = o.customer AND c.tenant_id = o.tenant_id AND c.tenant_id = $1"
    ),
    "right join anchors the preserved side": (
        "SELECT * FROM sales.sales_order a RIGHT JOIN crm.customer b"
        " ON a.tenant_id = $1 AND b.tenant_id = a.tenant_id"
    ),
    "full join": (
        "SELECT * FROM sales.sales_order a FULL JOIN crm.customer b"
        " ON a.tenant_id = $1 AND b.tenant_id = $1"
    ),
    "left join using anchors preserved from nullable": (
        "SELECT * FROM sales.sales_order a LEFT JOIN crm.customer b USING (tenant_id)"
        " WHERE b.tenant_id = $1"
    ),
    "directory anchored from a nullable membership": (
        'SELECT u.* FROM core."user" u LEFT JOIN core.user_role m'
        " ON u.id = m.user_id AND m.tenant_id = $1"
    ),
    "is null branch on an outer-joined table": (
        "SELECT a.* FROM sales.sales_order a LEFT JOIN core.managed_index b"
        " ON b.id = a.index_id WHERE a.tenant_id = $1"
        " AND (b.tenant_id = $1 OR b.tenant_id IS NULL)"
    ),
    "is null branch on a NOT NULL tenant column": (
        "SELECT * FROM crm.customer WHERE (tenant_id = $1 OR tenant_id IS NULL)"
    ),
    # Correlated subqueries anchor an outer source only from a positive
    # EXISTS / IN that is a top-level conjunct of the outer WHERE.
    "not exists": (
        "SELECT * FROM sales.sales_order a WHERE NOT EXISTS"
        " (SELECT 1 FROM crm.customer b WHERE b.tenant_id = $1 AND a.tenant_id = $1)"
    ),
    "not in": (
        "DELETE FROM sales.sales_order a WHERE a.id NOT IN"
        " (SELECT id FROM crm.customer b WHERE b.tenant_id = $1 AND a.tenant_id = $1)"
    ),
    "or exists": (
        "SELECT * FROM sales.sales_order a WHERE a.id = $2 OR EXISTS"
        " (SELECT 1 FROM crm.customer b WHERE b.tenant_id = $1 AND a.tenant_id = $1)"
    ),
    "case when exists": (
        "SELECT * FROM sales.sales_order a WHERE CASE WHEN EXISTS"
        " (SELECT 1 WHERE a.tenant_id = $1) THEN true ELSE true END"
    ),
    "scalar subquery in the select list": (
        "SELECT a.id, (SELECT count(*) FROM crm.customer b WHERE b.tenant_id = a.tenant_id"
        " AND a.tenant_id = $1) FROM sales.sales_order a"
    ),
    "subquery in SET": (
        "UPDATE sales.sales_order a SET status = (SELECT 'x' WHERE a.tenant_id = $1)"
    ),
    "left join lateral": (
        "SELECT a.* FROM sales.sales_order a LEFT JOIN LATERAL (SELECT 1 FROM crm.customer b"
        " WHERE b.tenant_id = a.tenant_id AND a.tenant_id = $1) l ON true"
    ),
    "unqualified outer column from a NOT EXISTS": (
        "SELECT * FROM sales.sales_order a WHERE NOT EXISTS (SELECT 1 WHERE tenant_id = $1)"
    ),
    # Cross-tenant writes.
    "ON CONFLICT DO UPDATE without the tenant in the target": (
        "INSERT INTO sales.sales_order (tenant_id, id, status) VALUES ($1, $2, $3)"
        " ON CONFLICT (id) DO UPDATE SET status = excluded.status"
    ),
    "ON CONFLICT ON CONSTRAINT DO UPDATE": (
        "INSERT INTO sales.sales_order (tenant_id, id, status) VALUES ($1, $2, $3)"
        " ON CONFLICT ON CONSTRAINT uq_x DO UPDATE SET status = excluded.status"
    ),
    "ON CONFLICT DO UPDATE moving the row to another tenant": (
        "INSERT INTO sales.sales_order (tenant_id, id) VALUES ($1, $2)"
        " ON CONFLICT (tenant_id, id) DO UPDATE SET tenant_id = excluded.tenant_id"
    ),
    "ON CONFLICT DO UPDATE with an unscoped subquery": (
        "INSERT INTO sales.sales_order (tenant_id, id, total) VALUES ($1, $2, 0)"
        " ON CONFLICT (tenant_id, id) DO UPDATE SET total = (SELECT max(total) FROM crm.customer)"
    ),
    "UPDATE SET tenant_id from a column": (
        "UPDATE sales.sales_order SET tenant_id = customer WHERE tenant_id = $1"
    ),
    # Statements that cannot be analysed.
    "DO block": "DO $$ BEGIN DELETE FROM sales.sales_order; END $$",
    "PREPARE": "PREPARE p AS DELETE FROM sales.sales_order",
    "EXECUTE": "EXECUTE p",
    "EXPLAIN ANALYZE": "EXPLAIN ANALYZE DELETE FROM sales.sales_order",
    "LOCK TABLE": "LOCK TABLE sales.sales_order",
    "multiple statements": (
        "SELECT 1 FROM crm.customer WHERE tenant_id = $1;"
        " SELECT 1 FROM crm.customer WHERE tenant_id = $1"
    ),
    "select into": "SELECT * INTO TEMP x FROM sales.sales_order WHERE tenant_id = $1",
    "unknown table function": "SELECT * FROM sales.sales_order_fn()",
    "tenant function fed from a column": (
        "SELECT quality.member_directory(t.id, $1) FROM core.tenant t WHERE t.id = $1"
    ),
    # Unpinned shapes (tests review).
    "UPDATE ... FROM": (
        "UPDATE sales.sales_order a SET status = 'x' FROM crm.customer c WHERE a.tenant_id = $1"
    ),
    "DELETE ... USING": (
        "DELETE FROM sales.sales_order a USING crm.customer c WHERE a.tenant_id = $1"
    ),
    "unscoped CTE": ("WITH x AS (SELECT * FROM crm.customer) SELECT * FROM x"),
    "UNION inside a subquery": (
        "SELECT * FROM (SELECT id FROM sales.sales_order WHERE tenant_id = $1"
        " UNION SELECT id FROM crm.customer) s"
    ),
    "not equal": "SELECT * FROM crm.customer WHERE tenant_id <> $1",
    "negated equality": "SELECT * FROM crm.customer WHERE NOT (tenant_id = $1)",
    "nested OR": "SELECT * FROM crm.customer WHERE (tenant_id = $1 OR (id = $2 OR id = $3))",
    # Round 3: parenthesized joins are flattened, never skipped.
    "parenthesized join in FROM": (
        "SELECT * FROM (crm.customer b JOIN sales.sales_order_line c ON true) WHERE true"
    ),
    "parenthesized cross join under an anchored join": (
        "SELECT b.* FROM sales.sales_order a"
        " JOIN (crm.customer b CROSS JOIN sales.sales_order_line c) ON a.tenant_id = $1"
    ),
    "parenthesized join in DELETE USING": (
        "DELETE FROM sales.sales_order a"
        " USING (crm.customer b JOIN sales.sales_order_line c ON true) WHERE a.tenant_id = $1"
    ),
    "parenthesized join in UPDATE FROM": (
        "UPDATE sales.sales_order a SET status = 'x'"
        " FROM (crm.customer b JOIN sales.sales_order_line c ON true) WHERE a.tenant_id = $1"
    ),
    "left join inside a parenthesized group anchors its preserved side": (
        "SELECT * FROM sales.sales_order a JOIN (crm.customer b LEFT JOIN"
        " sales.sales_order_line c ON b.tenant_id = $1 AND c.tenant_id = $1) ON a.tenant_id = $1"
    ),
    # Aggregating subqueries return a row even when their WHERE matches none.
    "EXISTS over count(*)": (
        "SELECT * FROM sales.sales_order a WHERE EXISTS (SELECT count(*) WHERE a.tenant_id = $1)"
    ),
    "EXISTS with HAVING": (
        "SELECT * FROM sales.sales_order a WHERE EXISTS"
        " (SELECT 1 WHERE a.tenant_id = $1 HAVING true)"
    ),
    "EXISTS with GROUP BY ()": (
        "SELECT * FROM sales.sales_order a WHERE EXISTS"
        " (SELECT 1 WHERE a.tenant_id = $1 GROUP BY ())"
    ),
    "IN over an aggregate": (
        "SELECT * FROM sales.sales_order a WHERE a.id IN (SELECT coalesce(max(b.id), a.id)"
        " FROM crm.customer b WHERE b.tenant_id = $1 AND a.tenant_id = $1)"
    ),
    # Multi-column SET.
    "tuple SET with a literal tenant": (
        "UPDATE sales.sales_order SET (tenant_id, status) = (customer, 'x') WHERE tenant_id = $1"
    ),
    "tuple SET from ROW": (
        "UPDATE sales.sales_order SET (tenant_id, status) = ROW(customer, 'x') WHERE tenant_id = $1"
    ),
    "tuple SET from a subquery": (
        "UPDATE sales.sales_order SET (tenant_id, status) = (SELECT $2::uuid, 1)"
        " WHERE tenant_id = $1"
    ),
    "ON CONFLICT tuple SET from EXCLUDED": (
        "INSERT INTO sales.sales_order (tenant_id, id) VALUES ($1, $2)"
        " ON CONFLICT (tenant_id, id) DO UPDATE SET (tenant_id, status) = (excluded.tenant_id, 1)"
    ),
    # Functions, in every position.
    "unregistered function in the select list": "SELECT core.my_pending_invitations($1)",
    "unregistered function in LATERAL": (
        "SELECT * FROM (SELECT 1) x CROSS JOIN LATERAL core.my_pending_invitations($1) u"
    ),
    "unregistered function in WHERE": (
        "SELECT * FROM crm.customer WHERE tenant_id = $1 AND core.some_leak(id)"
    ),
    "quoted tenant function fed from a column": (
        'SELECT quality."member_directory"(t.id, $1) FROM core.tenant t WHERE t.id = $1'
    ),
    "unqualified tenant function": "SELECT * FROM member_directory($1)",
    "query_to_xml": "SELECT query_to_xml('SELECT * FROM crm.customer', true, true, '')",
    "dblink": "SELECT * FROM dblink('dbname=x', 'SELECT 1') AS t(a int)",
    # Others the round-3 probes raised.
    "INSERT SELECT from an outer-joined tenant column": (
        "INSERT INTO sales.sales_order_line (tenant_id, id) SELECT b.tenant_id, a.id"
        " FROM sales.sales_order a LEFT JOIN crm.customer b ON b.tenant_id = $1"
        " WHERE a.tenant_id = $1"
    ),
    # Round 4: any call in a post-WHERE clause may aggregate (fail closed).
    "EXISTS over jsonb_agg": (
        "SELECT * FROM sales.sales_order a WHERE EXISTS"
        " (SELECT jsonb_agg(1) WHERE a.tenant_id = $1)"
    ),
    "IN ordered by an aggregate": (
        "SELECT * FROM sales.sales_order a WHERE a.version IN"
        " (SELECT 1 WHERE a.tenant_id = $1 ORDER BY count(*))"
    ),
    "IN over a nested aggregate": (
        "SELECT * FROM sales.sales_order a WHERE a.id IN"
        " (SELECT coalesce(jsonb_agg(1)->>0, a.id::text)::uuid WHERE a.tenant_id = $1)"
    ),
    "EXISTS over every": (
        "SELECT * FROM sales.sales_order a WHERE EXISTS (SELECT every(true) WHERE a.tenant_id = $1)"
    ),
    "EXISTS over xmlagg": (
        "SELECT * FROM sales.sales_order a WHERE EXISTS"
        " (SELECT xmlagg(xmlelement(name x)) WHERE a.tenant_id = $1)"
    ),
    "EXISTS over range_agg": (
        "SELECT * FROM sales.sales_order a WHERE EXISTS"
        " (SELECT range_agg(int4range(1, 2)) WHERE a.tenant_id = $1)"
    ),
    "EXISTS over pg_catalog.count": (
        "SELECT * FROM sales.sales_order a WHERE EXISTS"
        " (SELECT pg_catalog.count(1) WHERE a.tenant_id = $1)"
    ),
    "EXISTS with DISTINCT ON an aggregate": (
        "SELECT * FROM sales.sales_order a WHERE EXISTS"
        " (SELECT DISTINCT ON (count(*)) 1 WHERE a.tenant_id = $1)"
    ),
    # Single-column parenthesized SET.
    "single-column SET from ROW": (
        "UPDATE sales.sales_order SET (tenant_id) = ROW(gen_random_uuid()) WHERE tenant_id = $1"
    ),
    "single-column SET from a subquery": (
        "UPDATE sales.sales_order SET (tenant_id) = (SELECT gen_random_uuid()) WHERE tenant_id = $1"
    ),
    "ON CONFLICT single-column SET from ROW": (
        "INSERT INTO sales.sales_order (tenant_id, id) VALUES ($1, $2)"
        " ON CONFLICT (tenant_id, id) DO UPDATE SET (tenant_id) = ROW(gen_random_uuid())"
    ),
    # String-SQL and session functions.
    "ts_stat": "SELECT * FROM ts_stat('SELECT to_tsvector(name) FROM crm.customer')",
    "ts_rewrite": "SELECT ts_rewrite('a'::tsquery, 'SELECT * FROM crm.customer')",
    "crosstab": "SELECT * FROM crosstab('SELECT a, b, c FROM crm.customer') AS t(a text)",
    "session temp function": "SELECT pg_temp.f()",
    "INSERT fed from an IS NULL-anchored source": (
        "INSERT INTO core.managed_index (tenant_id, name) SELECT i.tenant_id, 'x'"
        " FROM core.managed_index i WHERE i.tenant_id = $1 OR i.tenant_id IS NULL"
    ),
    "DELETE of shared tenant-less rows": (
        "DELETE FROM core.managed_index i WHERE i.tenant_id = $1 OR i.tenant_id IS NULL"
    ),
}

ACCEPTED: dict[str, str] = {
    "positive EXISTS anchors the outer source": (
        "SELECT * FROM sales.sales_order a WHERE EXISTS"
        " (SELECT 1 FROM crm.customer b WHERE b.tenant_id = $1 AND a.tenant_id = $1)"
    ),
    "positive IN anchors the outer source": (
        "SELECT * FROM sales.sales_order a WHERE a.id IN"
        " (SELECT b.id FROM crm.customer b WHERE b.tenant_id = $1 AND a.tenant_id = $1)"
    ),
    "left join with the nullable side anchored from the preserved one": (
        "SELECT * FROM sales.sales_order a LEFT JOIN crm.customer b"
        " ON b.tenant_id = a.tenant_id AND b.id = a.customer WHERE a.tenant_id = $1"
    ),
    "nullable tenant table with the shared-row branch": (
        "SELECT * FROM core.managed_index WHERE (tenant_id = $1 OR tenant_id IS NULL)"
    ),
    "ON CONFLICT DO UPDATE on the tenant key": (
        "INSERT INTO sales.sales_order (tenant_id, id, status) VALUES ($1, $2, $3)"
        " ON CONFLICT (tenant_id, id) DO UPDATE SET status = excluded.status"
    ),
    "tenant function with a bound tenant": "SELECT * FROM quality.member_directory($1)",
    "parenthesized join, every table anchored": (
        "SELECT * FROM sales.sales_order a JOIN (crm.customer b JOIN sales.sales_order_line c"
        " ON c.tenant_id = b.tenant_id) ON b.tenant_id = a.tenant_id WHERE a.tenant_id = $1"
    ),
    "tuple SET with the tenant from $n": (
        "UPDATE sales.sales_order SET (status, tenant_id) = ('x', $1) WHERE tenant_id = $1"
    ),
    "quoted tenant function with a bound tenant": 'SELECT quality."member_directory"($1, $2)',
    "single-column SET from $n": (
        "UPDATE sales.sales_order SET (tenant_id) = $1 WHERE tenant_id = $1"
    ),
    "single-column SET from ROW($n)": (
        "UPDATE sales.sales_order SET (tenant_id) = ROW($1) WHERE tenant_id = $1"
    ),
    "single-column SET from ($n)": (
        "UPDATE sales.sales_order SET (tenant_id) = ($1) WHERE tenant_id = $1"
    ),
    "FOR UPDATE OF an anchored alias": (
        "SELECT d.id FROM webhooks.delivery_log d WHERE d.tenant_id = $1 FOR UPDATE OF d"
    ),
}


@pytest.fixture(autouse=True)
def member_directory(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A module-style tenant function for the examples, in a registry of their own.

    The kernel has no tenant functions left (issue #362 moved them to
    Python). The registration goes into a copy of the process-wide registry,
    which is restored after each test.
    """
    monkeypatch.setattr(tenant_sql, "_registered_functions", dict(tenant_sql._registered_functions))
    tenant_sql.clear_cache()
    register_tenant_function("quality.member_directory", tenant_arg=0)
    yield
    tenant_sql.clear_cache()


@pytest.mark.parametrize("name", sorted(REFUSED))
def test_unsafe_shapes_are_refused(name: str) -> None:
    result = analyze(REFUSED[name])
    assert not result.ok, f"{name!r} must be refused"
    assert result.touches_tenant_tables


@pytest.mark.parametrize("name", sorted(ACCEPTED))
def test_safe_shapes_are_accepted(name: str) -> None:
    result = analyze(ACCEPTED[name])
    assert result.ok, result.violations
    assert 1 in result.tenant_params


def test_set_of_the_tenant_column_is_a_checked_parameter() -> None:
    result = analyze("UPDATE sales.sales_order SET tenant_id = $2 WHERE tenant_id = $1")
    assert result.ok
    assert result.tenant_params == frozenset({1, 2})


def _select(expression: str) -> str:
    return f"SELECT {expression} FROM s.t WHERE tenant_id = $1"  # noqa: S608 fixed values


@pytest.mark.parametrize(
    "expression",
    [
        "NULLIF(custom ->> 'x', '')::numeric",
        "jsonb_extract_path_text(custom, 'x')::int",
        "jsonb_extract_path_text(custom -> 'a', 'x')::int",
        "jsonb_path_query_first(custom, '$.x')::int",
        "(custom['x'])::int",
        "((custom ->> 'x')::int = 3)::text",
        "CASE WHEN true THEN custom ->> 'x' END::int",
    ],
)
def test_a_cast_of_a_custom_value_is_refused(expression: str) -> None:
    assert "a custom value is cast to" in str(analyze(_select(expression)).violations)


def test_a_record_made_of_custom_values_is_refused() -> None:
    sql = "SELECT r.x FROM s.t a, jsonb_to_record(a.custom) AS r(x int) WHERE a.tenant_id = $1"
    assert "a custom value is cast to a record" in str(analyze(sql).violations)


@pytest.mark.parametrize(
    "expression",
    [
        "(custom ->> 'x' = 'a')::int",
        "(custom ->> 'x' IS NOT NULL)::int",
        "(custom ? 'x')::int",
        "COUNT(custom ->> 'x')::numeric",
        "length(custom ->> 'x')::numeric",
        "jsonb_array_length(custom -> 'x')::numeric",
        "SUM(CASE WHEN custom ->> 'x' = 'a' THEN 1 ELSE 0 END)::numeric",
        "SUM(CASE custom ->> 'x' WHEN 'a' THEN 1 ELSE 0 END)::numeric",
        "(custom -> 'x')::jsonb",
        "(custom ->> 'x')::varchar",
        "CASE WHEN tenant_id = $1 THEN ((custom ->> 'x')::int > 3) END",
        "CASE WHEN tenant_id = $1 THEN custom ->> 'x' END::int",
    ],
)
def test_what_only_tells_about_a_custom_value_may_be_cast(expression: str) -> None:
    assert analyze(_select(expression)).violations == ()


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
    with pytest.raises(TenantScopeError, match="not bound to the scoped tenant"):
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


async def test_log_mode_reports_without_values_and_runs(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    tenant, other = UUID(int=1), UUID(int=7)
    raw = _Recorder()
    connection = TenantConnection(raw, tenant)
    monkeypatch.setenv("ERP_TENANT_SQL_GUARD", "log")
    with caplog.at_level("WARNING", logger="erp_core.tenant_sql_guard"):
        await connection.fetch("SELECT * FROM crm.customer WHERE tenant_id = $1", other)
    assert len(raw.calls) == 1, "log mode lets the statement run"
    record = caplog.records[-1]
    assert record.__dict__["event"] == "tenant_sql_guard"
    assert len(record.__dict__["fingerprint"]) == 16
    assert str(other) not in caplog.text, "parameter values never reach the log"


def test_default_mode_is_log(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ERP_TENANT_SQL_GUARD", raising=False)
    assert guard_mode() == "log"
    monkeypatch.setenv("ERP_TENANT_SQL_GUARD", "off")
    assert guard_mode() == "off"


class _Statement:
    def __init__(self) -> None:
        self.runs: list[tuple[object, ...]] = []

    async def fetch(self, *args: object) -> list[object]:
        self.runs.append(args)
        return []


class _Preparer(_Recorder):
    def __init__(self) -> None:
        super().__init__()
        self.statement = _Statement()

    async def prepare(self, query: str) -> _Statement:
        return self.statement

    async def fetchmany(self, query: str, rows: list[tuple[object, ...]]) -> list[object]:
        self.calls.append((query, tuple(rows)))
        return []


async def test_prepared_statements_and_fetchmany_are_guarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = UUID(int=1)
    raw = _Preparer()
    connection = TenantConnection(raw, tenant)
    monkeypatch.setenv("ERP_TENANT_SQL_GUARD", "enforce")
    statement = await connection.prepare("SELECT * FROM crm.customer WHERE tenant_id = $1")
    await statement.fetch(tenant)
    with pytest.raises(TenantScopeError, match="not bound to the scoped tenant"):
        await statement.fetch(UUID(int=2))
    assert raw.statement.runs == [(tenant,)]
    sql = "SELECT * FROM crm.customer WHERE tenant_id = $1 AND id = $2"
    await connection.fetchmany(sql, [(tenant, 1)])
    with pytest.raises(TenantScopeError):
        await connection.fetchmany(sql, [(tenant, 1), (UUID(int=2), 2)])


@pytest.mark.db
async def test_nullable_tenant_tables_match_the_catalogue() -> None:
    """Only the declared tables may use the ``tenant_id IS NULL`` shared-row branch."""
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        rows = await connection.fetch(
            "SELECT table_schema || '.' || table_name AS name FROM information_schema.columns"
            " WHERE column_name = 'tenant_id' AND is_nullable = 'YES'"
            " AND table_schema NOT IN ('pg_catalog', 'information_schema', 'extensions')"
        )
    finally:
        await connection.close()
    assert {str(row["name"]) for row in rows} == set(NULLABLE_TENANT_TABLES)


@pytest.fixture
def private_registry(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A fresh module-function registry, so registration tests can run twice."""
    monkeypatch.setattr(tenant_sql, "_registered_functions", {})
    tenant_sql.clear_cache()
    yield
    tenant_sql.clear_cache()


@pytest.mark.usefixtures("private_registry")
def test_modules_register_their_tenant_functions() -> None:
    sql = "SELECT quality.inspector_email($1, $2)"
    assert not analyze(sql).ok, "an undeclared module function is refused"
    register_tenant_function("quality.inspector_email", tenant_arg=0)
    result = analyze(sql)
    assert result.ok
    assert result.tenant_params == frozenset({1})
    swapped = analyze("SELECT quality.inspector_email($2, $1)")
    assert swapped.tenant_params == frozenset({2}), "the runtime guard checks $2 instead"
    assert not analyze(
        "SELECT quality.inspector_email(x.id, $1) FROM crm.customer x WHERE x.tenant_id = $1"
    ).ok


async def test_empty_row_lists_neither_raise_nor_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    raw = _Preparer()
    connection = TenantConnection(raw, UUID(int=1))
    sql = "INSERT INTO crm.customer (tenant_id, name) VALUES ($1, $2)"
    monkeypatch.setenv("ERP_TENANT_SQL_GUARD", "enforce")
    await connection.executemany(sql, [])
    await connection.fetchmany(sql, [])
    monkeypatch.setenv("ERP_TENANT_SQL_GUARD", "log")
    with caplog.at_level("WARNING", logger="erp_core.tenant_sql_guard"):
        await connection.executemany(sql, [])
    assert not caplog.records


class _ExplainStatement(_Statement):
    async def explain(self, *args: object, analyze: bool = False) -> str:
        self.runs.append(args)
        return "plan"


async def test_explain_analyze_of_a_prepared_statement_is_guarded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = UUID(int=1)
    raw = _Preparer()
    raw.statement = _ExplainStatement()
    connection = TenantConnection(raw, tenant)
    monkeypatch.setenv("ERP_TENANT_SQL_GUARD", "enforce")
    statement = await connection.prepare("SELECT * FROM crm.customer WHERE tenant_id = $1")
    assert await statement.explain(UUID(int=2)) == "plan", "a plain EXPLAIN runs nothing"
    with pytest.raises(TenantScopeError):
        await statement.explain(UUID(int=2), analyze=True)
    await statement.explain(tenant, analyze=True)


@pytest.mark.usefixtures("private_registry")
def test_conflicting_or_built_in_registrations_are_refused() -> None:
    register_tenant_function("quality.inspector_email", tenant_arg=0)
    register_tenant_function("quality.inspector_email", tenant_arg=0)  # same: a no-op
    with pytest.raises(ValueError, match="already registered with tenant_arg=0"):
        register_tenant_function("quality.inspector_email", tenant_arg=1)
    for name in (
        "core.uuid_v7",  # kernel global function
        "pg_catalog.count",  # built-in schema
        "queue.send",  # global schema
        "quality.query_to_xml",  # a string-SQL function name
    ):
        with pytest.raises(ValueError, match="cannot be re-registered"):
            register_tenant_function(name, tenant_arg=0)
    with pytest.raises(ValueError, match="schema-qualified"):
        register_tenant_function("inspector_email", tenant_arg=0)


def test_unregistered_function_message_names_the_registration_call() -> None:
    result = analyze("SELECT quality.nobody_knows($1)")
    assert "register_tenant_function" in result.violations[0]


def test_a_do_update_anchored_by_its_where_needs_no_tenant_in_the_target() -> None:
    """A unique key without the tenant column (issue #356): the WHERE confines the update."""
    insert = (
        'INSERT INTO "webhooks"."delivery_log" ("tenant_id", "event_id", "status")'
        ' VALUES ($1, $2, $3) ON CONFLICT ("event_id") DO UPDATE SET "status" = $4'
    )
    anchored = analyze(insert + ' WHERE "webhooks"."delivery_log"."tenant_id" = $5')
    assert anchored.ok
    assert anchored.tenant_params == frozenset({1, 5})
    assert analyze(insert + " WHERE delivery_log.tenant_id = $5 AND status <> 'x'").ok
    for unanchored in (
        insert,
        insert + ' WHERE "webhooks"."delivery_log"."tenant_id" = $5 OR TRUE',
        insert + " WHERE other.tenant_id = $5",
        insert + " WHERE EXCLUDED.status = $5",
    ):
        assert not analyze(unanchored).ok, unanchored
    tenant, other = uuid4(), uuid4()
    anchored_sql = insert + ' WHERE "webhooks"."delivery_log"."tenant_id" = $5'
    check_tenant_scope(anchored_sql, [tenant, "e", "s", "t", tenant], tenant)
    with pytest.raises(TenantScopeError):
        check_tenant_scope(anchored_sql, [tenant, "e", "s", "t", other], tenant)


# -- Tables with the records of many entities (ADR 0016) -----------------------
_ID = "018f0000-0000-7000-8000-000000000001"
#: Stands for `SOURCE` in the statements below.
_SOURCE = '(SELECT * FROM "core"."record" WHERE "entity_id" = \'ID\')'.replace("ID", _ID)

ENTITY_NAMED = [
    "SELECT * FROM core.record WHERE tenant_id = $1 AND entity_id = $2 AND id = $3",
    "SELECT * FROM core.record r WHERE r.tenant_id = $1 AND r.entity_id = ANY($2::uuid[])",
    "SELECT * FROM SOURCE AS record WHERE record.tenant_id = $1 AND record.id = $2",
    (
        "SELECT * FROM SOURCE AS a JOIN SOURCE AS b"
        " ON b.tenant_id = a.tenant_id AND b.link_1 = a.id WHERE a.tenant_id = $1"
    ),
    (
        "SELECT * FROM crm.customer c LEFT JOIN SOURCE AS r"
        " ON r.tenant_id = c.tenant_id AND r.id = c.vehicle WHERE c.tenant_id = $1"
    ),
    (
        "SELECT * FROM crm.customer c WHERE c.tenant_id = $1 AND EXISTS (SELECT 1 FROM SOURCE AS r"
        " WHERE r.tenant_id = c.tenant_id AND r.link_1 = c.id)"
    ),
    "SELECT * FROM (SELECT * FROM core.record WHERE tenant_id = $1 AND entity_id = $2) AS r",
    (
        "SELECT * FROM core.record_row w JOIN core.record r ON r.tenant_id = w.tenant_id"
        " AND r.entity_id = $3 AND r.id = w.parent_id WHERE w.tenant_id = $1 AND w.entity_id = $2"
    ),
    (
        "SELECT * FROM core.record a JOIN core.record b ON b.tenant_id = a.tenant_id"
        " AND b.entity_id = a.entity_id WHERE a.tenant_id = $1 AND a.entity_id = $2"
    ),
    "UPDATE core.record SET custom = $4 WHERE tenant_id = $1 AND entity_id = $2 AND id = $3",
    "DELETE FROM core.record WHERE tenant_id = $1 AND entity_id = $2 AND id = $3",
    "INSERT INTO core.record (tenant_id, entity_id, name) VALUES ($1, $2, $3)",
    (
        "INSERT INTO core.record (tenant_id, entity_id, name) VALUES ($1, $2, $3)"
        " ON CONFLICT (tenant_id, entity_id, name) DO UPDATE SET custom = $4"
    ),
]

#: The source of an entity with fields: copies, and values from ``custom``.
_FIELDS = (
    '(SELECT "id", "tenant_id", "text_1" AS "title", (CASE WHEN (tenant_id = \'T\') THEN'
    ' JSON_VALUE(custom, \'$."seats"\' RETURNING BIGINT NULL ON ERROR) END) AS "seats"'
    ' FROM "core"."record" WHERE "entity_id" = \'ID\') AS record'
).replace("ID", _ID)
ENTITY_NAMED.append(f"SELECT seats FROM {_FIELDS} WHERE record.tenant_id = $1 AND title = $2")  # noqa: S608

ENTITY_MISSING = [
    "SELECT * FROM core.record WHERE tenant_id = $1 AND id = $2",
    "SELECT * FROM core.record_row WHERE tenant_id = $1 AND parent_id = $2",
    "SELECT * FROM core.record_p00 WHERE tenant_id = $1",
    "SELECT * FROM record_p00 WHERE tenant_id = $1",
    "SELECT * FROM record_row_p31 WHERE tenant_id = $1",
    "INSERT INTO record_p00 (tenant_id, name) VALUES ($1, $3)",
    "SELECT * FROM core.record WHERE tenant_id = $1 AND (entity_id = $2 OR id = $3)",
    "SELECT * FROM core.record WHERE tenant_id = $1 AND entity_id <> $2",
    "SELECT * FROM core.record WHERE tenant_id = $1 AND entity_id = parent_id",
    "SELECT * FROM core.record WHERE tenant_id = $1 AND entity_id IN (SELECT id FROM meta.entity)",
    (
        "SELECT * FROM core.record a JOIN core.record b ON b.tenant_id = a.tenant_id"
        " AND b.id = a.link_1 WHERE a.tenant_id = $1 AND a.entity_id = $2"
    ),
    # A row of the left side stays when the condition of an outer join fails.
    (
        "SELECT * FROM core.record a LEFT JOIN crm.customer c ON c.tenant_id = a.tenant_id"
        " AND a.entity_id = $2 WHERE a.tenant_id = $1"
    ),
    "UPDATE core.record SET custom = $4 WHERE tenant_id = $1 AND id = $3",
    "UPDATE core.record SET entity_id = $4 WHERE tenant_id = $1 AND entity_id = $2",
    "UPDATE core.record SET (name, entity_id) = ($3, $4) WHERE tenant_id = $1 AND entity_id = $2",
    "DELETE FROM core.record WHERE tenant_id = $1 AND id = $3",
    "INSERT INTO core.record (tenant_id, name) VALUES ($1, $3)",
    (
        "INSERT INTO core.record (tenant_id, entity_id, id) VALUES ($1, $2, $3)"
        " ON CONFLICT (tenant_id, id) DO UPDATE SET custom = $4"
    ),
]

NO_ENTITY_SOURCE = [
    "SELECT * FROM SOURCE AS record WHERE record.id = $1",
    "SELECT * FROM SOURCE AS record",
    "SELECT * FROM (SELECT * FROM core.record WHERE id = $1) AS record WHERE record.tenant_id = $1",
    (
        "SELECT * FROM (SELECT * FROM core.record WHERE entity_id = $2 OR true) AS record"
        " WHERE record.tenant_id = $1"
    ),
    (
        "SELECT * FROM (SELECT * FROM core.record WHERE entity_id = $2 LIMIT 1) AS record"
        " WHERE record.tenant_id = $1"
    ),
    (
        "SELECT * FROM (SELECT $1::uuid AS tenant_id, id FROM core.record WHERE entity_id = $2)"
        " AS record WHERE record.tenant_id = $1"
    ),
    (
        "SELECT * FROM (SELECT id, link_1 AS tenant_id FROM core.record WHERE entity_id = $2)"
        " AS record WHERE record.tenant_id = $1"
    ),
    (
        "SELECT * FROM (SELECT tenant_id, count(*) AS n FROM core.record WHERE entity_id = $2)"
        " AS record WHERE record.tenant_id = $1"
    ),
    (
        "SELECT * FROM (SELECT tenant_id, (SELECT name FROM core.role LIMIT 1) AS title"
        " FROM core.record WHERE entity_id = $2) AS record WHERE record.tenant_id = $1"
    ),
    # Only the shared tables have such a source.
    "SELECT * FROM (SELECT * FROM crm.customer WHERE entity_id = $2) AS c WHERE c.tenant_id = $1",
]


@pytest.mark.parametrize("sql", ENTITY_NAMED)
def test_a_statement_that_names_tenant_and_entity_is_accepted(sql: str) -> None:
    result = analyze(sql.replace("SOURCE", _SOURCE))
    assert result.ok, result.violations
    assert result.tenant_params == {1}


@pytest.mark.parametrize("sql", ENTITY_MISSING)
def test_a_record_without_its_entity_is_refused(sql: str) -> None:
    assert any("entity" in problem for problem in analyze(sql).violations), analyze(sql)


@pytest.mark.parametrize("sql", NO_ENTITY_SOURCE)
def test_a_source_needs_its_tenant_and_nothing_but_the_entity(sql: str) -> None:
    assert not analyze(sql.replace("SOURCE", _SOURCE)).ok


def test_entities_share_one_analysis() -> None:
    tenant_sql.clear_cache()
    for number in range(50):
        source = _SOURCE.replace(_ID, f"018f0000-0000-7000-8000-{number:012d}")
        sql = "SELECT 1 FROM SOURCE AS record WHERE record.tenant_id = $1".replace("SOURCE", source)
        assert analyze(sql).ok
    assert tenant_sql._analyze.cache_info().currsize == 1
