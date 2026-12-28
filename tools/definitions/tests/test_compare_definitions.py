"""The comparison of two states sees what matters (issue #561)."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from compare_definitions import ROOT, described_by_itself, differences


def test_a_change_is_seen_and_nothing_else() -> None:
    before = {"crm.Customer: definition": ["a", "b", "c"], "crm: tables": ["x"], "old": ["y"]}
    assert list(differences(before, dict(before))) == []
    # Also another order: it is the order of the fields on the form.
    after = {"crm.Customer: definition": ["a", "c", "b"], "crm: tables": ["x"], "new": []}
    found = list(differences(before, after))
    assert [line for line in found if ": " in line] == [
        "crm.Customer: definition: changed",
        "new: new",
        "old: gone",
    ]
    assert {"-c", "+c"} & {*found}


def test_the_repository_is_described_in_every_part() -> None:
    state = described_by_itself(ROOT)
    assert state == described_by_itself(ROOT)
    assert "sales.SalesOrder" in state["sales: list of entities"]
    assert state["compliance: list of tables"][0] == "compliance.anonymization_log"
    assert any('"key": "sales.SalesOrder"' in line for line in state["sales: rows of entities"])
    assert any("CREATE TABLE sales.sales_order" in line for line in state["sales: statements"])
    assert "sales.SalesOrder.fields.order_date.label" in state["sales: translation keys"]
