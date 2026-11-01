"""Real-code tests (issue #91 review): Code 128 and QR Model 2.

The ``barcode`` filter emits genuine Code 128 (ISO/IEC 15417, automatic
subsets, check digit, stop pattern) and ``qrcode`` genuine QR Model 2
matrices (``segno``, selectable error correction). These tests pin both
with known-answer vectors from the standards and prove scannability by
decoding the rendered SVG geometry back with ``zxing-cpp`` (test-only):
``decode(render(x)) == x``. Adversarial cases (markup, over-long input)
stay beside the happy paths so a regression in either direction fails.
"""

from __future__ import annotations

import re

import pytest
import zxingcpp
from erp_printing.sandbox import PrintTemplateError, render_html
from erp_printing.sanitize import sanitize_pdf_html, sanitize_preview_html

_QR_CELL = 4
_CODE128_MODULE = 2
_CODE128_QUIET = 10


def _svg_rects(svg: str) -> list[tuple[int, int, int, int]]:
    """Every ``<rect>`` as ``(x, y, width, height)`` integers."""
    return [
        (int(x), int(y), int(width), int(height))
        for x, y, width, height in re.findall(
            r'<rect x="(\d+)" y="(\d+)" width="(\d+)" height="(\d+)"', svg
        )
    ]


def _svg_viewbox(svg: str) -> tuple[int, int]:
    match = re.search(r'viewBox="0 0 (\d+) (\d+)"', svg)
    assert match is not None, "SVG has no viewBox"
    return int(match.group(1)), int(match.group(2))


def _barcode_pattern(svg: str) -> str:
    """Module string of a Code 128 SVG (quiet zone stripped)."""
    width, _height = _svg_viewbox(svg)
    dark = {
        x // _CODE128_MODULE for x, y, w, _h in _svg_rects(svg) if w == _CODE128_MODULE and y == 0
    }
    modules = width // _CODE128_MODULE
    pattern = "".join("1" if col in dark else "0" for col in range(modules))
    return pattern[_CODE128_QUIET : modules - _CODE128_QUIET]


def _decode_barcode_svg(svg: str) -> list[str]:
    """Decode a Code 128 SVG by rasterizing its modules (no imaging dep)."""
    width, _height = _svg_viewbox(svg)
    dark = {
        x // _CODE128_MODULE for x, y, w, _h in _svg_rects(svg) if w == _CODE128_MODULE and y == 0
    }
    modules = width // _CODE128_MODULE
    scale, image_height = 2, 100
    raster_width = modules * scale
    buf = bytearray([255]) * (raster_width * image_height)
    for col in range(modules):
        value = 0 if col in dark else 255
        for px in range(col * scale, col * scale + scale):
            for py in range(image_height):
                buf[py * raster_width + px] = value
    # The view borrows the bytes: keep them alive through the call.
    data = bytes(buf)
    view = zxingcpp.ImageView(data, raster_width, image_height, zxingcpp.ImageFormat.Lum)
    return [
        result.text
        for result in zxingcpp.read_barcodes(view, formats=zxingcpp.BarcodeFormat.Code128)
    ]


def _qr_grid(svg: str) -> tuple[set[tuple[int, int]], int]:
    """Dark modules of a QR SVG as ``(col, row)`` grid cells plus the span."""
    width, _height = _svg_viewbox(svg)
    span = width // _QR_CELL
    dark = {
        (x // _QR_CELL, y // _QR_CELL)
        for x, y, w, h in _svg_rects(svg)
        if w == _QR_CELL and h == _QR_CELL
    }
    return dark, span


def _rasterize_qr(dark: set[tuple[int, int]], span: int) -> tuple[bytes, int]:
    """Average-pool a QR grid raster to what the detector reads reliably."""
    pixels = span * _QR_CELL
    buf = bytearray([255]) * (pixels * pixels)
    for row in range(span):
        for col in range(span):
            value = 0 if (col, row) in dark else 255
            for dy in range(_QR_CELL):
                for dx in range(_QR_CELL):
                    buf[(row * _QR_CELL + dy) * pixels + col * _QR_CELL + dx] = value
    while pixels > 180:
        pooled = pixels // 2
        down = bytearray([255]) * (pooled * pooled)
        for y in range(pooled):
            for x in range(pooled):
                total = (
                    buf[(2 * y) * pixels + 2 * x]
                    + buf[(2 * y) * pixels + 2 * x + 1]
                    + buf[(2 * y + 1) * pixels + 2 * x]
                    + buf[(2 * y + 1) * pixels + 2 * x + 1]
                )
                down[y * pooled + x] = 0 if total < 510 else 255
        buf, pixels = down, pooled
    return bytes(buf), pixels


def _decode_qr_svg(svg: str) -> list[str]:
    """Decode a QR SVG by rasterizing its grid (no imaging dep)."""
    dark, span = _qr_grid(svg)
    # The view borrows the bytes: keep them alive through the call.
    data, pixels = _rasterize_qr(dark, span)
    view = zxingcpp.ImageView(data, pixels, pixels, zxingcpp.ImageFormat.Lum)
    return [result.text for result in zxingcpp.read_barcodes(view)]


def _finder_cells(origin_col: int, origin_row: int) -> set[tuple[int, int]]:
    """The 7x7 finder pattern (edge ring plus 3x3 core) at an origin."""
    return {
        (origin_col + dc, origin_row + dr)
        for dr in range(7)
        for dc in range(7)
        if dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4)
    }


# --------------------------------------------------------------------------
# Code 128 known answers (hand-checked against ISO/IEC 15417)
# --------------------------------------------------------------------------


def test_code128_short_ascii_module_string() -> None:
    """``A``: Start-B + ``A`` + check + stop, verified symbol by symbol.

    Start-B is 104, ``A`` is Code-B 33, and the check is
    ``(104 + 1 * 33) % 103 = 34`` — so the symbol sequence is
    ``104, 33, 34, stop``, each 11 modules with a 13-module stop.
    """
    svg = render_html("{{ 'A'|barcode }}", {"doc": {}})
    assert (
        _barcode_pattern(svg) == "11010010000"  # Start-B (104)
        "10100011000"  # 'A' (Code-B 33)
        "10001011000"  # check (34)
        "11000111010"  # stop
        "11"  # stop termination
    )


def test_code128_digits_use_subset_c_with_check_44() -> None:
    """``123456`` packs digit pairs (subset C) with check digit 44.

    Start-C is 105 and the pairs are 12/34/56, so the check is
    ``(105 + 1*12 + 2*34 + 3*56) % 103 = 353 % 103 = 44`` — a subset-B
    encoding would pick six symbols with check 16 instead, so the
    68-module length alone proves subset C.
    """
    svg = render_html("{{ '123456'|barcode }}", {"doc": {}})
    pattern = _barcode_pattern(svg)
    assert len(pattern) == 11 * 5 + 13  # start + 3 pairs + check + stop
    assert pattern.startswith("11010011100")  # Start-C (105)
    assert pattern.endswith("1100011101011")
    check = (105 + 1 * 12 + 2 * 34 + 3 * 56) % 103
    assert check == 44
    assert "10001101110" in pattern  # Code 44 (the check symbol)


def test_code128_rejects_non_ascii() -> None:
    with pytest.raises(PrintTemplateError, match="printable ASCII"):
        render_html("{{ 'héllo'|barcode }}", {"doc": {}})
    with pytest.raises(PrintTemplateError, match="printable ASCII"):
        render_html("{{ 'a\\tb'|barcode }}", {"doc": {}})
    with pytest.raises(PrintTemplateError, match="at least one character"):
        render_html("{{ ''|barcode }}", {"doc": {}})


# --------------------------------------------------------------------------
# QR known answers (segno oracle for the matrix, hardcoded version/size)
# --------------------------------------------------------------------------


def test_qr_url_renders_version_2() -> None:
    """``https://example.com`` at EC level M is QR version 2 (25x25)."""
    import segno

    svg = render_html("{{ 'https://example.com'|qrcode }}", {"doc": {}})
    dark, span = _qr_grid(svg)
    assert span == 25 + 2 * 4  # modules plus the 4-module quiet zone
    oracle = segno.make("https://example.com", error="m", micro=False, boost_error=False)
    assert len(oracle.matrix) == 25
    assert oracle.version == 2
    quiet = 4
    for row in range(25):
        for col in range(25):
            assert ((col + quiet, row + quiet) in dark) == bool(oracle.matrix[row][col])
    # All three finder patterns are present (top-left, top-right, bottom-left).
    assert _finder_cells(quiet, quiet) <= dark
    assert _finder_cells(quiet + 25 - 7, quiet) <= dark
    assert _finder_cells(quiet, quiet + 25 - 7) <= dark


def test_qr_error_correction_option() -> None:
    default = render_html("{{ 'ABC-123'|qrcode }}", {"doc": {}})
    explicit_m = render_html("{{ 'ABC-123'|qrcode('M') }}", {"doc": {}})
    assert default == explicit_m
    high = render_html("{{ 'ABC-123'|qrcode('H') }}", {"doc": {}})
    assert high != default
    assert _decode_qr_svg(high) == ["ABC-123"]
    with pytest.raises(PrintTemplateError, match="L, M, Q, H"):
        render_html("{{ 'ABC-123'|qrcode('X') }}", {"doc": {}})


# --------------------------------------------------------------------------
# Round-trip decodes: decode(render(x)) == x
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    ["ABC-123", "Hello World 42", "xY3-9_:.+/%$ test~!", "A" * 190],
    ids=["ascii", "mixed", "punctuation", "near-limit"],
)
def test_barcode_round_trip(value: str) -> None:
    svg = render_html("{{ x|barcode }}", {"doc": {}, "x": value})
    assert _decode_barcode_svg(svg) == [value]


@pytest.mark.parametrize(
    "value",
    ["ABC-123", "https://example.com/shop?item=42", "A" * 190, "Héllo wörld ✓"],
    ids=["ascii", "url", "near-limit", "utf-8"],
)
def test_qr_round_trip(value: str) -> None:
    svg = render_html("{{ x|qrcode }}", {"doc": {}, "x": value})
    assert _decode_qr_svg(svg) == [value]


# --------------------------------------------------------------------------
# Bounds and adversarial inputs (byte cap, escaped titles, sanitizers)
# --------------------------------------------------------------------------


def test_code_bounds_apply_to_encoded_bytes() -> None:
    with pytest.raises(PrintTemplateError, match="at most 200"):
        render_html("{{ ('x' * 201)|barcode }}", {"doc": {}})
    with pytest.raises(PrintTemplateError, match="at most 200"):
        render_html("{{ ('x' * 201)|qrcode }}", {"doc": {}})
    # 100 two-byte characters are exactly 200 bytes: accepted.
    assert "<svg" in render_html("{{ ('é' * 100)|qrcode }}", {"doc": {}})
    # The 101st byte pair tips it over.
    with pytest.raises(PrintTemplateError, match="at most 200"):
        render_html("{{ ('é' * 101)|qrcode }}", {"doc": {}})
    with pytest.raises(PrintTemplateError, match="at most 10"):
        render_html("{{ 'x'|barcode }}", {"doc": {}}, max_output=10)


def test_code_markup_is_escaped_outside_title() -> None:
    hostile = "<script>alert(1)</script>"
    for template in ("{{ x|barcode }}", "{{ x|qrcode }}"):
        svg = render_html(template, {"doc": {}, "x": hostile})
        assert "<script>alert" not in svg
        assert "&lt;script&gt;" in svg
        assert "<svg" in sanitize_preview_html(svg)
        assert "<svg" in sanitize_pdf_html(svg)
    # QR accepts the markup as data and still decodes to it.
    assert _decode_qr_svg(render_html("{{ x|qrcode }}", {"doc": {}, "x": hostile})) == [hostile]
