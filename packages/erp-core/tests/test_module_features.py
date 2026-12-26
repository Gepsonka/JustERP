"""Feature dependencies with graceful degradation (``ARCHITECTURE.md`` §9.12).

Neutral scratch modules throughout (never a business module): ``courier``
provides ``post.send`` and ``post.tracking``; ``shop`` uses ``post.send``
with ``skip`` and ``post.tracking`` with ``log``; ``ledger`` uses
``post.send`` with ``error``. Every behavior runs with and without the
provider, proving the user module installs, runs, and passes either way.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import pytest
from erp_core import errors
from erp_core.modules.errors import DuplicateFeatureError, ModuleRegistrationError
from erp_core.modules.features import (
    FEATURE_CACHE_TTL_SECONDS,
    DegradationEntry,
    FeatureRegistry,
    FeatureSkipped,
    build_degradation,
    features_for,
    format_degradation,
    get_feature_manifests,
    get_feature_registry,
    invalidate_feature_cache,
    is_skipped,
    resolve_feature_providers,
    resolve_feature_status,
    set_feature_manifests,
    set_feature_registry,
)
from erp_core.modules.manifest import AvailableWhen, FeatureUse, ModuleManifest
from erp_core.modules.registration import Module, ModuleEntry, register_modules
from erp_core.services import ServiceRegistry

_C_RUNTIME = "msvcrt" if sys.platform == "win32" else "c"


@pytest.fixture(autouse=True)
def _fresh_process_state() -> Any:
    previous = (get_feature_registry(), get_feature_manifests())
    set_feature_registry(FeatureRegistry())
    set_feature_manifests({})
    invalidate_feature_cache()
    yield
    set_feature_registry(previous[0])
    set_feature_manifests(previous[1])
    invalidate_feature_cache()


def provider_manifest() -> ModuleManifest:
    return ModuleManifest(
        name="courier",
        version="1.0.0",
        provides_features=("post.send", "post.tracking"),
        available_when=(AvailableWhen(kind="config", name="POST_API_KEY"),),
    )


def shop_manifest() -> ModuleManifest:
    return ModuleManifest(
        name="shop",
        version="1.0.0",
        uses=(
            FeatureUse(feature="post.send", fallback="skip", reason="Order confirmations"),
            FeatureUse(feature="post.tracking", fallback="log"),
        ),
    )


def ledger_manifest() -> ModuleManifest:
    return ModuleManifest(
        name="ledger",
        version="1.0.0",
        uses=(FeatureUse(feature="post.send", fallback="error"),),
    )


class CourierModule(Module):
    """Scratch provider: ``post.send`` plus an availability-only flag."""

    name = "courier"

    def register(self, ctx: Any) -> None:
        async def send(to: str, body: str) -> str:
            return f"sent to {to}: {body}"

        ctx.features.provide("post.send", send)
        ctx.features.provide("post.tracking")


class ShopModule(Module):
    """Scratch user: works with and without ``courier``."""

    name = "shop"

    def register(self, ctx: Any) -> None:
        return None


def test_resolve_feature_providers_maps_owner() -> None:
    providers = resolve_feature_providers({"courier": provider_manifest(), "shop": shop_manifest()})

    assert providers == {"post.send": "courier", "post.tracking": "courier"}


def test_duplicate_providers_fail_with_both_names() -> None:
    other = ModuleManifest(name="pigeon", version="1.0.0", provides_features=("post.send",))

    with pytest.raises(DuplicateFeatureError, match=r"courier.*pigeon|pigeon.*courier"):
        resolve_feature_providers({"courier": provider_manifest(), "pigeon": other})


def test_registry_rejects_malformed_id() -> None:
    registry = FeatureRegistry()

    with pytest.raises(ModuleRegistrationError, match="not a valid feature id"):
        registry.provide("NOPE", module="courier")


def test_registry_rejects_second_provider() -> None:
    registry = FeatureRegistry()
    registry.provide("post.send", module="courier")

    with pytest.raises(DuplicateFeatureError, match=r"courier.*pigeon|pigeon.*courier"):
        registry.provide("post.send", module="pigeon")


def test_registry_merges_same_module_manifest_and_code() -> None:
    registry = FeatureRegistry()
    registry.provide(
        "post.send",
        module="courier",
        available_when=(AvailableWhen(kind="config", name="POST_API_KEY"),),
    )

    async def send() -> str:
        return "ok"

    registry.provide("post.send", module="courier", fn=send)

    record = registry.provider_of("post.send")
    assert record is not None
    assert record.fn is send
    assert record.available_when == (AvailableWhen(kind="config", name="POST_API_KEY"),)


async def test_register_modules_wires_manifest_and_code_features() -> None:
    result = await register_modules(
        {
            "courier": ModuleEntry(manifest=provider_manifest(), module=CourierModule()),
            "shop": ModuleEntry(manifest=shop_manifest(), module=ShopModule()),
        }
    )

    assert result.features.provider_module("post.send") == "courier"
    record = result.features.provider_of("post.send")
    assert record is not None
    assert record.fn is not None
    assert record.available_when == (AvailableWhen(kind="config", name="POST_API_KEY"),)
    assert result.features.provider_module("post.tracking") == "courier"
    assert result.features.frozen


async def test_kernel_registers_its_own_features() -> None:
    # The kernel is not a module (§9.11): its features register on every
    # boot, even with no modules at all.
    result = await register_modules({})

    assert result.features.provider_module("views.kanban") == "core"
    assert result.features.provider_module("views.calendar") == "core"
    assert result.features.provider_module("comments") == "core"
    assert result.features.provider_module("themes") == "core"
    assert result.features.provider_module("attachments.upload") == "core"


async def test_status_unknown_feature_has_no_provider() -> None:
    status = await resolve_feature_status(
        "post.send", tenant_id="t1", registry=FeatureRegistry(), enabled={"courier"}
    )

    assert status.available is False
    assert status.provider is None
    assert "no module in this build" in (status.reason or "")


async def test_status_malformed_id_is_a_validation_error() -> None:
    with pytest.raises(errors.ValidationError, match="Unknown feature"):
        await resolve_feature_status("NOPE", tenant_id="t1")


async def test_status_needs_tenant_enablement() -> None:
    registry = FeatureRegistry()
    registry.provide("post.send", module="courier")

    disabled = await resolve_feature_status("post.send", tenant_id="t1", registry=registry)
    assert disabled.available is False
    assert disabled.provider == "courier"
    assert "not enabled" in (disabled.reason or "")

    enabled = await resolve_feature_status(
        "post.send", tenant_id="t1", registry=registry, enabled={"courier"}
    )
    assert enabled.available is True


async def test_kernel_feature_ignores_tenant_enablement() -> None:
    registry = FeatureRegistry()
    registry.provide("views.kanban", module="core")

    status = await resolve_feature_status("views.kanban", tenant_id="t1", registry=registry)

    assert status.available is True


async def test_status_config_check() -> None:
    registry = FeatureRegistry()
    registry.provide(
        "post.send",
        module="courier",
        available_when=(AvailableWhen(kind="config", name="POST_API_KEY"),),
    )

    missing = await resolve_feature_status(
        "post.send",
        tenant_id="t1",
        registry=registry,
        enabled={"courier"},
        config_getter=lambda name: None,
    )
    assert missing.available is False
    assert "POST_API_KEY" in (missing.reason or "")

    present = await resolve_feature_status(
        "post.send",
        tenant_id="t1",
        registry=registry,
        enabled={"courier"},
        config_getter=lambda name: "secret",
    )
    assert present.available is True


async def test_status_python_import_checks() -> None:
    """Missing Python packages degrade with a generic kernel reason."""
    from erp_core.modules.features import resolve_feature_status
    from erp_core.modules.manifest import AvailableWhen

    registry = FeatureRegistry()
    registry.provide(
        "printing.render",
        module="printing",
        available_when=(
            AvailableWhen(kind="python_import", name="definitely_not_a_real_module_xyz"),
        ),
    )
    missing = await resolve_feature_status(
        "printing.render", tenant_id="t1", registry=registry, enabled={"printing"}
    )
    assert missing.available is False
    assert "definitely_not_a_real_module_xyz" in (missing.reason or "")
    assert "Python package" in (missing.reason or "")
    # Module knowledge (which library, which backend flag) stays out of
    # the kernel reason: the module's own probe adds that hint.
    assert "Pango" not in (missing.reason or "")
    assert "test-double" not in (missing.reason or "")

    present_registry = FeatureRegistry()
    present_registry.provide(
        "printing.render",
        module="printing",
        available_when=(AvailableWhen(kind="python_import", name="sys"),),
    )
    present = await resolve_feature_status(
        "printing.render", tenant_id="t1", registry=present_registry, enabled={"printing"}
    )
    assert present.available is True


async def test_status_system_library_checks() -> None:
    """Missing shared libraries degrade, present ones stay available."""
    from erp_core.modules.features import resolve_feature_status
    from erp_core.modules.manifest import AvailableWhen

    registry = FeatureRegistry()
    registry.provide(
        "printing.render",
        module="printing",
        available_when=(
            AvailableWhen(kind="system_library", name="definitely-not-a-real-lib-xyz"),
        ),
    )
    missing = await resolve_feature_status(
        "printing.render", tenant_id="t1", registry=registry, enabled={"printing"}
    )
    assert missing.available is False
    assert "definitely-not-a-real-lib-xyz" in (missing.reason or "")
    assert "system library" in (missing.reason or "")

    present_registry = FeatureRegistry()
    present_registry.provide(
        "printing.render",
        module="printing",
        # The C runtime every CPython links against is always findable.
        available_when=(AvailableWhen(kind="system_library", name=_C_RUNTIME),),
    )
    present = await resolve_feature_status(
        "printing.render", tenant_id="t1", registry=present_registry, enabled={"printing"}
    )
    assert present.available is True


async def test_status_probe_returns_reason() -> None:
    """A probe returning a string becomes the feature's unavailability reason."""
    from erp_core.modules.features import resolve_feature_status

    registry = FeatureRegistry()
    registry.provide(
        "printing.render",
        module="printing",
        probe=lambda _tenant_id: "WeasyPrint needs the Pango system library",
    )
    status = await resolve_feature_status(
        "printing.render", tenant_id="t1", registry=registry, enabled={"printing"}
    )
    assert status.available is False
    assert status.reason == "WeasyPrint needs the Pango system library"

    generic_registry = FeatureRegistry()
    generic_registry.provide("printing.render", module="printing", probe=lambda _tenant_id: False)
    generic = await resolve_feature_status(
        "printing.render", tenant_id="t1", registry=generic_registry, enabled={"printing"}
    )
    assert generic.available is False
    assert "reports feature" in (generic.reason or "")


async def test_status_setting_and_probe_checks() -> None:
    registry = FeatureRegistry()

    async def settings_reader(tenant_id: str, name: str) -> bool:
        return name == "post_enabled"

    registry.provide(
        "post.send",
        module="courier",
        available_when=(AvailableWhen(kind="setting", name="post_enabled"),),
        probe=lambda tenant_id: tenant_id != "blocked",
    )

    off = await resolve_feature_status(
        "post.send",
        tenant_id="t1",
        registry=registry,
        enabled={"courier"},
        settings_reader=lambda tenant_id, name: False,
    )
    assert off.available is False

    blocked = await resolve_feature_status(
        "post.send",
        tenant_id="blocked",
        registry=registry,
        enabled={"courier"},
        settings_reader=settings_reader,
    )
    assert blocked.available is False
    assert "reports" in (blocked.reason or "")

    ok = await resolve_feature_status(
        "post.send",
        tenant_id="t1",
        registry=registry,
        enabled={"courier"},
        settings_reader=settings_reader,
    )
    assert ok.available is True


async def test_status_cached_per_tenant_until_invalidated() -> None:
    probes: list[str] = []
    loads: list[str] = []
    registry = FeatureRegistry()

    def _probe(tenant: str) -> bool:
        probes.append(tenant)
        return True

    registry.provide("post.send", module="courier", probe=_probe)

    async def loader() -> set[str]:
        loads.append("t1")
        return {"courier"}

    first = await resolve_feature_status(
        "post.send", tenant_id="t1", registry=registry, enabled_loader=loader
    )
    second = await resolve_feature_status(
        "post.send", tenant_id="t1", registry=registry, enabled_loader=loader
    )
    assert first.available
    assert second.available
    assert probes == ["t1"]
    assert loads == ["t1"]

    invalidate_feature_cache("t1")
    third = await resolve_feature_status(
        "post.send", tenant_id="t1", registry=registry, enabled_loader=loader
    )
    assert third.available
    assert probes == ["t1", "t1"]
    assert loads == ["t1", "t1"]


async def test_cached_verdict_expires_so_another_process_change_shows_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A module disabled by another process is seen after the TTL, with no invalidation."""
    clock = [1000.0]
    monkeypatch.setattr("erp_core.modules.features.time.monotonic", lambda: clock[0])
    registry = FeatureRegistry()
    registry.provide("post.send", module="courier")
    enabled: set[str] = {"courier"}

    async def loader() -> set[str]:
        return set(enabled)

    first = await resolve_feature_status(
        "post.send", tenant_id="t1", registry=registry, enabled_loader=loader
    )
    assert first.available

    enabled.clear()  # another process disables the module; nothing invalidates this process's cache
    clock[0] += FEATURE_CACHE_TTL_SECONDS - 1
    still_cached = await resolve_feature_status(
        "post.send", tenant_id="t1", registry=registry, enabled_loader=loader
    )
    assert still_cached.available

    clock[0] += 2  # past the TTL
    refreshed = await resolve_feature_status(
        "post.send", tenant_id="t1", registry=registry, enabled_loader=loader
    )
    assert not refreshed.available


async def test_view_available_and_call_with_provider() -> None:
    registry = FeatureRegistry()

    async def send(to: str, body: str) -> str:
        return f"sent to {to}: {body}"

    registry.provide("post.send", module="courier", fn=send)
    view = features_for("t1", registry=registry, enabled={"courier"})

    assert await view.available("post.send") is True
    assert await view.call("post.send", "ada", "hi") == "sent to ada: hi"


async def test_view_call_availability_only_flag_returns_none() -> None:
    registry = FeatureRegistry()
    registry.provide("views.kanban", module="core")
    view = features_for("t1", registry=registry)

    assert await view.available("views.kanban") is True
    assert await view.call("views.kanban") is None


async def test_view_call_skip_never_raises() -> None:
    view = features_for("t1", registry=FeatureRegistry(), enabled=set())

    assert await view.available("post.send") is False
    result = await view.call("post.send", "ada", "hi")
    assert is_skipped(result)
    assert isinstance(result, FeatureSkipped)
    assert result.feature == "post.send"
    assert result.fallback == "skip"
    assert result.reason is not None


async def test_view_call_log_warns_once_per_process(
    caplog: pytest.LogCaptureFixture,
) -> None:
    registry = FeatureRegistry()
    view = features_for("t1", registry=registry, enabled=set())

    with caplog.at_level(logging.WARNING, logger="erp_core.modules.features"):
        first = await view.call("post.send", fallback="log")
        second = await view.call("post.send", fallback="log")

    assert isinstance(first, FeatureSkipped)
    assert first.fallback == "log"
    assert isinstance(second, FeatureSkipped)
    warnings = [record for record in caplog.records if "post.send" in record.message]
    assert len(warnings) == 1


async def test_view_call_error_raises_feature_unavailable() -> None:
    registry = FeatureRegistry()
    view = features_for("t1", registry=registry, enabled=set())

    with pytest.raises(errors.FeatureUnavailable) as exc_info:
        await view.call("post.send", fallback="error")

    assert exc_info.value.details["feature"] == "post.send"


async def test_view_call_honors_uses_fallback() -> None:
    registry = FeatureRegistry()
    manifests = {"shop": shop_manifest(), "ledger": ledger_manifest()}

    shop_view = features_for(
        "t1", registry=registry, manifests=manifests, enabled=set()
    ).for_module("shop")
    skipped = await shop_view.call("post.send")
    assert isinstance(skipped, FeatureSkipped)
    assert skipped.fallback == "skip"
    tracking = await shop_view.call("post.tracking")
    assert isinstance(tracking, FeatureSkipped)
    assert tracking.fallback == "log"

    ledger_view = features_for(
        "t1", registry=registry, manifests=manifests, enabled=set()
    ).for_module("ledger")
    with pytest.raises(errors.FeatureUnavailable):
        await ledger_view.call("post.send")

    # An explicit fallback always wins over the manifest contract.
    assert isinstance(await ledger_view.call("post.send", fallback="skip"), FeatureSkipped)


async def test_view_call_unknown_fallback_is_a_validation_error() -> None:
    view = features_for("t1", registry=FeatureRegistry(), enabled=set())

    with pytest.raises(errors.ValidationError, match="Unknown feature fallback"):
        await view.call("post.send", fallback="retry")  # type: ignore[arg-type]


async def test_view_call_provider_errors_propagate() -> None:
    registry = FeatureRegistry()

    async def broken() -> None:
        raise RuntimeError("provider bug")

    registry.provide("post.send", module="courier", fn=broken)
    view = features_for("t1", registry=registry, enabled={"courier"})

    with pytest.raises(RuntimeError, match="provider bug"):
        await view.call("post.send")


def test_services_optional_never_raises() -> None:
    registry = ServiceRegistry()

    assert registry.optional("courier.rates") is None

    class Rates:
        def quote(self) -> float:
            return 1.0

    registry.register_module("courier", ())
    registry.provide("courier.rates", Rates(), module="courier")
    registry.freeze()

    assert isinstance(registry.optional("courier.rates"), Rates)
    assert registry.optional("courier.missing") is None


def test_build_degradation_names_fallback_and_provider() -> None:
    catalog = {
        "courier": provider_manifest(),
        "shop": shop_manifest(),
        "ledger": ledger_manifest(),
    }

    without_provider = build_degradation(
        {"shop": shop_manifest(), "ledger": ledger_manifest()}, catalog=catalog
    )
    assert without_provider == (
        DegradationEntry(
            module="ledger",
            feature="post.send",
            fallback="error",
            reason=None,
            providers=("courier",),
        ),
        DegradationEntry(
            module="shop",
            feature="post.send",
            fallback="skip",
            reason="Order confirmations",
            providers=("courier",),
        ),
        DegradationEntry(
            module="shop",
            feature="post.tracking",
            fallback="log",
            reason=None,
            providers=("courier",),
        ),
    )

    with_provider = build_degradation(catalog)
    assert with_provider == ()

    text = format_degradation(without_provider)
    assert "ledger" in text
    assert "courier" in text
    assert "fails when that code path runs" in text
    assert format_degradation(()) == (
        "all feature dependencies are met: every 'uses' entry has a provider."
    )


def test_process_singletons_default_to_empty() -> None:
    set_feature_registry(None)
    set_feature_manifests(None)

    assert get_feature_registry().features() == ()
    assert get_feature_manifests() == {}
