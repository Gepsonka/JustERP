"""Table declarations of the write layer: the registry and the tenant column (issue #356)."""

from __future__ import annotations

import pytest
from erp_core.data import NOW, Table, WriteError


def test_an_identical_redeclaration_is_fine() -> None:
    first = Table("t356r.same", columns=("a", "b"), unique=(("tenant_id", "a"),))
    second = Table("t356r.same", columns=("b", "a"), unique=(("tenant_id", "a"),))
    assert first.columns == second.columns


@pytest.mark.parametrize(
    "changed",
    [
        {"columns": ("a", "c")},
        {"columns": ("a", "b"), "key": ("a",)},
        {"columns": ("a", "b"), "tenant_column": "owner_tenant"},
        {"columns": ("a", "b"), "unique": (("a",),)},
        {"columns": ("a", "b"), "defaults": {"b": 1}},
    ],
)
def test_a_conflicting_redeclaration_is_refused(changed: dict[str, object]) -> None:
    name = f"t356r.conflict_{abs(hash(repr(changed)))}"
    Table(name, columns=("a", "b"))
    with pytest.raises(WriteError, match="already declared"):
        Table(name, **changed)  # type: ignore[arg-type]


def test_runtime_tables_stay_out_of_the_registry() -> None:
    Table("t356r.dynamic", columns=("a",), register=False)
    Table("t356r.dynamic", columns=("a", "b"), register=False)
    Table("t356r.dynamic", columns=("c",))
    with pytest.raises(WriteError, match="already declared"):
        Table("t356r.dynamic", columns=("d",))


def test_defaults_compare_by_value() -> None:
    Table("t356r.defaults", columns=("at", "n"), defaults={"at": NOW, "n": 0})
    Table("t356r.defaults", columns=("at", "n"), defaults={"n": 0, "at": NOW})


def test_a_tenant_table_keeps_its_tenant_column() -> None:
    with pytest.raises(WriteError, match="needs its tenant column"):
        Table("t356r.tenanted", columns=("a",), tenant_column=None)
    assert Table("t356r.tenanted", columns=("a",)).tenant_column == "tenant_id"
    assert Table("queue.t356r_global", columns=("a",)).tenant_column is None


def test_core_tenant_is_keyed_by_its_own_id() -> None:
    tenant = Table("core.tenant", columns=("name", "slug"), register=False)
    assert tenant.tenant_column is None
    assert tenant.key == ("id",)


def test_unique_and_defaults_name_declared_columns() -> None:
    with pytest.raises(WriteError, match="no writable column"):
        Table("t356r.bad_unique", columns=("a",), unique=(("b",),))
    with pytest.raises(WriteError, match="no default"):
        Table("t356r.bad_default", columns=("a",), defaults={"tenant_id": 1})
