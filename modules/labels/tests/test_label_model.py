"""Stock measures, template rules, and a tenant's changes on shipped templates."""

from __future__ import annotations

from typing import Any

import pytest
from erp_core import errors
from erp_labels.model import (
    Layer,
    apply_layer,
    definition_for_size,
    diff_layer,
    localize,
    parse_definition,
    parse_layer,
)
from labels_helpers import a4_grid, definition, stock

NAME = {"id": "name", "type": "field", "value": "doc.name", "width": 20, "height": 5}
CODE = {
    "id": "code",
    "type": "barcode",
    "symbology": "qr",
    "value": "doc.name",
    "width": 10,
    "height": 10,
}


def test_sheet_grid_must_fit_the_page() -> None:
    assert a4_grid().per_sheet == 21
    with pytest.raises(errors.ValidationError, match="the sheet is 210 mm wide"):
        a4_grid(columns=4)
    with pytest.raises(errors.ValidationError, match="the sheet is 297 mm high"):
        a4_grid(rows=8)
    with pytest.raises(errors.ValidationError, match=r"the sheet is 279\.4 mm high"):
        a4_grid(page_size="Letter")


def test_labels_on_a_sheet_must_not_overlap() -> None:
    with pytest.raises(errors.ValidationError, match="horizontal pitch"):
        a4_grid(pitch_x_mm=60)
    with pytest.raises(errors.ValidationError, match="vertical pitch"):
        a4_grid(pitch_y_mm=37)


HEIGHT = "stock_sheet_height"


@pytest.mark.parametrize(
    ("make", "problem"),
    [
        (lambda: a4_grid(columns=4), ("columns", "stock_sheet_width")),
        (lambda: a4_grid(columns=1, margin_left_mm=150), ("width_mm", "stock_sheet_width")),
        (lambda: a4_grid(rows=8), ("rows", HEIGHT)),
        (lambda: stock(63, 99, kind="sheet", margin_top_mm=199), ("height_mm", HEIGHT)),
        (lambda: a4_grid(pitch_x_mm=60), ("pitch_x_mm", "stock_pitch_x")),
        (lambda: a4_grid(pitch_y_mm=37), ("pitch_y_mm", "stock_pitch_y")),
        (lambda: stock(100, 25, columns=3), ("columns", "stock_roll_width")),
        (lambda: stock(301, 25), ("width_mm", "at_most")),
        (lambda: stock(50, 4), ("height_mm", "at_least")),
    ],
)  # fmt: skip
def test_wrong_measure_is_reported_at_its_field(make: Any, problem: tuple[str, str]) -> None:
    with pytest.raises(errors.ValidationError) as caught:
        make()
    [found] = caught.value.field_errors
    assert (found["field"], found["code"]) == (problem[0], f"labels.error.{problem[1]}")


def test_roll_width_counts_columns_and_gaps() -> None:
    assert stock(32, 25, columns=3, gap_mm=2).roll_width == 100
    with pytest.raises(errors.ValidationError, match="300 mm wide"):
        stock(100, 25, columns=3, gap_mm=2)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"value": "doc.name +"}, "invalid expression"),
        ({"font_size": 8, "min_font_size": 9}, "must not be larger"),
        ({"colour": "red"}, "Extra inputs"),
        ({"id": "Név"}, "lower-case"),
    ],
)
def test_bad_element_is_refused(change: dict[str, Any], message: str) -> None:
    with pytest.raises(errors.ValidationError, match=message):
        definition({**NAME, **change})


def test_bad_definition_is_refused() -> None:
    with pytest.raises(errors.ValidationError, match="used twice: name"):
        definition(NAME, NAME)
    with pytest.raises(errors.ValidationError, match="no element 'other'"):
        definition(NAME, sizes={"50x30": {"other": {"x": 1}}})
    with pytest.raises(errors.ValidationError, match="must look like 50x30"):
        definition(NAME, sizes={"small": {"name": {"x": 1}}})
    for fixed in ({"id": "other"}, {"type": "text"}):
        with pytest.raises(errors.ValidationError, match="id and type of 'name' are fixed"):
            definition(NAME, sizes={"50x30": {"name": fixed}})
    # An override is checked like the element itself.
    with pytest.raises(errors.ValidationError, match="font_size"):
        definition(NAME, sizes={"50x30": {"name": {"font_size": "big"}}})


def test_size_override_applies_to_that_size_only() -> None:
    template = definition(
        NAME, CODE, sizes={"63.5x38.1": {"name": {"x": 9}, "code": {"hidden": True}}}
    )
    [name] = definition_for_size(template, 63.5, 38.1)
    assert (name.id, name.x, name.width) == ("name", 9, 20)
    assert [e.x for e in definition_for_size(template, 50, 30)] == [0, 0]


def test_layer_holds_only_the_differences() -> None:
    base = definition(NAME, CODE, sizes={"50x30": {"name": {"x": 1}}})
    edited = definition(
        {**NAME, "x": 3},
        CODE,
        {"id": "extra", "type": "line", "width": 5},
        quantity="doc.qty",
        sizes={"50x30": {"name": {"x": 2}}, "40x20": {"code": {"width": 8}}},
    )
    layer = diff_layer(base, edited)
    assert layer.model_dump(exclude_defaults=True) == {
        "quantity": "doc.qty",
        "elements": {"name": {"x": 3}},
        "add": [{"id": "extra", "type": "line", "width": 5}],
        "sizes": {"40x20": {"code": {"width": 8}}, "50x30": {"name": {"x": 2}}},
    }
    merged, orphans = apply_layer(base, layer)
    assert merged == edited
    assert orphans == []


def test_update_of_the_shipped_template_reaches_the_tenant() -> None:
    layer = diff_layer(definition(NAME, CODE), definition({**NAME, "x": 3}, CODE))
    updated = definition({**NAME, "bold": True, "x": 1}, {**CODE, "width": 15})
    merged, _ = apply_layer(updated, layer)
    name, code = merged.elements
    assert (name.x, name.bold, code.width) == (3, True, 15)


def test_removed_shipped_element_is_hidden_not_lost() -> None:
    base = definition(NAME, CODE)
    merged, _ = apply_layer(base, diff_layer(base, definition(NAME)))
    assert [e.id for e in merged.elements] == ["name", "code"]
    assert [e.id for e in definition_for_size(merged, 50, 30)] == ["name"]


def test_change_can_clear_a_shipped_value() -> None:
    base = definition({**NAME, "min_font_size": 5}, quantity="doc.qty", rows="lines")
    merged, _ = apply_layer(base, diff_layer(base, definition(NAME)))
    assert merged == definition(NAME)


def test_changes_to_a_dropped_element_are_reported_and_ignored() -> None:
    layer = Layer(elements={"gone": {"x": 1}}, sizes={"50x30": {"gone": {"x": 2}}})
    merged, orphans = apply_layer(definition(NAME), layer)
    assert merged == definition(NAME)
    assert orphans == ["gone"]


def test_new_shipped_element_wins_over_a_tenants_with_the_same_id() -> None:
    layer = parse_layer({"add": [{**NAME, "id": "code"}]})
    merged, orphans = apply_layer(definition(NAME, CODE), layer)
    assert merged == definition(NAME, CODE)
    assert orphans == ["code"]


def test_localized_text() -> None:
    text = {"en": "Batch", "hu": "Tétel"}
    assert [localize(text, tag) for tag in ("hu", "hu-HU", "de")] == ["Tétel", "Tétel", "Batch"]
    assert localize("LOT", "hu") == "LOT"
    with pytest.raises(errors.ValidationError, match="language code"):
        parse_definition({"elements": [{"id": "t", "type": "text", "text": {"magyar": "x"}}]})
