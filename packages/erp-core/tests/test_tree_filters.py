"""Tree filter compiler tests (issue #263, ``ARCHITECTURE.md`` §7).

Database-free: the recursive CTE behind ``descendant_of``/``ancestor_of``
is asserted on its rendered SQL and bound parameters here; execution
against real trees lives in ``test_tree.py`` (and the API suite).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from erp_core.filters import (
    FilterError,
    FilterField,
    TreeScope,
    compile_filter,
    compile_to_sql,
    tree_member_select,
)

TENANT = UUID("22222222-2222-2222-2222-222222222222")
ROOT = UUID("11111111-1111-1111-1111-111111111111")

SCOPE = TreeScope(schema="t99", table="node", parent_column="parent", max_depth=32)

FIELDS: dict[str, FilterField] = {
    "title": FilterField(name="title", column="title"),
    "parent": FilterField(name="parent", column="parent", fieldtype="uuid", tree=SCOPE),
}


def render(
    filter_json: dict[str, Any], *, tenant: UUID | None = TENANT
) -> tuple[str, dict[str, Any]]:
    fragment = compile_filter(filter_json, fields=FIELDS, tenant_id=tenant)
    assert fragment is not None
    return compile_to_sql(fragment)


def test_descendant_of_compiles_one_recursive_cte() -> None:
    """The operator renders a single tenant-scoped recursive CTE."""
    sql, params = render({"field": "parent", "op": "descendant_of", "value": str(ROOT)})

    assert sql.count("WITH RECURSIVE") == 1
    assert "UNION ALL" in sql
    assert "t99.node AS tree_scan" in sql
    assert "tree_scan.parent = tree_1.id" in sql
    assert "tree_scan.tenant_id" in sql
    assert "deleted_at IS NULL" in sql
    assert "tree_1.depth < " in sql
    assert "NOT (tree_scan.id = ANY (tree_1.path))" in sql
    # The outer match is table-qualified (a bare id would resolve inward).
    assert "tree_1.id = \"t99\".\"node\".\"id\"" in sql
    assert "tree_1.id != " in sql  # include_self defaults to false
    assert str(ROOT) not in sql
    assert ROOT in params.values()
    assert TENANT in params.values()


def test_ancestor_of_climbs_parents() -> None:
    """``ancestor_of`` joins the candidate id onto the member parent."""
    sql, _ = render({"field": "parent", "op": "ancestor_of", "value": str(ROOT)})

    assert "tree_scan.id = tree_1.parent" in sql
    assert "UNION ALL" in sql


def test_include_self_keeps_the_anchor() -> None:
    """``include_self`` drops the anchor exclusion in both directions."""
    for op in ("descendant_of", "ancestor_of"):
        sql, _ = render(
            {"field": "parent", "op": op, "value": str(ROOT), "include_self": True}
        )
        assert "!=" not in sql.split("FROM tree_1")[1]


def test_two_tree_leaves_take_distinct_ctes() -> None:
    """Concurrent tree leaves in one filter never share a CTE name."""
    sql, _ = render(
        {
            "and": [
                {"field": "parent", "op": "descendant_of", "value": str(ROOT)},
                {"field": "parent", "op": "ancestor_of", "value": str(ROOT)},
            ]
        }
    )
    assert "tree_1" in sql
    assert "tree_2" in sql


def test_tree_leaf_composes_with_other_leaves() -> None:
    """A tree EXISTS ANDs with plain predicates like any other leaf."""
    sql, params = render(
        {
            "and": [
                {"field": "title", "op": "=", "value": "root"},
                {"field": "parent", "op": "descendant_of", "value": str(ROOT)},
            ]
        }
    )
    assert "AND" in sql
    assert "root" in params.values()
    assert ROOT in params.values()


def test_tree_operators_rejected_on_other_fields() -> None:
    """Only the tree's parent link field accepts the tree operators."""
    with pytest.raises(FilterError, match="needs a tree entity"):
        render({"field": "title", "op": "descendant_of", "value": str(ROOT)})


def test_tree_operators_rejected_under_dot_paths() -> None:
    """Tree operators never compile against a joined (aliased) table."""
    aliased = {
        "parent": FilterField(
            name="parent",
            column="parent",
            fieldtype="uuid",
            tree=SCOPE,
            table_alias="__link0",
        )
    }
    fragment = None
    with pytest.raises(FilterError, match="cannot follow a dot-path join"):
        fragment = compile_filter(
            {"field": "parent", "op": "descendant_of", "value": str(ROOT)},
            fields=aliased,
            tenant_id=TENANT,
        )
    assert fragment is None


def test_tree_leaf_needs_a_tenant() -> None:
    """Compiling without the request tenant fails instead of leaking scope."""
    with pytest.raises(FilterError, match="needs a request tenant"):
        render({"field": "parent", "op": "descendant_of", "value": str(ROOT)}, tenant=None)


@pytest.mark.parametrize("value", ["not-a-uuid", 42, "", None, {"id": "x"}, ["x"]])
def test_tree_leaf_rejects_non_id_values(value: Any) -> None:
    """Names resolve in the API layer; the compiler takes ids only."""
    with pytest.raises(FilterError, match="needs a document id"):
        render({"field": "parent", "op": "descendant_of", "value": value})


def test_tree_leaf_rejects_non_bool_include_self() -> None:
    """``include_self`` is a strict boolean like every other flag."""
    with pytest.raises(FilterError, match="include_self"):
        render(
            {
                "field": "parent",
                "op": "descendant_of",
                "value": str(ROOT),
                "include_self": "yes",
            }
        )


def test_extra_keys_still_rejected_beside_include_self() -> None:
    """``include_self`` is the only extra key a tree leaf allows."""
    with pytest.raises(FilterError, match="unexpected keys"):
        render(
            {
                "field": "parent",
                "op": "descendant_of",
                "value": str(ROOT),
                "include_self": False,
                "depth": 3,
            }
        )


def test_tree_scope_validates_identifiers() -> None:
    """Engine-built scopes fail fast on hostile identifiers."""
    with pytest.raises(ValueError, match="SQL identifier"):
        TreeScope(schema='t99"; DROP TABLE x; --', table="node", parent_column="parent")
    with pytest.raises(ValueError, match="max_depth"):
        TreeScope(schema="t99", table="node", parent_column="parent", max_depth=0)
    with pytest.raises(ValueError, match="max_depth"):
        TreeScope(schema="t99", table="node", parent_column="parent", max_depth=True)


def test_tree_member_select_renders_id_and_depth() -> None:
    """The endpoint select carries depths for root-first ordering."""
    sql, params = compile_to_sql(
        tree_member_select(
            SCOPE,
            direction="ancestors",
            root_id=ROOT,
            include_self=False,
            tenant_id=TENANT,
        )
    )
    assert "WITH RECURSIVE tree(" in sql
    assert "tree_scan.id = tree.parent" in sql
    assert "tree.id !=" in sql
    assert ROOT in params.values()
    included, _ = compile_to_sql(
        tree_member_select(
            SCOPE,
            direction="descendants",
            root_id=ROOT,
            include_self=True,
            tenant_id=TENANT,
            cte_name="tree_desc",
        )
    )
    assert "WITH RECURSIVE tree_desc(" in included
    assert "tree_desc.id !=" not in included


def test_tree_member_select_rejects_bad_direction() -> None:
    """A bad walk direction is a programmer error, never SQL."""
    with pytest.raises(ValueError, match="descendants or ancestors"):
        tree_member_select(
            SCOPE,
            direction="sideways",
            root_id=ROOT,
            include_self=False,
            tenant_id=TENANT,
        )

