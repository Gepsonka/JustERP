"""The API app as the module SDK's engine (issue #347).

The SDK finds this adapter through the ``erp.sdk`` entry points; these pin
that wiring and the pure building blocks it forwards. Document operations
through the adapter are covered end to end by the module suites (CRM lead
conversion, import dry runs, reporting builders) on a live database.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from importlib.metadata import entry_points
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from erp_api import main, models, sdk_backend
from erp_api.main import create_app
from erp_api.resource import lifecycle, read, write
from erp_api.sdk_backend import ApiEngineBackend
from erp_core import errors, sdk, testing
from erp_core.controllers import ControllerRegistry
from erp_core.hooks import HookRegistry
from erp_core.permissions import PermissionBundle
from erp_core.registries import EngineRegistries
from erp_core.sdk import EngineHandle, backend, http, query
from erp_core.testing import memory_engine


def test_entry_point_resolves_to_the_api_adapter() -> None:
    assert isinstance(backend.engine_backend(), ApiEngineBackend)
    assert backend.engine_backend() is backend.engine_backend()


def test_app_refuses_to_start_without_a_usable_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse() -> None:
        raise RuntimeError("The module SDK needs exactly one engine providing erp.sdk:engine")

    monkeypatch.setattr(main, "engine_backend", refuse)

    with pytest.raises(RuntimeError, match="exactly one engine"):
        main.create_app(module_routers=())


def test_real_entry_points_come_from_the_engine_distribution() -> None:
    for name in ("engine", "host"):
        found = list(entry_points(group=backend.ENTRY_POINT_GROUP, name=name))
        assert backend.select_entry_point(name, found).dist.name == "erp-api"


def test_documents_default_to_the_engine() -> None:
    assert backend.document_backend() is backend.engine_backend()


def test_query_blocks_forward_to_the_engine() -> None:
    assert query.split_table("crm.customer") == ("crm", "customer")
    assert query.offset_placeholders("a = $1 AND b = $2", 3) == "a = $4 AND b = $5"
    assert query.check_identifier("column", "customer_name") == "customer_name"
    with pytest.raises(errors.IntegrationError):
        query.check_identifier("column", 'x"; DROP')
    assert {"id", "name", "version"} <= query.readable_standard_fields()
    assert query.aggregate_sql("count", None) == ("COUNT(*)", "COUNT(*)", None)


def test_problem_response_is_problem_json() -> None:
    response = http.problem_response(409, "about:blank", "Conflict", detail="stale")

    assert response.status_code == 409
    assert response.media_type == "application/problem+json"
    assert json.loads(bytes(response.body)) == {
        "type": "about:blank",
        "title": "Conflict",
        "status": 409,
        "detail": "stale",
    }


def test_testing_host_builds_the_app() -> None:
    app = testing.create_app(module_routers=())

    assert app.title == create_app(module_routers=()).title
    testing.clear_module_enabled_cache()


# ---------------------------------------------------------------------------
# Forwarding: every SDK document operation reaches the right engine call
# ---------------------------------------------------------------------------
class _Spy:
    """Records each call and returns a fixed result."""

    def __init__(self, result: Any = None) -> None:
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
        self.result = result

    async def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append((args, kwargs))
        return self.result


DOC_ID = UUID("00000000-0000-4000-8000-000000000347")


@pytest.mark.parametrize(
    ("operation", "target", "call", "expected"),
    [
        (
            "create_document",
            (write, "create_document"),
            lambda engine: sdk.create_document(engine, "t.W", {"a": 1}),
            lambda engine: ((engine, "t.W", {"a": 1}), {}),
        ),
        (
            "read_document",
            (read, "read_document"),
            lambda engine: sdk.read_document(engine, "t.W", DOC_ID, fields="a"),
            lambda engine: ((engine, "t.W", DOC_ID), {"fields": "a"}),
        ),
        (
            "list_documents",
            (read, "list_documents"),
            lambda engine: sdk.list_documents(engine, "t.W", filters="{}", limit=5, cursor="c"),
            lambda engine: (
                (engine, "t.W"),
                {"filters": "{}", "fields": None, "order_by": None, "limit": 5, "cursor": "c"},
            ),
        ),
        (
            "patch_document",
            (write, "patch_document"),
            lambda engine: sdk.patch_document(engine, "t.W", DOC_ID, {"version": 1}),
            lambda engine: ((engine, "t.W", DOC_ID, {"version": 1}), {}),
        ),
        (
            "submit_document",
            (lifecycle, "submit_document"),
            lambda engine: sdk.submit_document(engine, "t.W", DOC_ID, {"version": 2}),
            lambda engine: ((engine, "t.W", DOC_ID, {"version": 2}), {"skip_workflow": None}),
        ),
        (
            "cancel_document",
            (lifecycle, "cancel_document"),
            lambda engine: sdk.cancel_document(
                engine, "t.W", DOC_ID, {"version": 3}, skip_workflow="why"
            ),
            lambda engine: ((engine, "t.W", DOC_ID, {"version": 3}), {"skip_workflow": "why"}),
        ),
        (
            "delete_document",
            (lifecycle, "delete_document"),
            lambda engine: sdk.delete_document(engine, "t.W", DOC_ID, {"version": 4}),
            lambda engine: ((engine, "t.W", DOC_ID, {"version": 4}), {}),
        ),
    ],
)
async def test_document_operations_forward_to_the_engine(
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    target: tuple[Any, str],
    call: Callable[[EngineHandle], Awaitable[Any]],
    expected: Callable[[EngineHandle], tuple[tuple[Any, ...], dict[str, Any]]],
) -> None:
    spy = _Spy({"operation": operation})
    monkeypatch.setattr(*target, spy)
    engine = memory_engine()

    assert await call(engine) == {"operation": operation}
    assert spy.calls == [expected(engine)]


async def test_reading_many_forwards_to_the_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []

    async def pages(*args: Any, **more: Any) -> AsyncIterator[list[dict[str, Any]]]:
        calls.append((args, more))
        yield [{"id": "a"}]

    monkeypatch.setattr(read, "read_documents", pages)
    engine = memory_engine()
    found = [page async for page in sdk.read_documents(engine, "t.W", [DOC_ID], max_rows=9)]
    assert found == [[{"id": "a"}]]
    assert calls == [((engine, "t.W", [DOC_ID]), {"max_rows": 9})]


async def test_ensure_document_right_judges_the_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """The rule itself is tested on documents in ``test_access_table.py``."""
    bundle = PermissionBundle(entity_key="t.W")
    asked: list[tuple[Any, ...]] = []

    async def held(*args: Any) -> bool:
        asked.append(args)
        return bool(args[-1] == "write")

    monkeypatch.setattr(sdk_backend, "_bundle_for", _Spy(bundle))
    monkeypatch.setattr(sdk_backend, "_read_spec", _Spy(("spec", "id")))
    monkeypatch.setattr(sdk_backend, "right_held", held)
    engine = memory_engine(roles=("Sales User",))
    document = {"id": str(DOC_ID), "owner_id": str(engine.user_id)}

    await sdk.ensure_document_right(engine, "t.W", "write", document)
    with pytest.raises(errors.PermissionDenied):
        await sdk.ensure_document_right(engine, "t.W", "submit", document)

    assert asked == [
        (engine, bundle, "spec", document, "write"),
        (engine, bundle, "spec", document, "submit"),
    ]


async def test_validate_document_runs_the_pre_insert_checks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compiled, spec = (
        SimpleNamespace(fields=[]),
        SimpleNamespace(
            writable={"a"},
            required=set(),
            not_null=frozenset(),
            no_blank=frozenset(),
            writable_child_targets={},
            child_targets={},
        ),
    )
    steps: list[str] = []

    async def compile_entity(tx: Any, *, tenant_id: UUID, entity_key: str) -> tuple[Any, str]:
        steps.append(f"compile {entity_key}")
        return compiled, "etag-1"

    def write_spec(tenant_id: str, entity_key: str, entity: Any, etag: str) -> Any:
        assert (entity, etag) == (compiled, "etag-1")
        return spec

    def validate_values(entity_key: str, got_spec: Any, body: dict[str, Any]) -> dict[str, Any]:
        assert got_spec is spec
        steps.append("values")
        return {**body, "coerced": True}

    async def validate_kernel(entity_key: str, values: dict[str, Any], **_: Any) -> None:
        steps.append("kernel")

    async def validate_links(engine: EngineHandle, **kwargs: Any) -> None:
        assert kwargs["values"] == {"a": 1, "coerced": True}
        steps.append("links")

    class _Hooks:
        async def dispatch(self, entity_key: str, event: str, doc: Any, ctx: Any, **_: Any) -> None:
            assert doc["docstatus"] == 0
            steps.append(event)

    monkeypatch.setattr(sdk_backend, "get_compiled_entity", compile_entity)
    monkeypatch.setattr(models, "get_write_spec", write_spec)
    monkeypatch.setattr(write, "validate_write_values", validate_values)
    monkeypatch.setattr(write, "validate_kernel_document", validate_kernel)
    monkeypatch.setattr(write, "_validate_link_values", validate_links)
    registries = EngineRegistries(
        controllers=ControllerRegistry(), hooks=cast("HookRegistry", _Hooks())
    )
    engine = memory_engine(registries=registries)
    monkeypatch.setattr(engine.permissions, "for_user_permissions", _Spy([]))

    validated = await sdk.validate_document(engine, "t.W", {"a": 1})

    assert validated == {"a": 1, "coerced": True}
    assert steps == ["compile t.W", "values", "kernel", "links", "before_validate", "validate"]
