"""Pure compliance unit tests (issue #71): no database needed.

Pins the lossless NDJSON encoder and the audit-scrub marker computation
directly: the row-iteration crash went unnoticed for the same reason
(only covered through integration paths), so these pin the units.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from compliance_testkit import at_most
from erp_compliance.anonymize import EntityPersonals, PersonalColumn, PersonalCustom, _scrub_markers
from erp_compliance.common import jsonable
from erp_compliance.known_values import KnownValues, words


def test_jsonable_is_lossless() -> None:
    """Decimals stay exact strings, arrays stay arrays, jsonb parses."""
    assert jsonable(None, "text") is None
    assert jsonable(True, "check") is True
    assert jsonable(7, "int") == 7
    assert jsonable(1.5, "decimal") == 1.5
    # A Decimal never survives a float round trip: exact string instead.
    assert jsonable(Decimal("12345678901234567.89"), "numeric") == "12345678901234567.89"
    assert jsonable(UUID("12345678-1234-5678-1234-567812345678"), "uuid") == (
        "12345678-1234-5678-1234-567812345678"
    )
    assert jsonable(date(2020, 1, 2), "date") == "2020-01-02"
    assert jsonable(datetime(2020, 1, 2, 3, 4, 5), "datetime") == "2020-01-02T03:04:05"
    assert jsonable(b"\x00\x01", "bytea") == {"$bytes_base64": "AAE="}
    # Arrays stay arrays (elements encode recursively).
    assert jsonable(["a", Decimal("1.5")], "text[]") == ["a", "1.5"]
    assert jsonable({"n": 1}, "jsonb") == {"n": 1}
    # jsonb arrives as str (no asyncpg codec): parsed, not double-encoded.
    assert jsonable('{"a": 1}', "jsonb") == {"a": 1}
    assert jsonable('["x", 2]', "jsonb") == ["x", 2]
    assert jsonable("not json", "jsonb") == "not json"
    # Plain text is never parsed, even when it looks like JSON.
    assert jsonable('{"a": 1}', "text") == '{"a": 1}'
    assert jsonable("anything", None) == "anything"


def _personals() -> EntityPersonals:
    return EntityPersonals(
        schema="t71",
        table="person",
        columns=(
            PersonalColumn(
                name="email", field_type="data", nullable=True, unique=False, options={}
            ),
            PersonalColumn(name="code", field_type="data", nullable=False, unique=True, options={}),
            PersonalColumn(
                name="friend", field_type="link", nullable=False, unique=False, options={}
            ),
        ),
        custom=(PersonalCustom(name="nickname", nullable=True, field_type="data"),),
        skipped=("lines",),
        live_custom={"nickname": None},
    )


def test_scrub_markers_cover_unwritten_fields() -> None:
    """Every personal field gets a marker, rewritten or not.

    The scrub history fix: a row whose values were already NULL (or
    cleared earlier) contributes no ``used`` entries, yet its audit
    history must still scrub to NULLs and per-row markers.
    """
    personals = _personals()
    columns, custom = _scrub_markers("row-1", personals, {})
    assert columns == {"email": None, "code": columns["code"]}
    assert isinstance(columns["code"], str)
    assert columns["code"].startswith("redacted-")
    assert custom == {"nickname": None}
    # A rewritten unique marker is reused verbatim, never recomputed.
    columns2, _ = _scrub_markers("row-1", personals, {"code": "redacted-abc123"})
    assert columns2["code"] == "redacted-abc123"
    assert columns2["email"] is None
    # Skipped types (links, virtuals) never enter the maps.
    assert "friend" not in columns2
    assert "lines" not in columns2
    # Markers are row-stable: the scrub reproduces the written value.
    again, _ = _scrub_markers("row-1", personals, {})
    assert again["code"] == columns["code"]


def test_a_long_text_of_short_words_is_searched_at_once() -> None:
    """Every run of its words was a text of its own: 4 KB took seconds."""
    record = UUID(int=1)
    known = KnownValues([(record, "given", "a " * 15 + "b"), (record, "town", "Li")])
    with at_most(5):
        assert known.named_in("given", words("a " * 100_000)) == []
        assert known.named_in("town", words("a " * 100_000 + "Li")) == [" li "]


def test_names_are_found_whole_and_the_longest_first() -> None:
    record = UUID(int=1)
    known = KnownValues([(record, "given", text) for text in ("Li", "Li Wu", "5", "12", "123")])
    assert known.named_in("given", words("Li Wu, Oliver")) == [" li wu ", " li "]
    assert known.named_in("given", words("Top 5, 12 and 123")) == [" 123 "]
    assert known.named_in("given", words("Lime")) == []
    assert known.named_in("given", words("wu")) == [" wu "]
