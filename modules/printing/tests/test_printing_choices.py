"""What the Print buttons offer, and that the print right alone opens them (issue #490)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from erp_core.metadata.compiler import invalidate_all_cached
from printing_helpers import (
    API,
    CUSTOMER,
    Person,
    Shop,
    add_person,
    delete_identity_user,
    without_right,
    work,
)

pytestmark = pytest.mark.db

CHOICES = f"{API}/formats/choices"


async def _choices(shop: Shop, person: Person, **params: Any) -> list[dict[str, Any]]:
    offered: list[dict[str, Any]] = await shop.call(
        person, "GET", CHOICES, status=200, params={"entity": CUSTOMER, **params}
    )
    return offered


@pytest_asyncio.fixture
async def clerk(shop: Shop) -> AsyncIterator[Person]:
    """Somebody with a role of the tenant's own: it reads and prints customers, nothing else."""
    role = f"Clerk {uuid4().hex}"
    person = await add_person(shop.db, shop.tenant_id, role)
    await shop.db.execute(
        "INSERT INTO meta.permission (entity_key, role, permlevel, can_read, can_print, module)"
        " VALUES ($1, $2, 0, true, true, 'crm')",
        CUSTOMER,
        role,
    )
    invalidate_all_cached()
    try:
        yield person
    finally:
        await shop.db.execute("DELETE FROM meta.permission WHERE role = $1", role)
        await shop.db.execute('DELETE FROM core."user" WHERE id = $1', person.user_id)
        await delete_identity_user(shop.db, person.user_id)
        invalidate_all_cached()


async def test_the_default_comes_first_and_disabled_formats_not_at_all(shop: Shop) -> None:
    await shop.format("Short")
    await shop.format("Standard", is_default=True)
    await shop.format("Long")
    await shop.format("Old", disabled=True)
    offered = await _choices(shop, shop.seller)
    assert [item["title"] for item in offered] == ["Standard", "Long", "Short"]
    assert [item["is_default"] for item in offered] == [True, False, False]
    assert set(offered[0]) == {"id", "title", "is_default"}


async def test_nothing_is_offered_without_the_print_right(shop: Shop) -> None:
    customer = await shop.customer()
    await shop.format()
    async with without_right(shop.db, "can_print"):
        assert await _choices(shop, shop.seller) == []
        assert await _choices(shop, shop.seller, document_id=customer["id"]) == []
        assert len(await _choices(shop, shop.admin)) == 1


async def test_a_record_type_without_a_format_offers_nothing(shop: Shop) -> None:
    await shop.format()
    assert await _choices(shop, shop.admin, entity="crm.Lead") == []
    assert await _choices(shop, shop.admin, entity="no.Such") == []


async def test_the_print_right_is_enough_to_print(shop: Shop, clerk: Person) -> None:
    customer = await shop.customer()
    form = await shop.format()
    body = {"entity": CUSTOMER, "document_id": customer["id"]}
    path = f"{API}/formats/{form['id']}"

    assert len(await _choices(shop, clerk, document_id=customer["id"])) == 1
    page = await shop.call(clerk, "POST", f"{path}/preview", status=200, json=body)
    assert "Acme Corp" in page["html"]
    page = await shop.call(clerk, "POST", f"{path}/html", status=200, json=body)
    assert "Acme Corp" in page["html"]
    job = await shop.print(clerk, form["id"], customer["id"])
    await work(shop.tenant_id, job["job_id"])
    assert (await shop.job(clerk, job["job_id"]))["status"] == "done"
    batch = await shop.render_batch(clerk, [customer["id"]])
    await work(shop.tenant_id, batch["batch_id"], batch=True)
    assert (await shop.batch(clerk, batch["batch_id"]))["status"] == "done"


@pytest.mark.parametrize("page", ["preview", "html"])
async def test_a_format_that_does_not_fit_says_so_with_a_reason(shop: Shop, page: str) -> None:
    customer = await shop.customer()
    form = await shop.format(template="<h1>{{ doc.no_such_field }}</h1>")
    body = {"entity": CUSTOMER, "document_id": customer["id"]}
    path = f"{API}/formats/{form['id']}/{page}"
    refused = await shop.call(shop.admin, "POST", path, status=400, json=body)
    assert refused["details"]["reason"] == "template_error"


@pytest.mark.parametrize("page", ["preview", "html"])
async def test_a_broken_format_quotes_its_template_only_to_who_may_read_it(
    shop: Shop, clerk: Person, page: str
) -> None:
    customer = await shop.customer()
    form = await shop.format(template="<h1>{{ doc.secret_margin }}</h1>")
    body = {"entity": CUSTOMER, "document_id": customer["id"]}
    path = f"{API}/formats/{form['id']}/{page}"
    told = await shop.call(shop.admin, "POST", path, status=400, json=body)
    assert "secret_margin" in told["detail"]
    told = await shop.call(clerk, "POST", path, status=400, json=body)
    assert "secret_margin" not in str(told)
    assert told["details"]["reason"] == "template_error"


async def test_the_print_right_opens_no_format(shop: Shop, clerk: Person) -> None:
    form = await shop.format()
    path = f"{API}/formats/{form['id']}"
    sample = {"entity": CUSTOMER, "sample": True}
    await shop.call(clerk, "GET", path, status=403)
    await shop.call(clerk, "GET", f"{API}/formats", status=403)
    await shop.call(clerk, "POST", f"{path}/preview", status=403, json=sample)


async def test_the_print_right_previews_no_disabled_format(shop: Shop, clerk: Person) -> None:
    customer = await shop.customer()
    form = await shop.format("Old", disabled=True)
    body = {"entity": CUSTOMER, "document_id": customer["id"]}
    path = f"{API}/formats/{form['id']}/preview"
    await shop.call(clerk, "POST", path, status=409, json=body)
    page = await shop.call(shop.admin, "POST", path, status=200, json=body)
    assert "Acme Corp" in page["html"]


async def test_many_documents_need_the_print_right_too(shop: Shop, clerk: Person) -> None:
    """Reading the customers is not enough to print them, selected or as a list."""
    customer = await shop.customer()
    await shop.format()
    asked = {
        "batches": {"entity": CUSTOMER, "document_ids": [customer["id"]]},
        "lists": {"entity": CUSTOMER},
    }
    for path, body in asked.items():
        await shop.call(clerk, "POST", f"{API}/{path}/render", status=202, json=body)
    await shop.db.execute(
        "UPDATE meta.permission SET can_print = false WHERE role = $1", clerk.role
    )
    invalidate_all_cached()
    for path, body in asked.items():
        await shop.call(clerk, "POST", f"{API}/{path}/render", status=403, json=body)


async def test_somebody_who_may_do_neither_previews_no_document(shop: Shop, clerk: Person) -> None:
    customer = await shop.customer()
    form = await shop.format()
    await shop.db.execute(
        "UPDATE meta.permission SET can_print = false WHERE role = $1", clerk.role
    )
    invalidate_all_cached()
    body = {"entity": CUSTOMER, "document_id": customer["id"]}
    for action in ("preview", "html", "render"):
        await shop.call(
            clerk, "POST", f"{API}/formats/{form['id']}/{action}", status=403, json=body
        )


async def test_a_module_profile_that_blocks_printing_blocks_every_print(shop: Shop) -> None:
    customer = await shop.customer()
    form = await shop.format()
    job = await shop.print(shop.seller, form["id"], customer["id"])
    batch = await shop.render_batch(shop.seller, [customer["id"]])
    profile = await shop.db.fetchval(
        "INSERT INTO core.module_profile (tenant_id, name, blocked_modules)"
        " VALUES ($1, 'No printing', ARRAY['printing']) RETURNING id",
        shop.tenant_id,
    )
    await shop.db.execute(
        "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id) VALUES ($1, $2, $3)",
        shop.tenant_id,
        shop.seller.user_id,
        profile,
    )
    document = {"entity": CUSTOMER, "document_id": customer["id"]}
    documents = {"entity": CUSTOMER, "document_ids": [customer["id"]]}
    asked: list[tuple[str, str, dict[str, Any]]] = [
        ("GET", "/formats/choices", {"params": {"entity": CUSTOMER}}),
        ("POST", f"/formats/{form['id']}/preview", {"json": document}),
        ("POST", f"/formats/{form['id']}/html", {"json": document}),
        ("POST", f"/formats/{form['id']}/render", {"json": document}),
        ("POST", "/batches/render", {"json": documents}),
        ("POST", "/lists/render", {"json": {"entity": CUSTOMER}}),
        ("GET", f"/jobs/{job['job_id']}", {}),
        ("GET", f"/batches/{batch['batch_id']}", {}),
    ]
    try:
        for method, path, more in asked:
            await shop.call(shop.seller, method, f"{API}{path}", status=403, **more)
    finally:
        for table in ("core.user_module_profile", "core.module_profile"):
            await shop.db.execute(f"DELETE FROM {table} WHERE tenant_id = $1", shop.tenant_id)  # noqa: S608


async def test_a_batch_prints_with_the_chosen_format(shop: Shop) -> None:
    customer = await shop.customer()
    await shop.format("Standard", is_default=True)
    short = await shop.format("Short", template="<p>only this</p>")
    batch = await shop.render_batch(shop.seller, [customer["id"]], format_id=short["id"])
    used = await shop.db.fetchval(
        "SELECT format_id FROM printing.print_batch WHERE id = $1", batch["batch_id"]
    )
    assert str(used) == short["id"]


async def test_a_batch_refuses_a_format_that_is_not_offered(shop: Shop) -> None:
    customer = await shop.customer()
    await shop.format()
    disabled = await shop.format("Old", disabled=True)
    lead = await shop.format("Lead", entity="crm.Lead")
    for format_id in (disabled["id"], lead["id"], str(uuid4())):
        body = {"entity": CUSTOMER, "document_ids": [customer["id"]], "format_id": format_id}
        await shop.call(shop.seller, "POST", f"{API}/batches/render", status=404, json=body)
