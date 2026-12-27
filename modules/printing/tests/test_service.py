"""Printing service tests (issue #51): HTML wrapping, template context,
storage keys, and the engine-facing claim protocol is covered with a
live database in `test_printing_job.py`. Pure tests need no database.
"""

from __future__ import annotations

import json
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from erp_core.errors import ValidationError
from erp_printing import service
from erp_printing.files import pdf_key
from erp_printing.pdf import PageOptions
from erp_printing.service import (
    MAX_SNAPSHOT_BYTES,
    build_template_context,
    check_size,
    load_theme_for_print,
    snapshot_company_id,
    theme_for_snapshot,
    wrap_document_html,
)
from printing_helpers import CALLER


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
        "submittable": False,
    }
    assert context["tenant"] == {"id": str(tenant_id), "name": "Acme Tenant"}
    assert context["document_version"] == 2
    assert context["theme"] == {}
    assert context["locale"] is None
    # The texts of the format's module, in the language of the print.
    assert context["texts"]["grand_total"] == "Total"
    assert set(context) == {
        "doc",
        "format",
        "tenant",
        "theme",
        "document_version",
        "locale",
        "texts",
        "titles",
    }


def test_template_context_carries_brand_tokens() -> None:
    tenant_id = uuid.uuid4()
    theme = {
        "id": "acme",
        "name": "Acme",
        "company_id": None,
        "colors": {"primary": "#1d4f91"},
    }
    context = build_template_context(
        {},
        format_title="T",
        entity_key="crm.Customer",
        template_version=1,
        tenant_id=tenant_id,
        tenant_name="Acme Tenant",
        theme=theme,
    )
    assert context["theme"] == theme


def test_snapshot_company_id_prefers_explicit_uuids() -> None:
    company = uuid.uuid4()
    assert snapshot_company_id({"company_id": str(company)}) == company
    assert snapshot_company_id({"company": str(company)}) == company
    assert snapshot_company_id({}) is None
    assert snapshot_company_id({"company_id": "not-a-uuid"}) is None
    assert snapshot_company_id({"company": 42}) is None
    assert snapshot_company_id({"company_id": "", "company": str(company)}) == company


class _FakeConnection:
    """Minimal asyncpg stand-in: theme rows by target, assets by scope."""

    def __init__(
        self,
        rows: dict[str, object],
        assets: dict[tuple[str, str | None], dict[str, Any]] | None = None,
    ) -> None:
        self._rows = rows
        self._assets = assets or {}

    async def fetchrow(self, query: str, *args: Any) -> Any:
        if "meta.customization" in query:
            payload = self._rows.get(args[1])
            return None if payload is None else {"payload": payload}
        kind = args[1]
        scope = args[2] if len(args) > 2 else None
        return self._assets.get((kind, scope))


def _tenant_target() -> str:
    return "theme"


async def _load(rows: dict[str, object], company: uuid.UUID | None = None) -> dict[str, Any]:
    return await load_theme_for_print(
        _FakeConnection(rows), tenant_id=uuid.uuid4(), company_id=company
    )


async def test_print_theme_defaults_to_builtin_tokens() -> None:
    theme = await _load({})
    assert theme["id"] == "justerp"
    assert theme["company_id"] is None
    assert theme["colors"]["primary"] == "#0b6168"
    assert theme["colors"]["highlight"] == "#e9a325"


async def test_print_theme_uses_tenant_layer() -> None:
    theme = await _load(
        {_tenant_target(): {"extends": "justerp", "colors": {"primary": "#1d4f91"}}}
    )
    assert theme["id"] == "justerp"
    assert theme["colors"]["primary"] == "#1d4f91"
    assert theme["company_id"] is None


async def test_print_theme_layers_company_over_tenant() -> None:
    company = uuid.uuid4()
    theme = await _load(
        {
            _tenant_target(): {"extends": "justerp", "colors": {"primary": "#1d4f91"}},
            f"theme/company/{company}": {"colors": {"primary": "#8a2be2"}},
        },
        company=company,
    )
    assert theme["colors"]["primary"] == "#8a2be2"
    assert theme["company_id"] == str(company)


async def test_print_theme_degrades_past_bad_layers() -> None:
    # A corrupt company payload renders the tenant theme, not an error.
    company = uuid.uuid4()
    theme = await _load(
        {
            _tenant_target(): {"extends": "justerp", "colors": {"primary": "#1d4f91"}},
            f"theme/company/{company}": "{not json",
        },
        company=company,
    )
    assert theme["colors"]["primary"] == "#1d4f91"


async def test_print_theme_ignores_contrast_breaking_company_layer() -> None:
    # The layer fails the merged contrast check: the render keeps the
    # tenant theme instead of failing the document.
    company = uuid.uuid4()
    theme = await _load(
        {
            _tenant_target(): {"extends": "justerp", "colors": {"primary": "#1d4f91"}},
            f"theme/company/{company}": {"colors": {"card": "#1d4f91"}},
        },
        company=company,
    )
    assert theme["colors"]["primary"] == "#1d4f91"


async def test_print_theme_carries_logo_data_uri() -> None:
    logo = {
        "media_type": "image/png",
        "data": b"\x89PNG\r\n\x1a\n01234567",
        "updated_at": None,
    }
    connection = _FakeConnection(
        {_tenant_target(): {"extends": "justerp"}}, assets={("logo", None): logo}
    )
    theme = await load_theme_for_print(connection, tenant_id=uuid.uuid4())
    assert theme["logo"] is not None
    assert theme["logo"].startswith("data:image/png;base64,")

    bare = await load_theme_for_print(
        _FakeConnection({_tenant_target(): {"extends": "justerp"}}),
        tenant_id=uuid.uuid4(),
    )
    assert bare["logo"] is None


def test_storage_key_is_tenant_namespaced() -> None:
    tenant_id = uuid.uuid4()
    job_id = uuid.uuid4()
    key = pdf_key(tenant_id, job_id)
    assert key == f"t/{tenant_id}/printing/{job_id}/document.pdf"


def test_a_document_too_large_to_print_is_refused_by_name() -> None:
    check_size([{"name": "INV-1", "total": Decimal("10.5"), "day": date(2026, 1, 1)}])
    large = {"name": "INV-2", "blob": "x" * MAX_SNAPSHOT_BYTES}
    with pytest.raises(ValidationError, match="INV-2 has too many lines") as refused:
        check_size([{"name": "INV-1"}, large])
    assert refused.value.code == "printing.error.document_too_large"


def test_documents_too_large_together_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "MAX_REQUEST_BYTES", 100)
    check_size([{"blob": "x" * 60}])
    with pytest.raises(ValidationError, match="Select fewer") as refused:
        check_size([{"blob": "x" * 60}, {"blob": "x" * 60}])
    assert refused.value.code == "printing.error.request_too_large"


def test_json_snapshot_roundtrip() -> None:
    doc = {"name": "CUST-1", "total": 10.5}
    assert json.loads(json.dumps(doc, default=str)) == doc


def test_upload_without_storage_is_actionable() -> None:
    # Upload helpers fail with an actionable error (not an import error)
    # when storage is unconfigured.
    from erp_core.storage import S3Settings
    from erp_printing.files import store_file

    settings = S3Settings(
        endpoint_url="", access_key="", secret_key="", bucket="", region="us-east-1"
    )
    with pytest.raises(Exception, match="not configured"):
        store_file(settings, "k", b"pdf", filename="print.pdf")


def test_a_silent_storage_is_asked_once_and_given_up(monkeypatch: pytest.MonkeyPatch) -> None:
    """boto3 would try for minutes, and the thread of the upload with it."""
    import socket

    from botocore.exceptions import ReadTimeoutError
    from erp_core.storage import S3Settings
    from erp_printing import files

    monkeypatch.setattr(files, "SILENCE_SECONDS", 0.3)
    with socket.create_server(("127.0.0.1", 0)) as silent:
        silent.settimeout(1)
        settings = S3Settings(
            endpoint_url=f"http://127.0.0.1:{silent.getsockname()[1]}",
            access_key="test",
            secret_key="test",
            bucket="b",
            region="us-east-1",
        )
        with pytest.raises(ReadTimeoutError):
            files.store_file(settings, "k", b"pdf", filename="print.pdf")
        silent.accept()[0].close()
        with pytest.raises(TimeoutError):
            silent.accept()


class _CountingConnection(_FakeConnection):
    """Counts theme-layer reads to prove per-company memoization."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.layer_reads = 0

    async def fetchrow(self, query: str, *args: Any) -> Any:
        if "meta.customization" in query:
            self.layer_reads += 1
        return await super().fetchrow(query, *args)


async def test_theme_for_snapshot_reads_each_scope_once() -> None:
    company = uuid.uuid4()
    connection = _CountingConnection({_tenant_target(): {"extends": "justerp"}}, assets={})
    cache: dict[str, dict[str, Any]] = {}
    tenant_id = uuid.uuid4()
    first = await theme_for_snapshot(connection, tenant_id, {"company_id": str(company)}, cache)
    again = await theme_for_snapshot(connection, tenant_id, {"company_id": str(company)}, cache)
    plain = await theme_for_snapshot(connection, tenant_id, {"name": "X"}, cache)
    assert first is again
    assert plain is not first
    # Company scope: tenant + company layer rows; tenant scope: one row.
    assert connection.layer_reads == 3


class _LocaleConnection:
    def __init__(self, company_language: str | None, tenant_default: str | None) -> None:
        self.company_language = company_language
        self.tenant_default = tenant_default

    async def fetchrow(self, query: str, tenant_id: object) -> dict[str, str | None] | None:
        assert "core.company" in query
        return {"country": "HU", "language": self.company_language}

    async def fetchval(self, query: str, tenant_id: object) -> str | None:
        assert "core.tenant" in query
        return self.tenant_default


async def test_resolve_print_language_document_company_tenant_order() -> None:
    import uuid

    from erp_printing.service import resolve_print_language

    tenant_id = uuid.uuid4()
    assert (
        await resolve_print_language(
            _LocaleConnection("de", "fr"), tenant_id=tenant_id, document={"language": "hu"}
        )
        == "hu"
    )
    assert (
        await resolve_print_language(
            _LocaleConnection("de", "fr"), tenant_id=tenant_id, document={}
        )
        == "de"
    )
    assert (
        await resolve_print_language(
            _LocaleConnection(None, "fr"), tenant_id=tenant_id, document={}
        )
        == "fr"
    )
    assert (
        await resolve_print_language(
            _LocaleConnection(None, "en"), tenant_id=tenant_id, document={}
        )
        is None
    )


async def test_worker_render_job_html_receives_the_document_language() -> None:
    import uuid

    from erp_printing.service import render_job_html

    html = await render_job_html(
        {
            "title": "Invoice",
            "entity_key": "crm.Customer",
            "template": (
                "{{ doc.date|format_date }}|{{ doc.amount|format_currency(doc.currency) }}"
            ),
        },
        {"date": "2026-03-04", "amount": 301.5, "currency": "HUF"},
        tenant_id=uuid.uuid4(),
        tenant_name="Acme",
        caller=CALLER,
        theme=None,
        language="hu",
    )
    assert "2026. márc. 4." in html
    assert "301,50" in html
