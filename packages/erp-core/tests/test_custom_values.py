"""A stored custom value that does not fit its field's type (issue #482).

A field keeps its type as long as records have a value, so such a value should
not be there. One that is must not fail a statement: it counts as empty in SQL
and in every record that is read, and both must agree about which values fit.
"""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
from erp_core.custom_values import custom_value_sql, fitting_values
from erp_core.filters import FieldType
from erp_core.store import _row_to_record

#: The metadata type that stands for each value type of the filters.
_FIELD_TYPES: dict[FieldType, str] = {
    "int": "int",
    "decimal": "decimal",
    "boolean": "check",
    "date": "date",
    "datetime": "datetime",
    "time": "time",
    "uuid": "link",
}
_ID = "0190a000-0000-7000-8000-000000000001"

#: Stored value, and the value types it fits.
_VALUES: list[tuple[Any, set[FieldType]]] = [
    ("gold", set()),
    ("", set()),
    (["5"], set()),
    ({"a": 5}, set()),
    (5, {"int", "decimal"}),
    ("5", {"int", "decimal"}),
    ("-7", {"int", "decimal"}),
    (12.5, {"decimal"}),
    ("1234.50", {"decimal"}),
    (10**19, {"decimal"}),
    ("NaN", set()),
    ("Infinity", set()),
    ("1e400", set()),
    ("1e400000", set()),
    (True, {"boolean"}),
    ("false", {"boolean"}),
    ("2026-02-28", {"date", "datetime"}),
    ("2026-02-30", set()),
    ("now", set()),
    ("99999-01-01", set()),
    ("10000-01-01", set()),
    ("100000101", {"int", "decimal"}),
    ("10000-01-01T00:00:00Z", set()),
    ("01-02-10000", set()),
    ("0044-03-15 BC", set()),
    ("9999-12-31", {"date", "datetime"}),
    ("20260228", {"int", "decimal", "date", "datetime"}),
    ("2026-02-28 10:00:00.5+0200", {"datetime"}),
    ("2026-02-28T10:00:00+02:00", {"datetime"}),
    ("10:30:00", {"time"}),
    ("24:00:00", set()),
    (_ID, {"uuid"}),
]


@pytest.fixture
async def conn() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(os.environ["DATABASE_URL"])
    try:
        yield connection
    finally:
        await connection.close()


@pytest.mark.db
@pytest.mark.parametrize(("stored", "fits"), _VALUES)
async def test_sql_and_records_agree_about_what_fits(
    conn: asyncpg.Connection, stored: Any, fits: set[FieldType]
) -> None:
    tenant = uuid.uuid4()
    in_sql: set[str] = set()
    in_records: set[str] = set()
    for value_type, field_type in _FIELD_TYPES.items():
        value = await conn.fetchval(
            f"select {custom_value_sql('k', value_type, tenant='$1')}"  # noqa: S608
            " from (select $1::uuid as tenant_id, $2::jsonb as custom) as r",
            tenant,
            json.dumps({"k": stored}),
        )
        if value is not None:
            in_sql.add(value_type)
        if fitting_values({"k": stored}, {"k": field_type})["k"] is not None:
            in_records.add(value_type)
    assert in_sql == fits
    assert in_records == fits


def test_a_text_field_shows_any_value_as_the_filters_have_it() -> None:
    shown = fitting_values({"a": 5, "b": True, "c": "x"}, {"a": "data", "b": "text", "c": "data"})
    assert shown == {"a": "5", "b": "true", "c": "x"}


def test_values_of_no_field_and_of_open_types_stay_as_they_are() -> None:
    custom = {"gone": "gold", "tags": ["a"], "empty": None}
    assert fitting_values(custom, {"tags": "multi_select", "empty": "int"}) == custom


@pytest.mark.parametrize("key", ['x" ', "a'b", "a b", ""])
def test_a_field_name_that_is_no_identifier_never_reaches_the_statement(key: str) -> None:
    with pytest.raises(ValueError, match="invalid custom field name"):
        custom_value_sql(key, "int", tenant="$1")


def test_a_column_wins_over_a_custom_value_of_its_name() -> None:
    """The value is from before a module brought the column."""
    row = {"grade": None, "custom": '{"grade": 5, "hobby": "chess"}'}
    assert _row_to_record(row, {"grade": "int"}) == {"grade": None, "hobby": "chess"}
