"""Prints of an entity that the company made in the app (ADR 0016)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest
from erp_printing.jobs import pdf_key
from printing_helpers import API, Shop, work

pytestmark = pytest.mark.db

DEFINITIONS = "/api/v1/entity-definitions"
VAN = "custom.Van"


async def _make_vans(shop: Shop, **options: Any) -> dict[str, Any]:
    definition = {
        "entity": "Van",
        "label": "Company van",
        "title_field": "title",
        "fields": [{"name": "title", "type": "data", "label": "Title"}],
        **options,
    }
    draft = await shop.call(
        shop.admin, "POST", DEFINITIONS, status=201, json={"definition": definition}
    )
    body = {"version": draft["version"]}
    await shop.call(shop.admin, "POST", f"{DEFINITIONS}/{VAN}/apply", status=200, json=body)
    van: dict[str, Any] = await shop.call(
        shop.admin, "POST", f"/api/v1/resource/{VAN}", status=201, json={"title": "Bus"}
    )
    return van


async def test_a_list_prints_and_my_files_has_its_label(shop: Shop) -> None:
    await _make_vans(shop)
    batch = await shop.render_list(shop.admin, entity=VAN, columns=["title"])
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    done = await shop.batch(shop.admin, batch["batch_id"])
    assert done["status"] == "done"
    files = await shop.call(shop.admin, "GET", "/api/v1/my-files", status=200)
    assert [file["record_type"] for file in files["items"]] == ["Company van"]


@pytest.mark.parametrize("submittable", [True, False])
async def test_only_what_can_be_submitted_prints_as_a_draft(shop: Shop, submittable: bool) -> None:
    van = await _make_vans(shop, submittable=submittable)
    made = await shop.format(entity=VAN, template="<h1>{{ doc.title }}</h1>")
    job = await shop.call(
        shop.admin,
        "POST",
        f"{API}/formats/{made['id']}/render",
        status=202,
        json={"entity": VAN, "document_id": van["id"]},
    )
    await work(shop.tenant_id, job["job_id"])
    printed = await shop.printed(pdf_key(shop.tenant_id, UUID(job["job_id"])))
    assert (b"DRAFT" in printed) is submittable
