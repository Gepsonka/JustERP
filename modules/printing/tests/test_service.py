"""Printing service tests (issue #51): HTML wrapping, template context,
storage keys, and the engine-facing claim protocol is covered with a
live database in `test_printing_job.py`. Pure tests need no database.
"""

from __future__ import annotations

import json
import uuid

import pytest

from erp_printing.pdf import PageOptions
from erp_printing.service import (
    MAX_SNAPSHOT_BYTES,
    build_template_context,
    pdf_storage_key,
    snapshot_size_ok,
    wrap_document_html,
)


def test_wrap_includes_page_css_and_running_elements() -> None:
    html = wrap_document_html(
        "<p>body</p>",
        header_html="<p>head</p>",
        footer_html="<p>foot</p>",
        options=PageOptions(paper_size="A4", orientation="portrait"),
        title="Invoice",
    )
    assert "@page" in html
    assert "210" in html
    assert "<p>body</p>" in html
    assert "print-header" in html
    assert "print-footer" in html
    assert "Invoice" in html


def test_wrap_landscape_option() -> None:
    html = wrap_document_html("x", options=PageOptions(orientation="landscape"))
    assert "297" in html


def test_template_context_shape() -> None:
    tenant_id = uuid.uuid4()
    context = build_template_context(
        {"name": "CUST-1", "customer_name": "Acme"},
        format_title="Standard Customer",
        entity_key="crm.Customer",
        template_version=3,
        tenant_id=tenant_id,
        tenant_name="Acme Tenant",
        document_version=2,
    )
    assert context["doc"] == {"name": "CUST-1", "customer_name": "Acme"}
    assert context["format"] == {
        "title": "Standard Customer",
        "entity": "crm.Customer",
        "template_version": 3,
    }
    assert context["tenant"] == {"id": str(tenant_id), "name": "Acme Tenant"}
    assert context["document_version"] == 2
    assert set(context) == {"doc", "format", "tenant", "document_version"}


def test_storage_key_is_tenant_namespaced() -> None:
    tenant_id = uuid.uuid4()
    job_id = uuid.uuid4()
    key = pdf_storage_key(tenant_id, job_id)
    assert key == f"t/{tenant_id}/printing/{job_id}/document.pdf"


def test_snapshot_cap() -> None:
    assert snapshot_size_ok({"a": 1}) is True
    assert snapshot_size_ok({"blob": "x" * (MAX_SNAPSHOT_BYTES + 1)}) is False


def test_snapshot_allows_json_like_values() -> None:
    from datetime import date
    from decimal import Decimal

    assert snapshot_size_ok({"total": Decimal("10.5"), "day": date(2026, 1, 1)}) is True


def test_json_snapshot_roundtrip() -> None:
    doc = {"name": "CUST-1", "total": 10.5}
    assert json.loads(json.dumps(doc, default=str)) == doc


def test_max_snapshot_bytes_sane() -> None:
    assert MAX_SNAPSHOT_BYTES == 256_000


def test_upload_without_storage_is_actionable() -> None:
    # Upload helpers fail with an actionable error (not an import error)
    # when storage is unconfigured.
    from erp_core.storage import S3Settings

    from erp_printing.service import upload_pdf_bytes

    settings = S3Settings(
        endpoint_url="", access_key="", secret_key="", bucket="", region="us-east-1"
    )
    with pytest.raises(Exception, match="not configured"):
        upload_pdf_bytes(settings, "k", b"pdf")
