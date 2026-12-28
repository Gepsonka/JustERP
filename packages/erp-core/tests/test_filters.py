"""Tests for the filter DSL: operators, casts, errors, injection safety."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from erp_core.errors import ValidationError
from erp_core.filters import (
    MAX_CONDITIONS,
    MAX_DEPTH,
    MAX_IN_VALUES,
    MAX_RULE_DEPTH,
    FieldType,
    FilterError,
    FilterField,
    coerce_value,
    compile_filter,
    compile_to_sql,
)
from hypothesis import given
from hypothesis import strategies as st

FIELDS: dict[str, FilterField] = {
    "status": FilterField(name="status", column="status"),
    "grand_total": FilterField(name="grand_total", column="grand_total", fieldtype="decimal"),
    "qty": FilterField(name="qty", column="qty", fieldtype="int"),
    "is_submitted": FilterField(name="is_submitted", column="is_submitted", fieldtype="boolean"),
    "order_date": FilterField(name="order_date", column="order_date", fieldtype="date"),
    "created_at": FilterField(name="created_at", column="created_at", fieldtype="datetime"),
    "customer": FilterField(name="customer", column="customer_id", fieldtype="uuid"),
    "custom.delivery_window": FilterField(
        name="custom.delivery_window", column="custom", custom_key="delivery_window"
    ),
    "custom.priority": FilterField(
        name="custom.priority",
        column="custom",
        custom_key="priority",
        fieldtype="int",
    ),
}

FilterJson = dict[str, Any]


TENANT = UUID("0a000000-0000-7000-8000-00000000000a")


def render(filter_json: FilterJson) -> tuple[str, dict[str, Any]]:
    fragment = compile_filter(filter_json, fields=FIELDS, tenant_id=TENANT)
    assert fragment is not None
    return compile_to_sql(fragment)


def test_none_filter_returns_none() -> None:
    assert compile_filter(None, fields=FIELDS) is None


def test_filter_error_maps_to_400() -> None:
    assert issubclass(FilterError, ValidationError)


@pytest.mark.parametrize("op", ["=", "!=", "<", "<=", ">", ">="])
def test_comparison_operators_bind_values(op: str) -> None:
    sql, params = render({"field": "grand_total", "op": op, "value": "1000.50"})

    assert "grand_total" in sql
    assert "1000.50" not in sql
    assert list(params.values()) == [Decimal("1000.50")]


def test_json_float_binds_as_decimal_not_float() -> None:
    _, params = render({"field": "grand_total", "op": "=", "value": 1000.5})

    (bound,) = list(params.values())
    assert bound == Decimal("1000.5")
    assert not isinstance(bound, float)


def test_in_and_not_in() -> None:
    sql, params = render({"field": "status", "op": "in", "value": ["To Deliver", "To Bill"]})

    assert "IN" in sql
    assert "To Deliver" not in sql
    assert sorted(params.values()) == ["To Bill", "To Deliver"]

    sql, _ = render({"field": "status", "op": "not_in", "value": ["Cancelled"]})
    assert "NOT IN" in sql


def test_like_uses_bound_pattern() -> None:
    sql, params = render({"field": "status", "op": "like", "value": "To %"})

    assert "LIKE" in sql
    assert "To %" not in sql
    assert list(params.values()) == ["To %"]


def test_like_rejected_for_non_text_field() -> None:
    with pytest.raises(FilterError, match="'like' needs a text field"):
        render({"field": "qty", "op": "like", "value": "1%"})


@pytest.mark.parametrize("op", ["<", "<=", ">", ">="])
def test_a_yes_no_field_has_no_order(op: str) -> None:
    with pytest.raises(FilterError, match="'is_submitted' is boolean"):
        render({"field": "is_submitted", "op": op, "value": True})


@pytest.mark.parametrize("value", [None, True])
def test_is_null(value: Any) -> None:
    sql, params = render({"field": "status", "op": "is_null", "value": value})

    assert "IS NULL" in sql
    assert params == {}


def test_is_null_missing_value_means_null() -> None:
    sql, _ = render({"field": "status", "op": "is_null"})
    assert "IS NULL" in sql


def test_is_null_false_means_not_null() -> None:
    sql, _ = render({"field": "status", "op": "is_null", "value": False})
    assert "IS NOT NULL" in sql


def test_is_null_rejects_non_boolean() -> None:
    with pytest.raises(FilterError, match="is_null needs"):
        render({"field": "status", "op": "is_null", "value": "yes"})


@pytest.mark.parametrize("field", ["status", "qty", "order_date"])
@pytest.mark.parametrize("op", ["=", "!="])
def test_comparing_with_null_points_to_is_null(op: str, field: str) -> None:
    with pytest.raises(FilterError, match=r'\$\.value: .* needs a value.*"is_null"'):
        render({"field": field, "op": op, "value": None})


def test_between() -> None:
    sql, params = render(
        {"field": "order_date", "op": "between", "value": ["2026-01-01", "2026-02-01"]}
    )

    assert "BETWEEN" in sql
    assert "2026-01-01" not in sql
    assert sorted(params.values()) == [date(2026, 1, 1), date(2026, 2, 1)]


def test_between_rejects_wrong_arity() -> None:
    with pytest.raises(FilterError, match="between needs exactly two"):
        render({"field": "qty", "op": "between", "value": [1, 2, 3]})


def test_in_rejects_empty_list() -> None:
    with pytest.raises(FilterError, match="non-empty list"):
        render({"field": "status", "op": "in", "value": []})


def test_nested_and_or() -> None:
    sql, params = render(
        {
            "and": [
                {"field": "status", "op": "=", "value": "To Bill"},
                {
                    "or": [
                        {"field": "qty", "op": ">=", "value": 10},
                        {"field": "custom.priority", "op": "=", "value": 1},
                    ]
                },
            ]
        }
    )

    assert "AND" in sql
    assert "OR" in sql
    assert "To Bill" not in sql
    assert {"To Bill", 10, 1} <= set(params.values())


def test_unknown_field_rejected() -> None:
    with pytest.raises(FilterError, match="unknown field 'owner'"):
        render({"field": "owner", "op": "=", "value": "x"})


def test_dot_path_join_rejected() -> None:
    with pytest.raises(FilterError, match="link joins are not supported"):
        render({"field": "customer.loyalty_tier", "op": "=", "value": "Gold"})


def test_descendant_of_rejected() -> None:
    with pytest.raises(FilterError, match="needs a tree entity"):
        render({"field": "status", "op": "descendant_of", "value": "x"})


def test_unknown_operator_rejected() -> None:
    with pytest.raises(FilterError, match="unsupported operator 'contains'"):
        render({"field": "status", "op": "contains", "value": "x"})


@pytest.mark.parametrize(
    "filter_json",
    [
        ["not", "an", "object"],
        {"and": []},
        {"and": "status = 'x'"},
        {"and": [{"field": "status"}], "or": [{"field": "status", "op": "=", "value": "x"}]},
        {"field": "status", "op": "=", "value": "x", "extra": 1},
        {"field": "status"},
        {"field": 42, "op": "=", "value": "x"},
    ],
)
def test_malformed_filters_rejected(filter_json: Any) -> None:
    with pytest.raises(FilterError):
        compile_filter(filter_json, fields=FIELDS)


def test_custom_text_field_extracts_jsonb_key() -> None:
    sql, params = render({"field": "custom.delivery_window", "op": "=", "value": "morning"})

    assert "->>" in sql
    assert "delivery_window" not in sql
    assert "delivery_window" in params.values()
    assert "morning" not in sql
    assert "morning" in params.values()


def test_custom_int_field_is_read_as_a_bigint_in_the_tenants_rows_only() -> None:
    sql, params = render({"field": "custom.priority", "op": ">", "value": "3"})

    assert "CASE WHEN (tenant_id = $1::UUID) THEN JSON_VALUE(custom" in sql
    assert """'strict $."priority"' RETURNING BIGINT""" in sql
    assert list(params.values()) == [TENANT, 3]


def test_a_custom_field_on_a_joined_table_compares_that_tables_tenant() -> None:
    field = FilterField(
        name="tier", column="custom", custom_key="tier", fieldtype="int", table_alias="__link0"
    )
    fragment = compile_filter(
        {"field": "tier", "op": "=", "value": 3}, fields={"tier": field}, tenant_id=TENANT
    )
    assert fragment is not None
    sql, _ = compile_to_sql(fragment)

    assert "CASE WHEN (__link0.tenant_id = $1::UUID) THEN JSON_VALUE(__link0.custom" in sql


def test_a_custom_field_is_not_cast_without_a_tenant() -> None:
    with pytest.raises(ValueError, match="needs the request tenant"):
        compile_filter({"field": "custom.priority", "op": "=", "value": 3}, fields=FIELDS)


def test_int_coercion_rejects_bool_float_and_junk() -> None:
    for bad in [True, 1.5, "3.0", "abc", "1; DROP TABLE t"]:
        with pytest.raises(FilterError, match="expected an integer"):
            render({"field": "qty", "op": "=", "value": bad})


def test_numeric_string_accepted_for_int() -> None:
    _, params = render({"field": "qty", "op": "=", "value": "-42"})
    assert list(params.values()) == [-42]


def test_boolean_rejects_truthy_strings() -> None:
    with pytest.raises(FilterError, match="expected true or false"):
        render({"field": "is_submitted", "op": "=", "value": "true"})


def test_uuid_validated() -> None:
    _, params = render(
        {
            "field": "customer",
            "op": "=",
            "value": "12345678-1234-5678-1234-567812345678",
        }
    )
    # UUID objects (not strings) so asyncpg binds them as uuid, matching
    # uuid columns; strings would compare as character varying (issue #26).
    assert list(params.values()) == [UUID("12345678-1234-5678-1234-567812345678")]
    with pytest.raises(FilterError, match="invalid UUID"):
        render({"field": "customer", "op": "=", "value": "not-a-uuid"})


def test_date_rejects_datetimes_and_junk() -> None:
    with pytest.raises(FilterError, match="expected an ISO date, got a datetime"):
        render({"field": "order_date", "op": "=", "value": datetime(2026, 1, 1)})
    with pytest.raises(FilterError, match="invalid ISO date"):
        render({"field": "order_date", "op": "=", "value": "yesterday"})


def test_naive_datetime_assumed_utc() -> None:
    _, params = render({"field": "created_at", "op": ">=", "value": "2026-01-05T10:00:00"})
    (bound,) = list(params.values())
    assert isinstance(bound, datetime)
    assert bound.tzinfo == UTC


def test_spec_names_never_render_into_sql() -> None:
    hostile = FilterField(name="x' OR '1'='1", column="status", custom_key=None)
    fragment = compile_filter(
        {"field": "x' OR '1'='1", "op": "=", "value": "x"},
        fields={"x' OR '1'='1": hostile},
    )
    assert fragment is not None
    sql, _ = compile_to_sql(fragment)

    assert "x' OR '1'='1" not in sql
    assert "status" in sql


def test_spec_rejects_non_identifier_storage() -> None:
    with pytest.raises(ValueError, match="must be a SQL identifier"):
        FilterField(name="evil", column="status; DROP TABLE x")
    with pytest.raises(ValueError, match="must be a SQL identifier"):
        FilterField(name="evil", column="custom", custom_key="k' OR '1")
    with pytest.raises(ValueError, match="unknown fieldtype"):
        FilterField(name="evil", column="status", fieldtype="json")  # type: ignore[arg-type]


#: Text a column can hold: anything but NUL and lone surrogates (refused, see below).
TEXT = st.characters(exclude_characters="\x00", exclude_categories=["Cs"])
PAYLOAD = st.text(TEXT, min_size=1, max_size=24)


def _wrap(payload: str) -> str:
    return f"\u27e6{payload}\u27e7"


@given(payload=PAYLOAD, op=st.sampled_from(["=", "!=", "like"]))
def test_user_text_never_lands_in_sql(payload: str, op: str) -> None:
    value = _wrap(payload)
    fragment = compile_filter({"field": "status", "op": op, "value": value}, fields=FIELDS)
    assert fragment is not None
    sql, params = compile_to_sql(fragment)

    assert value not in sql
    assert value in params.values()


@given(payloads=st.lists(PAYLOAD, min_size=1, max_size=4))
def test_user_text_lists_never_land_in_sql(payloads: list[str]) -> None:
    values = [_wrap(p) for p in payloads]
    fragment = compile_filter({"field": "status", "op": "in", "value": values}, fields=FIELDS)
    assert fragment is not None
    sql, params = compile_to_sql(fragment)

    for value in values:
        assert value not in sql
        assert value in params.values()


@given(payloads=st.lists(PAYLOAD, min_size=2, max_size=2))
def test_user_text_between_never_lands_in_sql(payloads: list[str]) -> None:
    values = [_wrap(p) for p in payloads]
    fragment = compile_filter({"field": "status", "op": "between", "value": values}, fields=FIELDS)
    assert fragment is not None
    sql, params = compile_to_sql(fragment)

    for value in values:
        assert value not in sql
        assert value in params.values()


@given(name=st.text(min_size=1, max_size=50))
def test_unknown_fields_always_rejected(name: str) -> None:
    if name in FIELDS:
        return
    with pytest.raises(FilterError):
        compile_filter({"field": name, "op": "=", "value": "x"}, fields=FIELDS)


def _scalar_values(fieldtype: FieldType) -> st.SearchStrategy[Any]:
    if fieldtype == "text":
        return st.text(TEXT, max_size=20)
    if fieldtype == "int":
        return st.one_of(
            st.integers(min_value=-(10**12), max_value=10**12),
            st.integers(min_value=-(10**12), max_value=10**12).map(str),
        )
    if fieldtype == "decimal":
        return st.one_of(
            st.integers(min_value=-(10**9), max_value=10**9),
            st.decimals(
                allow_nan=False,
                allow_infinity=False,
                min_value=-(10**9),
                max_value=10**9,
                places=4,
            ).map(str),
        )
    if fieldtype == "boolean":
        return st.booleans()
    if fieldtype == "date":
        return st.dates(min_value=date(2000, 1, 1)).map(date.isoformat)
    if fieldtype == "datetime":
        return st.datetimes(min_value=datetime(2000, 1, 1)).map(lambda moment: moment.isoformat())
    if fieldtype == "time":
        return st.times().map(lambda moment: moment.isoformat())
    return st.uuids().map(str)


def _conditions() -> st.SearchStrategy[FilterJson]:
    def for_name(name: str) -> st.SearchStrategy[FilterJson]:
        field = FIELDS[name]
        scalar_ops = (
            ["=", "!="]
            if field.fieldtype == "boolean"
            else ["=", "!=", "<", "<=", ">", ">="] + (["like"] if field.fieldtype == "text" else [])
        )
        choices: list[st.SearchStrategy[FilterJson]] = [
            st.tuples(st.sampled_from(scalar_ops), _scalar_values(field.fieldtype)).map(
                lambda pair: {"field": name, "op": pair[0], "value": pair[1]}
            ),
            st.just({"field": name, "op": "is_null"}),
            st.booleans().map(lambda flag: {"field": name, "op": "is_null", "value": flag}),
        ]
        if field.fieldtype != "boolean":
            choices.append(
                st.tuples(
                    st.sampled_from(["in", "not_in"]),
                    st.lists(_scalar_values(field.fieldtype), min_size=1, max_size=3),
                ).map(lambda pair: {"field": name, "op": pair[0], "value": pair[1]})
            )
            choices.append(
                st.lists(_scalar_values(field.fieldtype), min_size=2, max_size=2).map(
                    lambda pair: {"field": name, "op": "between", "value": pair}
                )
            )
        return st.one_of(choices)

    return st.sampled_from(sorted(FIELDS)).flatmap(for_name)


def _filter_trees() -> st.SearchStrategy[FilterJson]:
    def extend(children: st.SearchStrategy[FilterJson]) -> st.SearchStrategy[FilterJson]:
        return st.dictionaries(
            st.sampled_from(["and", "or"]),
            st.lists(children, min_size=1, max_size=3),
            min_size=1,
            max_size=1,
        )

    return st.recursive(_conditions(), extend, max_leaves=6)


@given(filter_json=_filter_trees())
def test_valid_filters_always_compile(filter_json: FilterJson) -> None:
    fragment = compile_filter(filter_json, fields=FIELDS, tenant_id=TENANT)
    assert fragment is not None
    sql, _ = compile_to_sql(fragment)
    assert sql


def _nested(levels: int) -> FilterJson:
    node: FilterJson = {"field": "status", "op": "=", "value": "x"}
    for _ in range(levels):
        node = {"and": [node]}
    return node


def test_max_depth_passes() -> None:
    assert compile_filter(_nested(MAX_DEPTH), fields=FIELDS) is not None


def test_over_max_depth_rejected() -> None:
    with pytest.raises(FilterError, match="maximum depth"):
        compile_filter(_nested(MAX_DEPTH + 1), fields=FIELDS)


def test_very_deep_payload_rejected_without_recursion_error() -> None:
    started = time.monotonic()
    with pytest.raises(FilterError, match="maximum depth"):
        compile_filter(_nested(5000), fields=FIELDS)
    assert time.monotonic() - started < 2


def _many_conditions(count: int) -> FilterJson:
    return {"and": [{"field": "status", "op": "=", "value": f"v{index}"} for index in range(count)]}


def test_max_conditions_passes() -> None:
    assert compile_filter(_many_conditions(MAX_CONDITIONS), fields=FIELDS) is not None


def test_over_max_conditions_rejected() -> None:
    with pytest.raises(FilterError, match="at most"):
        compile_filter(_many_conditions(MAX_CONDITIONS + 1), fields=FIELDS)


def test_max_in_values_passes() -> None:
    fragment = compile_filter(
        {
            "field": "status",
            "op": "in",
            "value": [f"v{index}" for index in range(MAX_IN_VALUES)],
        },
        fields=FIELDS,
    )
    assert fragment is not None


def test_over_max_in_values_rejected() -> None:
    with pytest.raises(FilterError, match="at most"):
        compile_filter(
            {
                "field": "status",
                "op": "in",
                "value": [f"v{index}" for index in range(MAX_IN_VALUES + 1)],
            },
            fields=FIELDS,
        )


def test_an_access_rule_has_no_such_size() -> None:
    many = [f"v{index}" for index in range(MAX_IN_VALUES + 1)]
    rule = {"field": "status", "op": "in", "value": many}
    for node in (_nested(MAX_DEPTH + 3), _many_conditions(MAX_CONDITIONS + 1), rule):
        assert compile_filter(node, fields=FIELDS, limited=False) is not None


def test_an_access_rule_has_an_end_too() -> None:
    with pytest.raises(FilterError, match=f"maximum depth of {MAX_RULE_DEPTH}"):
        compile_filter(_nested(5000), fields=FIELDS, limited=False)


@pytest.mark.parametrize(("op", "comparison"), [("in", "= ANY"), ("not_in", "!= ALL")])
def test_the_values_of_an_access_rule_are_one_parameter(op: str, comparison: str) -> None:
    rule = {"field": "status", "op": op, "value": ["a", "b"]}
    fragment = compile_filter(rule, fields=FIELDS, limited=False)
    assert fragment is not None
    sql, params = compile_to_sql(fragment)
    assert sql == f"status {comparison} ($1::TEXT[])"
    assert list(params.values()) == [["a", "b"]]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("status", "a\x00b"),
        ("status", "\ud800"),
        ("qty", 2**63),
        ("qty", -(2**63) - 1),
        ("qty", "9" * 5000),
        ("grand_total", "1e1000"),
        ("grand_total", "1e-1001"),
        ("grand_total", "NaN"),
        ("grand_total", "-Infinity"),
        ("created_at", "0001-01-01T00:00:00+14:00"),
        ("created_at", "9999-12-31T23:59:59-12:00"),
    ],
)
def test_values_postgres_cannot_hold_are_refused(field: str, value: Any) -> None:
    with pytest.raises(FilterError):
        render({"field": field, "op": "=", "value": value})


@pytest.mark.parametrize("value", [2**63 - 1, -(2**63), str(2**63 - 1), "+7"])
def test_whole_numbers_up_to_64_bits_are_accepted(value: Any) -> None:
    _, params = render({"field": "qty", "op": "=", "value": value})
    assert list(params.values()) == [int(value)]


@pytest.mark.parametrize(("pattern", "valid"), [("a\\", False), ("\\\\", True), ("\\\\\\", False)])
def test_like_needs_a_character_after_a_backslash(pattern: str, valid: bool) -> None:
    condition = {"field": "status", "op": "like", "value": pattern}
    if valid:
        assert list(render(condition)[1].values()) == [pattern]
        return
    with pytest.raises(FilterError, match="single backslash"):
        render(condition)


def test_coerce_value_names_the_field() -> None:
    assert coerce_value("7", "int", name="cursor") == 7
    with pytest.raises(FilterError) as refused:
        coerce_value("a\x00b", "text", name="q")
    assert [problem["field"] for problem in refused.value.field_errors] == ["q"]
