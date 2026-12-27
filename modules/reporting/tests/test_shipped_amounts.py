"""No module ships a sum that mixes currencies (issue #539).

Reports of the builder and the aggregate endpoint split amounts by the currency
that the metadata names, so the metadata has to name it. SQL written by hand has
to do it itself.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml
from erp_core.schema import load_schema_catalog

REPO = Path(__file__).resolve().parents[3]

#: Amounts whose currency nobody can tell; a report says so next to their sum.
#: A receipt has no currency, and its prices are the ones of its order.
UNKNOWN = {"purchasing.PurchaseReceiptLine.rate"}

_REDUCES = re.compile(r"\b(?:sum|avg|min|max)\s*\(", re.IGNORECASE)


def _entities() -> dict[str, dict[str, Any]]:
    modules = sorted(path.parent.name for path in REPO.glob("modules/*/module.yaml"))
    return {
        key: item for key, item in load_schema_catalog(REPO, modules).items() if "entity" in item
    }


def _amounts(entity: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """The amounts of an entity with their options; a ``decimal`` is one if it has a currency."""
    for field in entity.get("fields", []):
        options = field.get("options") or {}
        if field["type"] == "currency" or options.keys() & {"currency_field", "company_currency"}:
            yield field["name"], options


def _inner(sql: str, start: int) -> str:
    """What the brackets that open at ``start`` hold."""
    depth = 0
    for index in range(start, len(sql)):
        depth += {"(": 1, ")": -1}.get(sql[index], 0)
        if depth == 0:
            return sql[start + 1 : index]
    return sql[start + 1 :]


def _mixed(report: Mapping[str, Any], entities: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """The amounts that a query report adds up without showing and grouping by their currency."""
    sql, columns = report["sql"], report["columns"]
    grouped = re.split(r"\bgroup\s+by\b", sql, flags=re.IGNORECASE)[1:]
    reduced = [_inner(sql, match.end() - 1) for match in _REDUCES.finditer(sql)]
    problems = []
    for key in dict.fromkeys([report["entity"], *report["reads"]]):
        for name, options in _amounts(entities.get(key, {})):
            if options.get("company_currency") is True:
                continue
            if not any(re.search(rf"\b{name}\b", inner) for inner in reduced):
                continue
            code = str(options.get("currency_field", "")).removeprefix("parent.")
            if code not in columns or not any(re.search(rf"\b{code}\b", part) for part in grouped):
                problems.append(f"{key}.{name}")
    return problems


def test_every_amount_says_in_which_currency_it_is() -> None:
    silent = {
        f"{key}.{name}"
        for key, entity in _entities().items()
        for name, options in _amounts(entity)
        if not options.keys() & {"currency_field", "company_currency"}
    }
    assert silent == UNKNOWN


def test_no_query_report_adds_up_amounts_in_several_currencies() -> None:
    entities = _entities()
    reports = sorted(REPO.glob("modules/*/metadata/reports/*.yaml"))
    assert reports
    for path in reports:
        assert _mixed(yaml.safe_load(path.read_text()), entities) == [], path


@pytest.mark.parametrize(
    ("sql", "columns", "mixed"),
    [
        ("SELECT status, SUM(o.total) FROM o GROUP BY status", ["status", "sum"], True),
        ("SELECT sum(coalesce(total, 0)) FROM o", ["sum"], True),
        ("SELECT currency_code, SUM(total) FROM o GROUP BY 1", ["currency_code", "sum"], True),
        ("SELECT code, AVG(total) FROM o GROUP BY currency_code", ["code", "avg"], True),
        (
            "SELECT currency_code, SUM(total) FROM o GROUP BY currency_code",
            ["currency_code", "sum"],
            False,
        ),
        ("SELECT total, COUNT(*) FROM o GROUP BY total", ["total", "count"], False),
        ("SELECT SUM(base) FROM o", ["sum"], False),
    ],
)
def test_the_check_finds_a_mixed_sum(sql: str, columns: list[str], *, mixed: bool) -> None:
    entity = {
        "fields": [
            {"name": "total", "type": "currency", "options": {"currency_field": "currency_code"}},
            {"name": "base", "type": "decimal", "options": {"company_currency": True}},
        ]
    }
    report = {"entity": "x.O", "reads": ["x.O"], "columns": columns, "sql": sql}
    assert _mixed(report, {"x.O": entity}) == (["x.O.total"] if mixed else [])


def test_no_card_asks_for_a_sum_and_ignores_its_currency() -> None:
    """The answer to a sum has one value per currency."""
    asks = re.compile(r"""measure:\s*["'](?:sum|avg|min|max)["']""")
    pages = [
        path
        for pattern in ("modules/*/frontend/src/**/*.ts*", "apps/web/src/**/*.ts*")
        for path in REPO.glob(pattern)
        if ".test." not in path.name
    ]
    assert pages
    careless = [
        path for path in pages if asks.search(text := path.read_text()) and "currency" not in text
    ]
    assert careless == []
