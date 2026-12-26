"""What a person reads when a preview or a request for a print cannot be answered (issue #477)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from erp_core.child_process import (
    ChildBusyError,
    ChildCrashedError,
    ChildOutOfMemoryError,
    ChildTooSlowError,
)
from erp_core.modules.features import invalidate_feature_cache
from erp_printing import api, sandbox
from printing_helpers import API, CUSTOMER, Shop

pytestmark = pytest.mark.db

INTERNAL = "exit -6 at /app/.venv/lib"
TEXTS = Path(api.__file__).with_name("i18n")


def _text(language: str, key: str) -> str:
    text: str = json.loads((TEXTS / f"{language}.json").read_text())[key]
    return text


@pytest.mark.parametrize("language", ["en", "hu"])
@pytest.mark.parametrize(
    ("problem", "status", "key"),
    [
        (ChildTooSlowError(INTERNAL), 400, "printing.jobs.error.too_heavy"),
        (ChildOutOfMemoryError(INTERNAL), 400, "printing.jobs.error.out_of_memory"),
        (ChildCrashedError(INTERNAL), 400, "printing.jobs.error.crashed"),
        (ChildBusyError(INTERNAL), 409, "printing.error.busy"),
    ],
)
async def test_every_way_to_stop_has_a_text_of_its_own(
    shop: Shop,
    monkeypatch: pytest.MonkeyPatch,
    *,
    language: str,
    problem: Exception,
    status: int,
    key: str,
) -> None:
    customer, made = await shop.customer(), await shop.format()

    async def _stopped(*_args: Any, **_values: Any) -> bytes:
        raise problem

    # Below everything of this module: the templates, and the cleaning of a preview.
    monkeypatch.setattr(sandbox, "run_child", _stopped)
    headers = {"accept-language": language}
    asked = {"entity": CUSTOMER, "document_id": customer["id"]}
    form = f"{API}/formats/{made['id']}"
    for method, path, body in (
        ("POST", f"{form}/preview", asked),
        ("POST", f"{form}/html", asked),
        ("PATCH", form, {"template": "<p>new</p>"}),
    ):
        refused = await shop.call(
            shop.admin, method, path, status=status, json=body, headers=headers
        )
        assert refused["detail"] == _text(language, key)
        assert INTERNAL not in json.dumps(refused)


async def test_cleaning_a_preview_can_be_stopped_too(
    shop: Shop, monkeypatch: pytest.MonkeyPatch
) -> None:
    customer, made = await shop.customer(), await shop.format()

    async def _stopped(_html: str, **_values: Any) -> str:
        raise ChildTooSlowError(INTERNAL)

    monkeypatch.setattr(api, "clean_preview", _stopped)
    refused = await shop.call(
        shop.admin,
        "POST",
        f"{API}/formats/{made['id']}/preview",
        status=400,
        json={"entity": CUSTOMER, "document_id": customer["id"]},
    )
    assert refused["detail"] == _text("en", "printing.jobs.error.too_heavy")


@pytest.mark.parametrize("language", ["en", "hu"])
async def test_without_a_backend_a_person_reads_whom_to_ask(
    shop: Shop, monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    customer, made = await shop.customer(), await shop.format()
    monkeypatch.setenv("PRINTING_PDF_BACKEND", "gone")
    invalidate_feature_cache()
    refused = await shop.call(
        shop.admin,
        "POST",
        f"{API}/formats/{made['id']}/render",
        status=503,
        json={"entity": CUSTOMER, "document_id": customer["id"]},
        headers={"accept-language": language},
    )
    assert refused["detail"] == _text(language, "printing.jobs.error.unavailable")
    # For the administrator, not shown to the person who prints.
    assert "PRINTING_PDF_BACKEND" in refused["details"]["reason"]
