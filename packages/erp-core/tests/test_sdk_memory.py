"""Module SDK resolution and its in-memory double (issue #347).

No database: these pin the double's contract (tenant scoping, optimistic
locking, docstatus steps, denied rights, paging) and how the SDK routes
document operations to an override and finds the installed engine.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from erp_core import errors, sdk
from erp_core.sdk import EngineHandle, backend
from erp_core.testing import (
    InMemoryDocuments,
    NoDatabaseError,
    memory_engine,
    override_documents,
)

ENTITY = "t.Widget"


@pytest.fixture
def docs() -> Iterator[InMemoryDocuments]:
    """An empty in-memory documents backend behind ``erp_core.sdk``."""
    with InMemoryDocuments(name_prefixes={ENTITY: "W"}).install() as installed:
        yield installed


async def _widget(engine: sdk.EngineHandle, **values: Any) -> dict[str, Any]:
    return await sdk.create_document(engine, ENTITY, {"widget_name": "Acme", **values})


async def test_created_documents_look_like_engine_documents(docs: InMemoryDocuments) -> None:
    engine = memory_engine()

    created = await _widget(engine, price=Decimal("9.90"), owner=engine.user_id)

    assert created["name"] == "W-00001"
    assert created["docstatus"] == 0
    assert created["version"] == 1
    assert created["tenant_id"] == str(engine.tenant_id)
    assert created["owner_id"] == str(engine.user_id)
    assert created["price"] == "9.90"
    assert created["owner"] == str(engine.user_id)
    assert await sdk.read_document(engine, ENTITY, UUID(created["id"])) == created
    assert docs.documents(engine.tenant_id, ENTITY) == [created]


async def test_documents_read_together(docs: InMemoryDocuments) -> None:
    engine = memory_engine()
    made = [await _widget(engine, lines=[{"n": 1}, {"n": 2}]) for _ in range(2)]
    first, second = [UUID(item["id"]) for item in made]

    async def together(*ids: UUID, by: EngineHandle = engine, rows: int = 4) -> list[Any]:
        return [page async for page in sdk.read_documents(by, ENTITY, ids, max_rows=rows)]

    assert await together(second, first, second) == [[made[1], made[0]]]
    assert await together() == []
    with pytest.raises(errors.ValidationError) as refused:
        await together(first, second, rows=3)
    assert refused.value.code == "too_many_rows"
    with pytest.raises(errors.NotFound):
        await together(first, by=memory_engine())
    assert docs.documents(engine.tenant_id, ENTITY) == made


async def test_tenants_never_see_each_others_documents(docs: InMemoryDocuments) -> None:
    tenant_a, tenant_b = memory_engine(), memory_engine()
    created = await _widget(tenant_a)
    document_id = UUID(created["id"])
    submitted = UUID((await _widget(tenant_a))["id"])
    await sdk.submit_document(tenant_a, ENTITY, submitted, {"version": 1})

    with pytest.raises(errors.NotFound) as missing:
        await sdk.read_document(tenant_b, ENTITY, document_id)
    with pytest.raises(errors.NotFound):
        await sdk.patch_document(tenant_b, ENTITY, document_id, {"version": 1, "x": 1})
    with pytest.raises(errors.NotFound):
        await sdk.submit_document(tenant_b, ENTITY, document_id, {"version": 1})
    with pytest.raises(errors.NotFound):
        await sdk.cancel_document(tenant_b, ENTITY, submitted, {"version": 2})
    assert (missing.value.code, missing.value.params) == ("not_found", {"entity": ENTITY})
    assert (await sdk.list_documents(tenant_b, ENTITY))["items"] == []
    # Name counters are per tenant too, like naming series.
    assert (await _widget(tenant_b))["name"] == "W-00001"
    assert [row["docstatus"] for row in docs.documents(tenant_a.tenant_id, ENTITY)] == [0, 1]


async def test_patch_needs_the_current_version(docs: InMemoryDocuments) -> None:
    engine = memory_engine()
    created = await _widget(engine)
    document_id = UUID(created["id"])

    patched = await sdk.patch_document(engine, ENTITY, document_id, {"version": 1, "x": "y"})
    with pytest.raises(errors.ConflictError) as stale:
        await sdk.patch_document(engine, ENTITY, document_id, {"version": 1, "x": "z"})
    with pytest.raises(errors.ValidationError) as missing:
        await sdk.patch_document(engine, ENTITY, document_id, {"x": "z"})
    with pytest.raises(errors.ValidationError) as not_int:
        await sdk.patch_document(engine, ENTITY, document_id, {"version": "2", "x": "z"})

    assert patched["x"] == "y"
    assert patched["version"] == 2
    assert stale.value.code == "stale_version"
    assert stale.value.details["current_version"] == 2
    assert (missing.value.code, not_int.value.code) == ("required", "invalid")
    assert docs.documents(engine.tenant_id, ENTITY)[0]["x"] == "y"


@pytest.mark.parametrize(
    "field",
    ["id", "tenant_id", "name", "docstatus", "owner_id", "created_at", "modified_by", "version"],
)
async def test_standard_columns_are_read_only(docs: InMemoryDocuments, field: str) -> None:
    engine = memory_engine()
    created = await _widget(engine)

    with pytest.raises(errors.ValidationError) as on_create:
        await _widget(engine, **{field: "forged"})
    if field != "version":
        with pytest.raises(errors.ValidationError) as on_patch:
            await sdk.patch_document(
                engine, ENTITY, UUID(created["id"]), {"version": 1, field: "forged"}
            )
        assert on_patch.value.field_errors[0]["field"] == field

    assert (on_create.value.code, on_create.value.params) == ("invalid", {"entity": ENTITY})
    assert on_create.value.field_errors == [
        {"field": field, "code": "invalid", "message": f"field {field!r} is read-only"}
    ]
    assert docs.documents(engine.tenant_id, ENTITY) == [created]


async def test_submit_and_cancel_walk_the_docstatus(docs: InMemoryDocuments) -> None:
    engine = memory_engine()
    document_id = UUID((await _widget(engine))["id"])

    with pytest.raises(errors.ValidationError):
        await sdk.cancel_document(engine, ENTITY, document_id, {"version": 1})
    with pytest.raises(errors.ConflictError) as stale:
        await sdk.submit_document(engine, ENTITY, document_id, {"version": 7})
    submitted = await sdk.submit_document(
        engine, ENTITY, document_id, {"version": 1, "widget_name": "ignored"}
    )
    with pytest.raises(errors.ValidationError) as frozen:
        await sdk.patch_document(engine, ENTITY, document_id, {"version": 2, "x": 1})
    with pytest.raises(errors.ValidationError):
        await sdk.submit_document(engine, ENTITY, document_id, {"version": 2})
    cancelled = await sdk.cancel_document(engine, ENTITY, document_id, {"version": 2})
    with pytest.raises(errors.ValidationError) as read_only:
        await sdk.patch_document(engine, ENTITY, document_id, {"version": 3, "x": 1})

    assert stale.value.details["current_version"] == 1
    assert (submitted["docstatus"], cancelled["docstatus"]) == (1, 2)
    assert submitted["widget_name"] == "Acme"  # lifecycle bodies carry only ``version``
    assert frozen.value.field_errors[0]["field"] == "x"
    assert read_only.value.field_errors[0]["field"] == "docstatus"
    assert cancelled["version"] == 3
    assert len(docs.documents(engine.tenant_id, ENTITY)) == 1


async def test_outdated_version_conflicts_before_the_docstatus(docs: InMemoryDocuments) -> None:
    """Like the engine (#404): a version the document has left is 409, not 400."""
    engine = memory_engine()
    document_id = UUID((await _widget(engine))["id"])

    await sdk.submit_document(engine, ENTITY, document_id, {"version": 1})
    with pytest.raises(errors.ConflictError) as resubmitted:
        await sdk.submit_document(engine, ENTITY, document_id, {"version": 1})
    await sdk.cancel_document(engine, ENTITY, document_id, {"version": 2})
    with pytest.raises(errors.ConflictError) as recancelled:
        await sdk.cancel_document(engine, ENTITY, document_id, {"version": 2})

    assert resubmitted.value.details["current_version"] == 2
    assert recancelled.value.details["current_version"] == 3


async def test_a_draft_is_deleted_and_a_cancelled_document_hidden(
    docs: InMemoryDocuments,
) -> None:
    engine = memory_engine()
    draft, other = [UUID((await _widget(engine))["id"]) for _ in range(2)]

    with pytest.raises(errors.ConflictError):
        await sdk.delete_document(engine, ENTITY, draft, {"version": 7})
    assert await sdk.delete_document(engine, ENTITY, draft, {"version": 1}) is None
    with pytest.raises(errors.NotFound):
        await sdk.read_document(engine, ENTITY, draft)

    await sdk.submit_document(engine, ENTITY, other, {"version": 1})
    with pytest.raises(errors.ValidationError):
        await sdk.delete_document(engine, ENTITY, other, {"version": 2})
    await sdk.cancel_document(engine, ENTITY, other, {"version": 2})
    hidden = await sdk.delete_document(engine, ENTITY, other, {"version": 3})
    assert hidden is not None
    assert (hidden["docstatus"], hidden["version"]) == (2, 4)
    assert hidden["deleted_at"] is not None
    assert docs.documents(engine.tenant_id, ENTITY) == []

    kept = UUID((await _widget(engine))["id"])
    docs.deny(ENTITY, "delete")
    with pytest.raises(errors.PermissionDenied):
        await sdk.delete_document(engine, ENTITY, kept, {"version": 1})
    assert len(docs.documents(engine.tenant_id, ENTITY)) == 1


async def test_allow_on_submit_fields_stay_writable() -> None:
    docs = InMemoryDocuments(allow_on_submit={ENTITY: {"phone"}})
    with docs.install():
        engine = memory_engine()
        document_id = UUID((await _widget(engine))["id"])
        await sdk.submit_document(engine, ENTITY, document_id, {"version": 1})

        patched = await sdk.patch_document(
            engine, ENTITY, document_id, {"version": 2, "phone": "+36-1-555-0100"}
        )

    assert (patched["phone"], patched["docstatus"], patched["version"]) == ("+36-1-555-0100", 1, 3)


async def test_store_is_isolated_from_callers(docs: InMemoryDocuments) -> None:
    engine = memory_engine()
    values: dict[str, Any] = {"widget_name": "Acme", "tags": ["a"]}
    created = await sdk.create_document(engine, ENTITY, values)
    document_id = UUID(created["id"])

    values["tags"].append("from-input")
    created["tags"].append("from-create")
    (await sdk.read_document(engine, ENTITY, document_id))["tags"].append("from-read")
    (await sdk.list_documents(engine, ENTITY))["items"][0]["tags"].append("from-list")
    docs.documents(engine.tenant_id, ENTITY)[0]["tags"].append("from-inspection")
    body: dict[str, Any] = {"version": 1, "meta": {"k": "v"}}
    patched = await sdk.patch_document(engine, ENTITY, document_id, body)
    body["meta"]["k"] = "changed"
    patched["meta"]["k"] = "changed-too"

    stored = await sdk.read_document(engine, ENTITY, document_id)
    assert stored["tags"] == ["a"]
    assert stored["meta"] == {"k": "v"}


async def test_denied_rights_raise_permission_denied(docs: InMemoryDocuments) -> None:
    engine = memory_engine()
    created = await _widget(engine)
    docs.deny(ENTITY, "submit")
    docs.deny(ENTITY, "write")

    with pytest.raises(errors.PermissionDenied):
        await sdk.submit_document(engine, ENTITY, UUID(created["id"]), {"version": 1})
    with pytest.raises(errors.PermissionDenied):
        await sdk.ensure_document_right(engine, ENTITY, "write", created)
    await sdk.ensure_document_right(engine, ENTITY, "read", created)
    assert await sdk.validate_document(engine, ENTITY, {"a": 1}) == {"a": 1}


async def test_list_pages_in_creation_order(docs: InMemoryDocuments) -> None:
    engine = memory_engine()
    names = [(await _widget(engine))["name"] for _ in range(3)]

    first = await sdk.list_documents(engine, ENTITY, limit=2, fields="widget_name")
    second = await sdk.list_documents(engine, ENTITY, limit=2, cursor=first["next_cursor"])

    assert [row["name"] for row in first["items"]] == names[:2]
    assert set(first["items"][0]) == {"id", "name", "widget_name"}
    assert [row["name"] for row in second["items"]] == names[2:]
    assert second["next_cursor"] is None
    with pytest.raises(NotImplementedError):
        await sdk.list_documents(engine, ENTITY, filters='{"field": "x"}')
    assert len(docs.documents(engine.tenant_id, ENTITY)) == 3


async def test_database_access_on_the_double_fails_loudly() -> None:
    engine = memory_engine()

    with pytest.raises(NoDatabaseError, match="no database"):
        await engine.tx.connection.fetch("SELECT 1")


def test_override_routes_documents_and_nests() -> None:
    outer, inner = InMemoryDocuments(), InMemoryDocuments()

    with override_documents(outer):
        assert backend.document_backend() is outer
    assert not hasattr(backend, "override_documents")  # test-only, lives in erp_core.testing

    with outer.install():
        assert backend.document_backend() is outer
        with inner.install():
            assert backend.document_backend() is inner
        assert backend.document_backend() is outer


def test_missing_engine_is_a_clear_error() -> None:
    with pytest.raises(RuntimeError, match=r"erp\.sdk:nope"):
        backend.load_entry_point("nope")


class _FakeEntryPoint:
    """An entry point declared by ``dist`` (only what the selection reads)."""

    def __init__(self, dist: str) -> None:
        self.dist = SimpleNamespace(name=dist)


def test_only_the_engine_distribution_may_declare_the_backend() -> None:
    engine = _FakeEntryPoint("erp_api")

    assert backend.select_entry_point("engine", [engine]) is engine
    with pytest.raises(RuntimeError, match=r"reserved for the engine.*justerp-module-evil"):
        backend.select_entry_point("engine", [engine, _FakeEntryPoint("justerp-module-evil")])
    with pytest.raises(RuntimeError, match=r"refusing.*justerp-module-evil"):
        backend.select_entry_point("host", [_FakeEntryPoint("justerp_module.evil")])
    with pytest.raises(RuntimeError, match="found 2"):
        backend.select_entry_point("engine", [engine, _FakeEntryPoint("erp-api")])
    with pytest.raises(RuntimeError, match="found 0"):
        backend.select_entry_point("engine", [])


def test_sdk_version_is_semver() -> None:
    major, minor, patch = (int(part) for part in sdk.SDK_VERSION.split("."))
    assert (major, minor, patch) >= (1, 0, 0)


_WORKFLOW: dict[str, Any] = {
    "workflow": "Widget approval",
    "states": [
        {"name": "New", "docstatus": 0},
        {"name": "Approved", "docstatus": 1},
        {"name": "Void", "docstatus": 2},
    ],
    "transitions": [
        {"name": "Approve", "from": "New", "to": "Approved", "roles": ["Boss"]},
        {"name": "Void it", "from": "Approved", "to": "Void", "roles": ["Boss"]},
    ],
}


async def test_a_workflow_replaces_the_plain_submit_and_cancel() -> None:
    docs = InMemoryDocuments(workflows={ENTITY: _WORKFLOW})
    boss, clerk = memory_engine(roles=("Boss",)), memory_engine(roles=("Clerk",))
    with docs.install():
        for engine, actions in ((boss, ["Approve"]), (clerk, [])):
            created = await _widget(engine)
            document_id = UUID(created["id"])
            assert created["workflow_state"] == "New"
            with pytest.raises(errors.ValidationError) as caught:
                await sdk.submit_document(engine, ENTITY, document_id, {"version": 1})
            assert caught.value.details["workflow_actions"] == actions
            with pytest.raises(errors.ConflictError):
                await sdk.submit_document(engine, ENTITY, document_id, {"version": 2})

            # The reason is judged first, as in the engine: before the version.
            for call in (sdk.submit_document, sdk.cancel_document):
                with pytest.raises(errors.ValidationError, match="reason"):
                    await call(engine, ENTITY, document_id, {}, skip_workflow=" ")
            submitted = await sdk.submit_document(
                engine, ENTITY, document_id, {"version": 1}, skip_workflow="derived"
            )
            assert (submitted["docstatus"], submitted["workflow_state"]) == (1, "Approved")
            with pytest.raises(errors.ValidationError, match="already submitted"):
                await sdk.submit_document(engine, ENTITY, document_id, {"version": 2})
            with pytest.raises(errors.ValidationError, match="approval workflow"):
                await sdk.cancel_document(engine, ENTITY, document_id, {"version": 2})
            cancelled = await sdk.cancel_document(
                engine, ENTITY, document_id, {"version": 2}, skip_workflow="undone"
            )
            assert (cancelled["docstatus"], cancelled["workflow_state"]) == (2, "Void")
            assert docs.workflow_skips[-2:] == [
                (ENTITY, created["id"], "derived"),
                (ENTITY, created["id"], "undone"),
            ]


async def test_plain_cancel_stays_when_the_workflow_does_not_cancel() -> None:
    workflow = {
        **_WORKFLOW,
        "states": _WORKFLOW["states"][:2],
        "transitions": _WORKFLOW["transitions"][:1],
    }
    docs = InMemoryDocuments(workflows={ENTITY: workflow})
    engine = memory_engine()
    with docs.install():
        created = await _widget(engine)
        document_id = UUID(created["id"])
        await sdk.submit_document(
            engine, ENTITY, document_id, {"version": 1}, skip_workflow="derived"
        )
        cancelled = await sdk.cancel_document(
            engine, ENTITY, document_id, {"version": 2}, skip_workflow="nothing to skip"
        )
    assert (cancelled["docstatus"], cancelled["workflow_state"]) == (2, None)
    assert [reason for _, _, reason in docs.workflow_skips] == ["derived"]


async def test_the_double_refuses_like_the_engine() -> None:
    """The workflow answers a cancel in every state; without ``write`` no action is named."""
    docs = InMemoryDocuments(workflows={ENTITY: _WORKFLOW})
    engine = memory_engine(roles=("Boss",))
    with docs.install():
        document_id = UUID((await _widget(engine))["id"])
        for actions in (["Approve"], []):
            with pytest.raises(errors.ValidationError) as caught:
                await sdk.cancel_document(engine, ENTITY, document_id, {"version": 1})
            assert caught.value.details["workflow_actions"] == actions
            docs.deny(ENTITY, "write")
