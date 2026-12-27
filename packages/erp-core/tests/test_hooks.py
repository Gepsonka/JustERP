"""Hook registry: full event set, priority + dependency ordering, ctx, dispatch.

The fake context below stands in for the transaction context built in
parallel (issue #5): the hooks module only depends on the
``HookContext`` protocol, never on database code.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

import pydantic
import pytest
from erp_core.errors import ValidationError
from erp_core.hooks import (
    HOOK_EVENTS,
    HookContext,
    HookDependencyError,
    HookRegistry,
    HookRegistryError,
    UnknownHookEventError,
    dispatch_hooks,
    get_hooks,
    hook,
)
from erp_core.modules.features import FeaturesView
from erp_core.services import ServiceRegistry


class SaleDoc:
    """Minimal document stand-in for hook tests."""

    def __init__(self, name: str = "SO-001", total: int = 0) -> None:
        self.name = name
        self.total = total


class FakeHookContext(HookContext):
    """In-memory ``HookContext``: permission checks are assumed, sudo is recorded."""

    def __init__(self, tenant_id: UUID | None = None) -> None:
        self.tenant_id: UUID = tenant_id if tenant_id is not None else uuid4()
        self.user_id: UUID | None = uuid4()
        self.got: list[tuple[str, Any]] = []
        self.inserted: list[tuple[str, Mapping[str, Any]]] = []
        self.emitted: list[tuple[str, Mapping[str, Any] | None]] = []
        self.sudo_calls: list[str] = []
        self._store: dict[tuple[str, Any], Any] = {}
        self._settings_docs: dict[str, dict[str, Any]] = {}

    @property
    def provided_fields(self) -> frozenset[str]:
        return frozenset()

    @property
    def emptied_fields(self) -> frozenset[str]:
        return frozenset()

    @property
    def sent_fields(self) -> frozenset[str]:
        return frozenset()

    @property
    def amended_from(self) -> Mapping[str, Any] | None:
        return None

    @property
    def new_rows(self) -> Mapping[str, Sequence[Mapping[str, Any]]]:
        return {}

    @property
    def features(self) -> FeaturesView:
        raise NotImplementedError

    @property
    def services(self) -> ServiceRegistry:
        return ServiceRegistry()

    def seed(self, entity: str, document_id: Any, doc: Any) -> None:
        self._store[(entity, document_id)] = doc

    def seed_settings(self, entity: str, values: Mapping[str, Any]) -> None:
        """Seed one singleton settings document for :meth:`settings` (issue #37)."""
        self._settings_docs[entity] = dict(values)

    async def get(self, entity: str, document_id: Any) -> Any:
        self.got.append((entity, document_id))
        return self._store[(entity, document_id)]

    async def insert(self, entity: str, values: Mapping[str, Any]) -> Any:
        record = dict(values)
        self.inserted.append((entity, record))
        return {"entity": entity, **record}

    async def settings(self, entity: str) -> Any:
        """Frozen typed snapshot of a seeded singleton document (issue #37)."""
        if entity not in self._settings_docs:
            raise ValidationError(f"{entity} is not a singleton settings entity")
        from erp_core.metadata.compiler import CompiledEntity, CompiledField
        from erp_core.settings import build_settings_model, snapshot_from_stored

        stored = self._settings_docs[entity]
        module = entity.partition(".")[0] or entity
        compiled = CompiledEntity(
            key=entity,
            module=module,
            table=f"{module}.settings",
            label=entity,
            metadata_version=1,
            singleton=True,
            fields=[
                CompiledField(
                    name=name,
                    type="data",
                    label=name,
                    storage="column",
                    module=module,
                )
                for name in stored
            ],
        )
        return snapshot_from_stored(build_settings_model(compiled), compiled, stored)

    def emit(self, event_type: str, payload: Mapping[str, Any] | None = None) -> None:
        self.emitted.append((event_type, payload))

    def sudo(self, *, reason: str) -> HookContext:
        if not reason.strip():
            raise ValueError("sudo() requires a non-blank reason for the audit log.")
        self.sudo_calls.append(reason)
        return self


def test_hook_registry_orders_by_priority() -> None:
    async def second(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    async def first(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    registry = HookRegistry()
    registry.register("test.Doc", "before_insert", second, priority=20)
    registry.register("test.Doc", "before_insert", first, priority=5)

    assert registry.hooks_for("test.Doc", "before_insert") == [first, second]


async def test_all_arch_events_accepted_and_dispatchable() -> None:
    """Every section 10.3 event registers and dispatches to its hooks."""
    assert len(HOOK_EVENTS) == 13
    registry = HookRegistry()
    calls: list[str] = []

    for event in HOOK_EVENTS:

        async def on_event(doc: SaleDoc, ctx: HookContext, _event: str = event) -> None:
            calls.append(_event)

        registry.register("arch.Doc", event, on_event, module="arch")  # type: ignore[arg-type]

    for event in HOOK_EVENTS:
        await registry.dispatch("arch.Doc", event, SaleDoc(), FakeHookContext())  # type: ignore[arg-type]
    assert sorted(calls) == sorted(HOOK_EVENTS)


def test_unknown_event_rejected_at_registration() -> None:
    registry = HookRegistry()

    async def hook_fn(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    with pytest.raises(UnknownHookEventError, match="Unknown hook event 'before_save'"):
        registry.register("test.Doc", "before_save", hook_fn)  # type: ignore[arg-type]


def test_unknown_event_rejected_by_decorator() -> None:
    with pytest.raises(UnknownHookEventError, match="Unknown hook event"):

        @hook("test.Doc", "before_save")  # type: ignore[arg-type]
        async def hook_fn(doc: SaleDoc, ctx: HookContext) -> None:
            pass


def test_priority_beats_module_order() -> None:
    """A low priority in a late module still runs before a high priority early one."""
    calls: list[str] = []
    registry = HookRegistry()

    async def early_module_hook(doc: SaleDoc, ctx: HookContext) -> None:
        calls.append("early")

    async def late_module_hook(doc: SaleDoc, ctx: HookContext) -> None:
        calls.append("late")

    registry.register(
        "sales.SalesOrder", "validate", early_module_hook, module="sales", priority=200
    )
    registry.register(
        "sales.SalesOrder", "validate", late_module_hook, module="loyalty", priority=10
    )
    registry.freeze(
        module_order=["sales", "loyalty"],
        dependencies={"loyalty": ["sales"]},
    )

    assert registry.hooks_for("sales.SalesOrder", "validate") == [
        late_module_hook,
        early_module_hook,
    ]


def test_same_priority_tie_breaks_by_module_dependency_order() -> None:
    """Registered out of order on purpose: module_order decides, not registration."""
    calls: list[str] = []
    registry = HookRegistry()

    async def loyalty_hook(doc: SaleDoc, ctx: HookContext) -> None:
        calls.append("loyalty")

    async def discounts_hook(doc: SaleDoc, ctx: HookContext) -> None:
        calls.append("discounts")

    registry.register("sales.SalesOrder", "on_submit", loyalty_hook, module="loyalty", priority=50)
    registry.register(
        "sales.SalesOrder", "on_submit", discounts_hook, module="discounts", priority=50
    )
    registry.freeze(
        module_order=["sales", "discounts", "loyalty"],
        dependencies={"discounts": ["sales"], "loyalty": ["sales"]},
    )

    assert registry.hooks_for("sales.SalesOrder", "on_submit") == [
        discounts_hook,
        loyalty_hook,
    ]


def test_same_module_and_priority_falls_back_to_registration_order() -> None:
    registry = HookRegistry()

    async def one(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    async def two(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    registry.register("sales.SalesOrder", "validate", one, module="sales")
    registry.register("sales.SalesOrder", "validate", two, module="sales")
    registry.freeze(module_order=["sales"])

    assert registry.hooks_for("sales.SalesOrder", "validate") == [one, two]


def test_unfrozen_registry_orders_by_priority_then_registration() -> None:
    """Without freeze (no module order yet) hooks run by priority, then registration."""
    registry = HookRegistry()

    async def a(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    async def b(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    async def c(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    registry.register("test.Doc", "before_delete", a, module="zebra", priority=10)
    registry.register("test.Doc", "before_delete", b, module="alpha", priority=10)
    registry.register("test.Doc", "before_delete", c, module="alpha", priority=5)

    assert registry.hooks_for("test.Doc", "before_delete") == [c, a, b]


def test_hook_module_missing_from_module_order_raises_at_freeze() -> None:
    registry = HookRegistry()

    async def hook_fn(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    registry.register("sales.SalesOrder", "validate", hook_fn, module="discounts")

    with pytest.raises(HookRegistryError, match="not in module_order"):
        registry.freeze(module_order=["sales"])


def test_duplicate_module_order_raises_at_freeze() -> None:
    registry = HookRegistry()
    with pytest.raises(HookRegistryError, match="duplicates"):
        registry.freeze(module_order=["sales", "sales"])


def test_hook_without_declared_dependency_raises_at_freeze() -> None:
    registry = HookRegistry()

    async def hook_fn(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    registry.register("sales.SalesOrder", "validate", hook_fn, module="rogue")
    with pytest.raises(HookDependencyError, match="does not declare a dependency"):
        registry.freeze(
            module_order=["sales", "rogue"],
            dependencies={"rogue": ["test"]},
        )


def test_hook_with_declared_and_transitive_dependency_freezes() -> None:
    registry = HookRegistry()

    async def hook_fn(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    registry.register("sales.SalesOrder", "validate", hook_fn, module="loyalty")
    frozen = registry.freeze(
        module_order=["sales", "discounts", "loyalty"],
        dependencies={"discounts": ["sales"], "loyalty": ["discounts"]},
    )
    assert frozen[("sales.SalesOrder", "validate")] == [hook_fn]


def test_same_module_hook_needs_no_declared_dependency() -> None:
    registry = HookRegistry()

    async def hook_fn(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    registry.register("sales.SalesOrder", "validate", hook_fn, module="sales")
    frozen = registry.freeze(module_order=["sales"], dependencies={"sales": []})
    assert frozen[("sales.SalesOrder", "validate")] == [hook_fn]


def test_dependency_check_skipped_when_not_provided() -> None:
    registry = HookRegistry()

    async def hook_fn(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    registry.register("sales.SalesOrder", "validate", hook_fn, module="rogue")
    frozen = registry.freeze(module_order=["sales", "rogue"])
    assert frozen[("sales.SalesOrder", "validate")] == [hook_fn]


def test_freeze_locks_registration() -> None:
    registry = HookRegistry()

    async def hook_fn(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    registry.register("sales.SalesOrder", "validate", hook_fn, module="sales")
    registry.freeze(module_order=["sales"])

    async def late(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    with pytest.raises(HookRegistryError, match="frozen"):
        registry.register("sales.SalesOrder", "validate", late, module="sales")


def test_registries_are_isolated() -> None:
    async def hook_fn(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    first = HookRegistry()
    second = HookRegistry()
    first.register("sales.SalesOrder", "validate", hook_fn, module="sales")

    assert first.hooks_for("sales.SalesOrder", "validate") == [hook_fn]
    assert second.hooks_for("sales.SalesOrder", "validate") == []
    assert second.entities == []


async def test_global_decorator_registers_in_dependency_order() -> None:
    @hook("glob22.SalesOrder", "before_insert", priority=20, module="glob22x")
    async def second(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    @hook("glob22.SalesOrder", "before_insert", priority=5, module="glob22x")
    async def first(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    assert get_hooks("glob22.SalesOrder", "before_insert") == [first, second]


class OrderController:
    """Owner controller stand-in: the leaf of the dispatch chain."""

    def __init__(self, doc: SaleDoc, log: list[str]) -> None:
        self.doc = doc
        self.log = log

    async def validate(self) -> None:
        self.log.append("controller-validate")

    async def on_submit(self) -> None:
        self.log.append("controller-submit")
        self.doc.total = 42


async def test_dispatch_runs_controller_first_then_hooks_in_order() -> None:
    """Documented dispatch order: owner/mixin method, then hooks by priority."""
    log: list[str] = []
    registry = HookRegistry()

    async def extension_hook(doc: SaleDoc, ctx: HookContext) -> None:
        log.append("hook")
        ctx.emit("sales.SalesOrder.validated", {"name": doc.name})

    registry.register("sales.SalesOrder", "validate", extension_hook, module="sales")
    doc = SaleDoc()
    ctx = FakeHookContext()
    await registry.dispatch(
        "sales.SalesOrder", "validate", doc, ctx, controller=OrderController(doc, log)
    )

    assert log == ["controller-validate", "hook"]
    assert ctx.emitted == [("sales.SalesOrder.validated", {"name": "SO-001"})]


async def test_dispatch_without_matching_controller_method_runs_hooks_only() -> None:
    """before_* events have no controller method: only hooks run."""
    calls: list[str] = []
    registry = HookRegistry()

    async def hook_fn(doc: SaleDoc, ctx: HookContext) -> None:
        calls.append("hook")

    registry.register("sales.SalesOrder", "before_insert", hook_fn, module="sales")
    doc = SaleDoc()
    await registry.dispatch(
        "sales.SalesOrder",
        "before_insert",
        doc,
        FakeHookContext(),
        controller=OrderController(doc, calls),
    )

    assert calls == ["hook"]


async def test_dispatch_unknown_event_raises() -> None:
    registry = HookRegistry()
    with pytest.raises(UnknownHookEventError, match="Unknown hook event"):
        await registry.dispatch("sales.SalesOrder", "before_save", SaleDoc(), FakeHookContext())  # type: ignore[arg-type]


async def test_hook_exception_propagates_unchanged_and_skips_later_hooks() -> None:
    """Acceptance: raising in a hook aborts dispatch so the engine rolls back."""
    calls: list[str] = []
    registry = HookRegistry()
    failure = ValidationError("Bronze customers need approval above 50,000.")

    async def failing_hook(doc: SaleDoc, ctx: HookContext) -> None:
        calls.append("failing")
        raise failure

    async def skipped_hook(doc: SaleDoc, ctx: HookContext) -> None:
        calls.append("skipped")

    registry.register("sales.SalesOrder", "validate", failing_hook, module="sales")
    registry.register("sales.SalesOrder", "validate", skipped_hook, module="sales")

    with pytest.raises(ValidationError, match="need approval") as exc_info:
        await registry.dispatch("sales.SalesOrder", "validate", SaleDoc(), FakeHookContext())

    assert exc_info.value is failure
    assert calls == ["failing"]


async def test_slow_hook_logs_warning_above_configurable_threshold(
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry = HookRegistry()

    async def slow_hook(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    registry.register("sales.SalesOrder", "on_submit", slow_hook, module="sales")
    # Negative threshold keeps the test deterministic without sleeping.
    with caplog.at_level(logging.WARNING, logger="erp_core.hooks"):
        await registry.dispatch(
            "sales.SalesOrder",
            "on_submit",
            SaleDoc(),
            FakeHookContext(),
            slow_threshold_ms=-1.0,
        )

    assert "Slow hook sales.SalesOrder event 'on_submit'" in caplog.text
    assert "async handler" in caplog.text


async def test_fast_hook_logs_no_warning(caplog: pytest.LogCaptureFixture) -> None:
    registry = HookRegistry()

    async def hook_fn(doc: SaleDoc, ctx: HookContext) -> None:
        pass

    registry.register("sales.SalesOrder", "on_submit", hook_fn, module="sales")
    with caplog.at_level(logging.WARNING, logger="erp_core.hooks"):
        await registry.dispatch(
            "sales.SalesOrder",
            "on_submit",
            SaleDoc(),
            FakeHookContext(),
            slow_threshold_ms=1e9,
        )

    assert "Slow hook" not in caplog.text


async def test_hooks_receive_permission_aware_ctx() -> None:
    """Hooks read and write through ctx.get/insert/emit like ARCH section 10.3."""
    registry = HookRegistry()
    ctx = FakeHookContext()
    ctx.seed("test.Widget", "CUST-1", SaleDoc(name="CUST-1", total=60_000))

    async def award_points(doc: SaleDoc, ctx: HookContext) -> None:
        customer = await ctx.get("test.Widget", "CUST-1")
        points = int(customer.total // 100)
        await ctx.insert("loyalty.PointEntry", {"points": points, "source": doc.name})

    registry.register("sales.SalesInvoice", "on_submit", award_points, module="loyalty")
    registry.freeze(
        module_order=["sales", "loyalty"],
        dependencies={"loyalty": ["sales"]},
    )
    await registry.dispatch("sales.SalesInvoice", "on_submit", SaleDoc(), ctx)

    assert ctx.got == [("test.Widget", "CUST-1")]
    assert ctx.inserted == [("loyalty.PointEntry", {"points": 600, "source": "SO-001"})]


async def test_sudo_escalation_is_recorded() -> None:
    """ctx.sudo() is audited: the fake records every escalation with its reason."""
    registry = HookRegistry()
    ctx = FakeHookContext()

    async def privileged_hook(doc: SaleDoc, ctx: HookContext) -> None:
        admin = ctx.sudo(reason="read loyalty ledger hidden from the user")
        await admin.get("loyalty.Ledger", "LED-1")

    ctx.seed("loyalty.Ledger", "LED-1", SaleDoc(name="LED-1"))
    registry.register("sales.SalesOrder", "validate", privileged_hook, module="loyalty")
    await registry.dispatch("sales.SalesOrder", "validate", SaleDoc(), ctx)

    assert ctx.sudo_calls == ["read loyalty ledger hidden from the user"]
    assert ctx.got == [("loyalty.Ledger", "LED-1")]


async def test_sudo_without_reason_is_a_type_error() -> None:
    """The audit reason cannot be skipped: it is required and keyword-only."""
    ctx = FakeHookContext()
    with pytest.raises(TypeError):
        ctx.sudo()  # type: ignore[call-arg]


async def test_sudo_with_blank_reason_is_rejected() -> None:
    """A blank reason would leave an empty audit entry, so it is refused."""
    ctx = FakeHookContext()
    with pytest.raises(ValueError, match="non-blank reason"):
        ctx.sudo(reason="   ")
    assert ctx.sudo_calls == []


async def test_global_dispatch_hooks_runs_controller_and_hooks() -> None:
    log: list[str] = []

    @hook("glob23.SalesOrder", "validate", module="glob23")
    async def extension_hook(doc: SaleDoc, ctx: HookContext) -> None:
        log.append("hook")

    doc = SaleDoc()
    await dispatch_hooks(
        "glob23.SalesOrder",
        "validate",
        doc,
        FakeHookContext(),
        controller=OrderController(doc, log),
    )

    assert log == ["controller-validate", "hook"]


async def test_fake_settings_returns_frozen_snapshot() -> None:
    """The fake serves seeded singletons as frozen snapshots (issue #37)."""
    ctx = FakeHookContext()
    ctx.seed_settings("t37.Settings", {"mode": "auto"})
    snapshot = await ctx.settings("t37.Settings")
    assert snapshot.mode == "auto"
    assert snapshot.model_config.get("frozen") is True
    with pytest.raises(pydantic.ValidationError, match="frozen"):
        snapshot.mode = "manual"


async def test_fake_settings_rejects_unknown_entity() -> None:
    """Unknown (or non-singleton) keys fail with a clear error."""
    ctx = FakeHookContext()
    with pytest.raises(ValidationError, match="not a singleton settings entity"):
        await ctx.settings("t37.Missing")


async def test_value_error_from_hook_maps_to_validation_error() -> None:
    """A bare ``ValueError`` from a hook is a 400, not a 500 (issue #192)."""
    registry = HookRegistry()

    async def bad_hook(doc: SaleDoc, ctx: HookContext) -> None:
        raise ValueError("bad quantity")

    registry.register("sales.SalesOrder", "validate", bad_hook, module="sales")
    with pytest.raises(ValidationError, match="bad quantity"):
        await registry.dispatch("sales.SalesOrder", "validate", SaleDoc(), FakeHookContext())


async def test_value_error_from_controller_method_maps_to_validation_error() -> None:
    """The controller method runs inside ``dispatch``: same mapping."""
    registry = HookRegistry()

    class BadController:
        async def validate(self) -> None:
            raise ValueError("bad total")

    with pytest.raises(ValidationError, match="bad total"):
        await registry.dispatch(
            "sales.SalesOrder",
            "validate",
            SaleDoc(),
            FakeHookContext(),
            controller=BadController(),
        )


async def test_value_error_from_run_maps_to_validation_error() -> None:
    """The pass-through ``run`` path maps ``ValueError`` the same way."""
    registry = HookRegistry()

    async def bad_hook(doc: SaleDoc, ctx: HookContext) -> None:
        raise ValueError("bad via run")

    registry.register("sales.SalesOrder", "validate", bad_hook, module="sales")
    with pytest.raises(ValidationError, match="bad via run"):
        await registry.run("sales.SalesOrder", "validate", SaleDoc(), FakeHookContext())


async def test_type_error_key_error_and_runtime_error_propagate_unchanged() -> None:
    """Only ``ValueError`` maps: anything else escapes untouched (still a 500)."""
    failures = [TypeError("nope"), KeyError("missing"), RuntimeError("boom")]
    for failure in failures:
        registry = HookRegistry()

        async def failing_hook(
            doc: SaleDoc, ctx: HookContext, _failure: Exception = failure
        ) -> None:
            raise _failure

        registry.register("sales.SalesOrder", "validate", failing_hook, module="sales")
        with pytest.raises(type(failure)) as exc_info:
            await registry.dispatch("sales.SalesOrder", "validate", SaleDoc(), FakeHookContext())
        assert exc_info.value is failure
