"""Golden PDF snapshots for the module-provided formats (slice 1).

Compares a normalized rendering — extracted text plus page count and
geometry — rather than raw bytes, so the snapshots stay stable across
WeasyPrint patch versions. Goldens live next to this file in
``golden/`` (``<entity>__<title>.txt``); run with ``UPDATE_GOLDENS=1``
to regenerate after an intentional template change.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from uuid import UUID

import pytest
from erp_printing.fixtures import DEFAULT_FORMATS
from erp_printing.pdf import PageOptions, get_pdf_renderer
from erp_printing.sandbox import render_html
from erp_printing.service import (
    build_template_context,
    page_options_from_format,
    wrap_document_html,
)

GOLDEN_DIR = Path(__file__).parent / "golden"

FIXED_TENANT_ID = UUID("00000000-0000-0000-0000-000000000001")


def _normalize(text: str) -> str:
    text = re.sub(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?", "<datetime>", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _pdf_text(pdf: bytes) -> str:
    parts = re.findall(rb"\((?:\\.|[^()\\])*\)", pdf)
    decoded: list[str] = []
    for part in parts:
        inner = part[1:-1]
        inner = inner.replace(b"\\(", b"(").replace(b"\\)", b")").replace(b"\\\\", b"\\")
        decoded.append(inner.decode("latin-1", "replace"))
    return _normalize(" ".join(decoded))


def _pdf_pages(pdf: bytes) -> int:
    return len(re.findall(rb"/Type\s*/Page[^s]", pdf))


def _render_default(entity_key: str, title: str, template: str) -> tuple[str, bytes, PageOptions]:
    context = build_template_context(
        {
            "name": "CUST-00001",
            "version": 1,
            "customer_name": "Acme Corp",
            "email": "billing@acme.example",
            "phone": "555-0100",
            "status": "Active",
            "notes": "Golden notes",
        },
        format_title=title,
        entity_key=entity_key,
        template_version=1,
        tenant_id=FIXED_TENANT_ID,
        tenant_name="Golden Tenant",
    )
    body = render_html(template, context)
    header = render_html("<p>{{ tenant.name }} &mdash; {{ format.title }}</p>", context)
    options = page_options_from_format({"paper_size": "A4", "orientation": "portrait"})
    html = wrap_document_html(body, header_html=header, options=options, title=title)
    pdf = get_pdf_renderer(backend="test-double").render_pdf(html, options)
    return _normalize(_pdf_text(pdf) + " | pages=" + str(_pdf_pages(pdf))), pdf, options


@pytest.mark.parametrize(
    ("entity_key", "title", "template", "_header", "_footer"),
    list(DEFAULT_FORMATS),
    ids=[f"{entity}__{title}" for entity, title, _t, _h, _f in DEFAULT_FORMATS],
)
def test_module_format_golden(
    entity_key: str, title: str, template: str, _header: str, _footer: str
) -> None:
    text, pdf, options = _render_default(entity_key, title, template)
    assert pdf.startswith(b"%PDF")
    assert _pdf_pages(pdf) == 1
    assert "A4" in options.page_css or "210" in options.page_css
    # The golden pins the customer facts (dates normalized).
    assert "Acme Corp" in text
    golden = GOLDEN_DIR / f"{entity_key}__{title}.txt".replace("/", "_")
    if os.environ.get("UPDATE_GOLDENS") == "1":
        golden.parent.mkdir(parents=True, exist_ok=True)
        golden.write_text(text + "\n")
    assert golden.exists(), f"missing golden {golden}: run with UPDATE_GOLDENS=1 once"
    assert golden.read_text().strip() == text
