"""Naming series rendering and parsing (pure unit tests; allocation needs a live DB)."""

from __future__ import annotations

import pytest
from erp_core import errors
from erp_core.naming import (
    counter_key,
    is_fixed_series,
    parse_series,
    render_series,
    validate_naming_rule,
)


def test_comp_series_zero_pads_to_five() -> None:
    assert render_series("COMP-.#####", 7, year=2026) == "COMP-00007"


def test_so_series_fills_year_and_counter() -> None:
    assert render_series("SO-.YYYY.-.#####", 7, year=2026) == "SO-2026-00007"


def test_counter_wider_than_run_keeps_all_digits() -> None:
    assert render_series("COMP-.###", 12345, year=2026) == "COMP-12345"


def test_first_value_starts_at_one() -> None:
    assert render_series("CUST-.#####", 1, year=2026) == "CUST-00001"


def test_series_without_placeholder_is_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("COMP-NOSEQ", 1, year=2026)


def test_negative_value_is_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("COMP-.#####", -1, year=2026)


# ---------------------------------------------------------------------------
# Date tokens (issue #27)
# ---------------------------------------------------------------------------


def test_two_digit_year_month_and_day_tokens() -> None:
    assert render_series("SO-.YY.MM.DD.-.#####", 7, year=2026, month=3, day=5) == "SO-260305-00007"


def test_month_and_day_default_to_current_utc_date() -> None:
    rendered = render_series("SO-.YYYY.MM.DD.-.#####", 1, year=2026)
    assert rendered.startswith("SO-2026")
    assert rendered.endswith("-00001")


def test_date_tokens_must_be_whole_parts() -> None:
    # "MM" inside literal text stays literal; only a whole ".MM." part is a token.
    assert render_series("COMM-.#####", 1, year=2026) == "COMM-00001"
    assert render_series("so-.yyyy.-.#####", 1, year=2026) == "so-yyyy-00001"


def test_out_of_range_date_parts_are_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("SO-.YYYY.MM.-.#####", 1, year=2026, month=13)
    with pytest.raises(errors.ValidationError):
        render_series("SO-.YYYY.MM.-.#####", 1, year=2026, month=0)


# ---------------------------------------------------------------------------
# Counter keys and period resets (issue #27)
# ---------------------------------------------------------------------------


def test_counter_key_restarts_yearly() -> None:
    assert counter_key("SO-.YYYY.-.#####", year=2025) == "SO-2025-"
    assert counter_key("SO-.YYYY.-.#####", year=2026) == "SO-2026-"


def test_counter_key_restarts_monthly() -> None:
    assert counter_key("INV-.YYYY.MM.-.####", year=2026, month=3) == "INV-202603-"
    assert counter_key("INV-.YYYY.MM.-.####", year=2026, month=4) == "INV-202604-"


def test_counter_key_includes_field_values() -> None:
    key = counter_key("SO-{customer}-.#####", year=2026, fields={"customer": "ACME"})
    assert key == "SO-ACME-"


# ---------------------------------------------------------------------------
# {field} references (issue #27)
# ---------------------------------------------------------------------------


def test_field_reference_renders_document_value() -> None:
    assert (
        render_series("SO-{customer}-.#####", 3, year=2026, fields={"customer": "ACME"})
        == "SO-ACME-00003"
    )


def test_unknown_field_names_the_field() -> None:
    with pytest.raises(errors.ValidationError, match="customer"):
        render_series("SO-{customer}-.#####", 1, year=2026, fields={})
    with pytest.raises(errors.ValidationError, match="customer"):
        render_series("SO-{customer}-.#####", 1, year=2026, fields=None)


def test_empty_field_value_is_rejected() -> None:
    with pytest.raises(errors.ValidationError, match="customer"):
        render_series("SO-{customer}-.#####", 1, year=2026, fields={"customer": "  "})
    with pytest.raises(errors.ValidationError, match="customer"):
        render_series("SO-{customer}-.#####", 1, year=2026, fields={"customer": None})


def test_non_string_field_values_render() -> None:
    assert render_series("LOT-{shift}-.#####", 1, year=2026, fields={"shift": 3}) == "LOT-3-00001"


# ---------------------------------------------------------------------------
# Hostile and malformed input (issue #27)
# ---------------------------------------------------------------------------


def test_nested_braces_are_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("SO-{{customer}}-.#####", 1, year=2026)


def test_unclosed_brace_is_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("SO-{customer-.#####", 1, year=2026)


def test_invalid_field_names_are_rejected() -> None:
    for bad in ("{}", "{a-b}", "{a b}", "{a.b}"):
        with pytest.raises(errors.ValidationError):
            render_series(f"SO-{bad}-.#####", 1, year=2026)


def test_very_long_series_is_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("A" * 300 + "-.#####", 1, year=2026)


def test_two_counters_are_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("SO-.###.-.#####", 1, year=2026)


def test_absurdly_wide_counter_is_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("SO-." + "#" * 25, 1, year=2026)


def test_sql_characters_are_literal_text() -> None:
    assert render_series("'; DROP TABLE--.#####", 1, year=2026) == "'; DROP TABLE--00001"


def test_empty_series_and_blank_series_are_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("", 1, year=2026)
    with pytest.raises(errors.ValidationError):
        render_series("   ", 1, year=2026)


def test_doubled_dots_are_tolerated_like_v0() -> None:
    assert render_series("A..B-.#####", 1, year=2026) == "AB-00001"


def test_non_integer_counter_value_is_rejected() -> None:
    with pytest.raises(errors.ValidationError):
        render_series("COMP-.#####", True, year=2026)
    with pytest.raises(errors.ValidationError):
        render_series("COMP-.#####", "7", year=2026)  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# Rule validation and pattern parsing (issue #27)
# ---------------------------------------------------------------------------


def test_parse_is_cached_and_immutable() -> None:
    first = parse_series("SO-.YYYY.-.#####")
    assert parse_series("SO-.YYYY.-.#####") is first
    assert first.counter_width == 5
    assert first.field_names == ()


def test_parse_records_field_names() -> None:
    pattern = parse_series("SO-{customer}-{site}-.#####")
    assert pattern.field_names == ("customer", "site")


def test_validate_rule_accepts_gap_free() -> None:
    rule = validate_naming_rule({"series": "SO-.YYYY.-.#####", "gap_free": True}, source="test")
    assert rule.series == "SO-.YYYY.-.#####"
    assert rule.gap_free is True


def test_validate_rule_defaults_gap_free_to_false() -> None:
    rule = validate_naming_rule({"series": "COMP-.#####"}, source="test")
    assert rule.gap_free is False


def test_validate_rule_rejects_bad_shapes() -> None:
    with pytest.raises(errors.ValidationError):
        validate_naming_rule(None, source="test")
    with pytest.raises(errors.ValidationError):
        validate_naming_rule({}, source="test")
    with pytest.raises(errors.ValidationError):
        validate_naming_rule({"series": "COMP-.#####", "gap_free": "yes"}, source="test")
    with pytest.raises(errors.ValidationError):
        validate_naming_rule(
            {"series": "COMP-.#####", "bogus": 1},
            source="test",
        )
    with pytest.raises(errors.ValidationError, match="test"):
        validate_naming_rule({"series": "NO-COUNTER"}, source="test")


def test_is_fixed_series_accepts_literals_only() -> None:
    assert is_fixed_series("T37-SETTINGS") is True
    assert is_fixed_series("Company HQ") is True
    assert is_fixed_series("SO-.YYYY.-.#####") is False  # date part
    assert is_fixed_series("COMP-.#####") is False  # counter
    assert is_fixed_series("CUST-{territory}") is False  # field reference
    assert is_fixed_series("") is False
    assert is_fixed_series(42) is False  # type: ignore[arg-type]
