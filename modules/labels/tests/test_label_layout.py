"""The layout step: anchors, fitting text, barcodes in whole dots, warnings."""

from __future__ import annotations

import time
from typing import Any

import pytest
from erp_labels.fonts import MM_PER_POINT, text_width
from erp_labels.layout import DOTS_PER_MM, Label, Rect, Text, layout_label
from labels_helpers import definition, stock


def lay_out(element: dict[str, Any], value: str = "", *, size: Any = None, **kwargs: Any) -> Label:
    template = definition({"id": "it", **element})
    return layout_label(template, size or stock(50, 30), {"it": value}, **kwargs)


def lines(label: Label) -> list[str]:
    return [item.text for group in label.groups for item in group if isinstance(item, Text)]


def codes(label: Label) -> list[tuple[str, str]]:
    return [(issue.code, issue.level) for issue in label.issues]


BOX = {"type": "box", "width": 10, "height": 6, "x": 2, "y": 1}


@pytest.mark.parametrize("size", [(50, 30), (100, 50), (32, 25)])
@pytest.mark.parametrize(
    ("anchor_x", "left"),
    [
        ("left", lambda w: 2),
        ("center", lambda w: (w - 10) / 2 + 2),
        ("right", lambda w: w - 12),
    ],
)
@pytest.mark.parametrize(
    ("anchor_y", "top"),
    [("top", lambda h: 1), ("middle", lambda h: (h - 6) / 2 + 1), ("bottom", lambda h: h - 7)],
)
def test_anchor_holds_on_every_size(
    size: tuple[int, int], anchor_x: str, left: Any, anchor_y: str, top: Any
) -> None:
    label = lay_out({**BOX, "anchor_x": anchor_x, "anchor_y": anchor_y}, size=stock(*size))
    frame = label.groups[0][0]
    assert isinstance(frame, Rect)
    assert (frame.x, frame.y, frame.width) == (
        pytest.approx(left(size[0])),
        pytest.approx(top(size[1])),
        10,
    )


def test_stretch_keeps_both_margins() -> None:
    element = {
        "type": "box",
        "anchor_x": "stretch",
        "anchor_y": "stretch",
        "x": 2,
        "margin_end_x": 3,
        "y": 1,
        "margin_end_y": 4,
        "thickness": 0.5,
    }
    for width, height in ((50, 30), (100, 150)):
        top, bottom, left, right = lay_out(element, size=stock(width, height)).groups[0]
        assert isinstance(top, Rect)
        assert isinstance(bottom, Rect)
        assert isinstance(right, Rect)
        assert (top.x, top.y, top.width) == (2, 1, width - 5)
        assert bottom.y + bottom.height == pytest.approx(height - 4)
        assert right.x + right.width == pytest.approx(width - 3)
        assert isinstance(left, Rect)
        assert left.height == height - 5


def test_landscape_lays_out_on_the_turned_label() -> None:
    label = lay_out(BOX, size=stock(30, 50, orientation="landscape"))
    assert (label.width, label.height) == (50, 30)


def test_line_follows_its_longer_side() -> None:
    [[across]] = lay_out({"type": "line", "width": 20, "thickness": 0.4}).groups
    [[down]] = lay_out({"type": "line", "height": 20, "thickness": 0.4}).groups
    assert isinstance(across, Rect)
    assert (across.width, across.height) == (20, 0.4)
    assert isinstance(down, Rect)
    assert (down.width, down.height) == (0.4, 20)


FIELD = {"type": "field", "value": "doc.name", "width": 30, "height": 12, "font_size": 12}


def test_text_that_fits_keeps_its_size() -> None:
    label = lay_out({**FIELD, "min_font_size": 6}, "Csavar")
    [[text]] = label.groups
    assert isinstance(text, Text)
    assert (text.size, text.x, codes(label)) == (12, 0, [])


def test_long_text_shrinks_until_it_fits() -> None:
    value = "Hatlapfejű csavar M8"
    label = lay_out({**FIELD, "min_font_size": 5}, value)
    [[text]] = label.groups
    assert isinstance(text, Text)
    assert 5 <= text.size < 12
    assert text_width(value, bold=False) * text.size * MM_PER_POINT <= 30.01
    # The next larger step would not fit, so it is not smaller than needed.
    assert text_width(value, bold=False) * (text.size + 0.5) * MM_PER_POINT > 30
    assert codes(label) == []


def test_text_without_shrinking_is_cut_and_reported() -> None:
    label = lay_out(FIELD, "Hatlapfejű csavar, horganyzott")
    assert codes(label) == [("overflow", "warning")]
    [line] = lines(label)
    assert line.endswith("…")
    assert line.startswith("Hatlapfejű")
    assert text_width(line, bold=False) * 12 * MM_PER_POINT <= 30.01


def test_text_wraps_at_words() -> None:
    label = lay_out({**FIELD, "wrap": True}, "Hatlapfejű csavar")
    assert lines(label) == ["Hatlapfejű", "csavar"]
    assert codes(label) == []
    first, second = (item for group in label.groups for item in group)
    assert isinstance(first, Text)
    assert isinstance(second, Text)
    assert second.baseline > first.baseline


def test_line_breaks_of_the_value_are_kept() -> None:
    element = {**FIELD, "wrap": True, "height": 25}
    assert lines(lay_out(element, "egy\nkettő három")) == ["egy", "kettő három"]


def test_words_go_on_behind_the_rest_of_a_broken_one() -> None:
    label = lay_out({**FIELD, "wrap": True, "height": 25}, "M" * 10 + " alma")
    assert lines(label) == ["M" * 8, "MM alma"]


def test_max_lines_limits_and_reports() -> None:
    element = {**FIELD, "wrap": True, "height": 25}
    value = "egy kettő három négy öt hat hét nyolc kilenc tíz"
    assert len(lines(lay_out(element, value))) > 2
    label = lay_out({**element, "max_lines": 2}, value)
    assert len(lines(label)) == 2
    assert lines(label)[-1].endswith("…")
    assert codes(label) == [("overflow", "warning")]


def test_word_shrinks_before_it_breaks() -> None:
    element = {**FIELD, "wrap": True, "width": 17, "min_font_size": 5}
    assert lines(lay_out(element, "CSAV-M8X40-ZN")) == ["CSAV-M8X40-ZN"]
    # Without a smaller size it has to break, and nothing gets lost.
    assert "".join(lines(lay_out({**element, "min_font_size": None}, "CSAV-M8X40-ZN"))) == (
        "CSAV-M8X40-ZN"
    )


@pytest.mark.parametrize(("align", "share"), [("left", 0), ("center", 0.5), ("right", 1)])
def test_text_alignment(align: str, share: float) -> None:
    [[text]] = lay_out({**FIELD, "align": align}, "db").groups
    assert isinstance(text, Text)
    free = 30 - text_width("db", bold=False) * 12 * MM_PER_POINT
    assert text.x == pytest.approx(free * share)


@pytest.mark.parametrize(
    "value", ["alma " * 20_000, "W" * 100_000, "a\n" * 50_000], ids=["words", "word", "lines"]
)
@pytest.mark.parametrize("wrap", [False, True])
def test_huge_text_is_cut_quickly(value: str, wrap: bool) -> None:
    started = time.perf_counter()
    label = lay_out({**FIELD, "wrap": wrap, "min_font_size": 5}, value)
    assert time.perf_counter() - started < 1
    assert ("overflow", "warning") in codes(label)
    assert lines(label)[-1].endswith("…")
    assert sum(map(len, lines(label))) < 500


def test_text_beyond_the_limit_is_reported_even_if_the_rest_fits() -> None:
    label = lay_out({**FIELD, "wrap": True, "height": 25}, "Csavar" + " " * 3000 + "M8")
    assert lines(label) == ["Csavar…"]
    assert codes(label) == [("overflow", "warning")]
    assert codes(lay_out(FIELD, " " * 3000 + "M8")) == [("overflow", "warning")]


def test_missing_glyph_is_reported() -> None:
    label = lay_out(FIELD, "茶 ő")
    assert codes(label) == [("missing_glyph", "warning")]
    assert label.issues[0].params == {"characters": "茶"}


def test_control_characters_never_reach_the_label() -> None:
    assert lines(lay_out(FIELD, "a\x00b\x1bc\u202ed\te")) == ["abcd e"]


@pytest.mark.parametrize("place", [{"x": 45}, {"x": -1}, {"y": 25}, {"y": -1}])
def test_element_beyond_the_edge_is_reported(place: dict[str, float]) -> None:
    assert codes(lay_out({**BOX, "x": 40, "y": 24})) == []
    assert codes(lay_out({**BOX, **place})) == [("outside_label", "warning")]


CODE = {"type": "barcode", "symbology": "code128", "value": "doc.name", "height": 10}


@pytest.mark.parametrize("dpi", [203, 300])
def test_bars_are_whole_dots(dpi: int) -> None:
    scale = DOTS_PER_MM[dpi]
    label = lay_out({**CODE, "x": 1.03, "width": 47}, "ITEM-00042", dots_per_mm=scale)
    bars = [item for item in label.groups[0] if isinstance(item, Rect)]
    narrow = min(bar.width * scale for bar in bars)
    for bar in bars:
        assert bar.x * scale == pytest.approx(round(bar.x * scale), abs=1e-6)
        assert bar.width / (narrow / scale) == pytest.approx(round(bar.width * scale / narrow))
    assert narrow == pytest.approx(round(narrow))


def test_quiet_zone_stays_inside_the_box() -> None:
    label = lay_out({**CODE, "x": 5, "width": 40}, "ITEM-00042")
    bars = [item for item in label.groups[0] if isinstance(item, Rect)]
    module = min(bar.width for bar in bars)
    assert min(bar.x for bar in bars) >= 5 + 10 * module - 1e-6
    assert max(bar.x + bar.width for bar in bars) <= 45 - 10 * module + 1e-6


@pytest.mark.parametrize(
    ("symbology", "value", "enough", "small"),
    [
        ("code128", "ITEM-00042", 35, 30),
        ("ean13", "5901234123457", 30, 25),
        ("qr", "ITEM-00042", 10, 7),
        ("datamatrix", "ITEM-00042", 6, 4),
    ],
)
def test_code_too_small_to_scan_is_reported(
    symbology: str, value: str, enough: float, small: float
) -> None:
    element = {**CODE, "symbology": symbology}
    assert codes(lay_out({**element, "width": enough}, value)) == []
    assert codes(lay_out({**element, "width": small}, value)) == [("barcode_too_small", "warning")]


def test_low_bars_are_reported() -> None:
    label = lay_out({**CODE, "width": 48, "height": 6}, "ITEM-1")
    assert codes(label) == [("barcode_too_small", "warning")]


def test_code_without_room_is_an_error() -> None:
    label = lay_out({**CODE, "width": 5}, "ITEM-00042", dots_per_mm=8.0)
    assert codes(label) == [("barcode_does_not_fit", "error")]
    assert label.groups == ()


def test_bad_and_empty_values() -> None:
    ean = {**CODE, "symbology": "ean13", "width": 40}
    assert codes(lay_out(ean, "5901234123450")) == [("ean13_check_digit", "error")]
    assert codes(lay_out(ean, "")) == [("barcode_empty", "warning")]


def test_text_below_the_bars_can_be_left_out() -> None:
    assert lines(lay_out({**CODE, "width": 48}, "ITEM-1")) == ["ITEM-1"]
    assert lines(lay_out({**CODE, "width": 48, "show_text": False}, "ITEM-1")) == []
