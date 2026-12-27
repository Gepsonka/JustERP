"""Page setup (issue #91, slice 1).

Paper sizes (A3/A4/A5, Letter/Legal, Custom), page numbers via CSS paged
media, repeating table headers with rows kept together, first-page
letterhead variants, docstatus watermarks, barcode/QR SVG filters, and
logos/images only from data URIs (no remote URLs). Includes adversarial
probes: SSTI, ``__class__`` access, huge loops, and markup in code
inputs.
"""

from __future__ import annotations

import pytest
from erp_printing.pdf import PageOptions, data_image
from erp_printing.sandbox import (
    ALLOWED_FILTERS,
    PrintTemplateError,
    build_environment,
    render_html,
)
from erp_printing.sanitize import sanitize_pdf_html, sanitize_preview_html
from erp_printing.service import (
    page_options_from_format,
    watermark_for_snapshot,
    wrap_document_html,
    wrap_list_html,
)


def test_paper_sizes_cover_a3_and_custom() -> None:
    assert PageOptions(paper_size="A3").page_css.count("297") >= 1
    custom = PageOptions(paper_size="Custom", custom_width_mm=200, custom_height_mm=250)
    assert "200mm 250mm" in custom.page_css
    landscape = PageOptions(paper_size="A4", orientation="landscape")
    assert "297mm 210mm" in landscape.page_css


def test_a_margin_of_zero_is_printed_as_zero() -> None:
    sides = ("top", "right", "bottom", "left")
    borderless = page_options_from_format({f"margin_{side}_mm": 0 for side in sides})
    assert "margin: 0mm 0mm 0mm 0mm" in borderless.page_css
    assert "margin: 15mm 15mm 15mm 15mm" in page_options_from_format({}).page_css


def test_page_numbers_use_paged_media_counters() -> None:
    assert "counter(page)" in PageOptions().page_css
    assert "counter(pages)" in PageOptions().page_css
    assert "Page " in PageOptions().page_css
    html = wrap_document_html("<p>hi</p>", options=PageOptions())
    assert "counter(page)" in html
    assert "counter(pages)" in html
    assert "Page " in html
    hungarian = PageOptions(page_number_text='{page}. oldal, "összesen" {pages}</style>')
    expected = 'content: counter(page) ". oldal, összesen " counter(pages) "/style>"'
    assert expected in hungarian.page_css
    assert PageOptions(show_page_numbers=False).page_css.count("counter(page)") == 0


def test_tables_repeat_headers_and_keep_rows_together() -> None:
    html = wrap_document_html("<table><tr><td>x</td></tr></table>")
    assert "table-header-group" in html
    assert "break-inside: avoid" in html
    listed = wrap_list_html([{"a": "1"}], ["a"], title="T")
    assert "<thead>" in listed
    assert "table-header-group" in listed


def test_first_page_letterhead_variants() -> None:
    html = wrap_document_html(
        "<p>body</p>",
        header_html="<p>every</p>",
        footer_html="<p>foot</p>",
        header_first_html="<p>first</p>",
        footer_first_html="<p>first-foot</p>",
    )
    assert "first" in html
    assert "@page :first" in html
    assert "header-first" in html
    plain = wrap_document_html("<p>body</p>", header_html="<p>every</p>")
    assert "@page :first" not in plain


def test_watermark_follows_docstatus() -> None:
    assert watermark_for_snapshot({"docstatus": 0}) == "DRAFT"
    assert watermark_for_snapshot({"docstatus": 2}) == "CANCELLED"
    assert watermark_for_snapshot({"docstatus": 1}) == ""
    assert watermark_for_snapshot({}) == ""
    assert watermark_for_snapshot({"docstatus": 0}, show=False) == ""
    # Nobody can submit a customer, so it is no draft.
    assert watermark_for_snapshot({"docstatus": 0}, submittable=False) == ""
    assert watermark_for_snapshot({"docstatus": 2}, submittable=False) == "CANCELLED"
    html = wrap_document_html("<p>body</p>", watermark="DRAFT")
    assert "DRAFT" in html
    assert "print-watermark" in html
    assert "aria-hidden" in html
    assert "&lt;b&gt;" in wrap_document_html("", watermark="<b>")


def test_barcode_and_qrcode_filters_are_allowlisted() -> None:
    assert "barcode" in ALLOWED_FILTERS
    assert "qrcode" in ALLOWED_FILTERS
    body = render_html("{{ 'ABC-123'|barcode }} {{ 'ABC-123'|qrcode }}", {"doc": {}})
    assert "<svg" in body
    assert body.count("<svg") == 2
    # Static shapes only: no scripts, no external refs.
    assert "<script" not in body
    assert "http" not in body.replace("http://www.w3.org", "")
    # Hostile markup in the value is escaped, never interpreted.
    hostile = render_html("{{ '<script>alert(1)</script>'|barcode }}", {"doc": {}})
    assert "<script>alert" not in hostile
    assert "&lt;script&gt;" in hostile
    # The sanitizers keep the static SVG for preview and PDF.
    assert "<svg" in sanitize_preview_html(body)
    assert "<svg" in sanitize_pdf_html(body)


def test_code_inputs_are_bounded() -> None:
    with pytest.raises(PrintTemplateError):
        render_html("{{ 'x'|barcode }}", {"doc": {}}, max_output=10)
    with pytest.raises(PrintTemplateError):
        render_html("{{ 'x' * 300|barcode }}", {"doc": {}})
    with pytest.raises(PrintTemplateError):
        render_html("{{ 'x'|qrcode }}", {"doc": {}}, max_output=10)


def test_only_data_uri_images_resolve() -> None:
    with pytest.raises(ValueError, match="disabled"):
        data_image("https://example.com/logo.png")
    with pytest.raises(ValueError, match="disabled"):
        data_image("file:///etc/passwd")
    with pytest.raises(ValueError, match="disabled"):
        data_image("//example.com/logo.png")
    with pytest.raises(ValueError, match="image"):
        data_image("data:text/plain;base64,aGk=")
    # A tiny PNG data URI resolves; oversized payloads fail fast.
    tiny = (
        "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42m"
        "P8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    assert data_image(tiny)[0] == "image/png"
    assert "data:" not in sanitize_pdf_html('<img src="https://example.com/x.png">')
    assert "data:image/png" in sanitize_pdf_html(f'<img src="{tiny}">')
    assert "https:" in sanitize_preview_html('<img src="https://example.com/x.png">')


def test_sandbox_still_blocks_probes() -> None:
    env = build_environment()
    assert "attr" not in env.filters
    with pytest.raises(PrintTemplateError):
        render_html("{{ ''.__class__.__mro__ }}", {"doc": {}})
    with pytest.raises(PrintTemplateError):
        render_html("{{ range(10**9)|list }}", {"doc": {}})
    with pytest.raises(PrintTemplateError):
        render_html("{% for i in range(100000) %}{{ i }}{% endfor %}", {"doc": {}})
