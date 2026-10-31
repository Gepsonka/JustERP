"""Global decorator orphans at engine startup (issue #192).

The global ``@hook`` / ``@controller`` / ``@extends`` decorators are for
tests and examples only: production modules reach the frozen engine
registries through ``ctx.hooks.register`` / ``ctx.controllers`` inside
``Module.register``. When the registries freeze, every decorated function
or class that never arrived warns once (or fails startup under
``strict_global_decorators``).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator

import erp_core.controllers as controllers_mod
import erp_core.hooks as hooks_mod
import pytest
from erp_core.controllers import Controller, ControllerRegistryError, extends
from erp_core.hooks import HookContext, HookRegistryError, hook
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.registration import (
    Module,
    ModuleEntry,
    RegistrationContext,
    _warned_orphan_keys,
    register_modules,
)


@pytest.fixture
def isolated_globals() -> Iterator[None]:
    """Run with empty global decorator registries, restored afterwards."""
    saved_hooks = {key: list(value) for key, value in hooks_mod._default_registry._hooks.items()}
    saved_owners = {
        key: list(value) for key, value in controllers_mod._default_registry._owners.items()
    }
    saved_mixins = {
        key: list(value) for key, value in controllers_mod._default_registry._mixins.items()
    }
    saved_warned = set(_warned_orphan_keys)
    hooks_mod._default_registry._hooks.clear()
    controllers_mod._default_registry._owners.clear()
    controllers_mod._default_registry._mixins.clear()
    _warned_orphan_keys.clear()
    try:
        yield
    finally:
        hooks_mod._default_registry._hooks.clear()
        hooks_mod._default_registry._hooks.update(saved_hooks)
        controllers_mod._default_registry._owners.clear()
        controllers_mod._default_registry._owners.update(saved_owners)
        controllers_mod._default_registry._mixins.clear()
        controllers_mod._default_registry._mixins.update(saved_mixins)
        _warned_orphan_keys.clear()
        _warned_orphan_keys.update(saved_warned)


def _entry(
    name: str,
    register: object = None,
) -> ModuleEntry:
    class _Stub(Module):
        def register(self, ctx: RegistrationContext) -> None:
            if callable(register):
                register(ctx)
            return None

    _Stub.name = name
    return ModuleEntry(manifest=ModuleManifest(name=name, version="1.0.0"), module=_Stub())


async def test_unregistered_global_hook_warns_with_fix(
    isolated_globals: None, caplog: pytest.LogCaptureFixture
) -> None:
    @hook("orphan.Widget", "validate", module="orphan")
    async def validate_widget(doc: object, ctx: HookContext) -> None:
        pass

    with caplog.at_level(logging.WARNING, logger="erp_core.modules.registration"):
        await register_modules({"orphan": _entry("orphan")})
    warnings = [
        record.getMessage() for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert any(
        "validate_widget" in message
        and "orphan.Widget" in message
        and "ctx.hooks.register" in message
        for message in warnings
    ), warnings


async def test_unregistered_global_hook_warns_once(
    isolated_globals: None, caplog: pytest.LogCaptureFixture
) -> None:
    @hook("orphan.Widget", "validate", module="orphan")
    async def validate_once(doc: object, ctx: HookContext) -> None:
        pass

    with caplog.at_level(logging.WARNING, logger="erp_core.modules.registration"):
        await register_modules({"orphan": _entry("orphan")})
        first = len(caplog.records)
        await register_modules({"orphan": _entry("orphan")})
        second = len(caplog.records)
    assert second == first


async def test_strict_global_hook_fails_startup(isolated_globals: None) -> None:
    @hook("orphan.Widget", "validate", module="orphan")
    async def validate_strict(doc: object, ctx: HookContext) -> None:
        pass

    with pytest.raises(HookRegistryError) as exc_info:
        await register_modules({"orphan": _entry("orphan")}, strict_global_decorators=True)
    assert "validate_strict" in str(exc_info.value)
    assert "ctx.hooks.register" in str(exc_info.value)


async def test_reached_global_hook_is_silent(
    isolated_globals: None, caplog: pytest.LogCaptureFixture
) -> None:
    @hook("orphan.Widget", "validate", module="orphan")
    async def validate_reached(doc: object, ctx: HookContext) -> None:
        pass

    def register(ctx: RegistrationContext) -> None:
        ctx.hooks.register("orphan.Widget", "validate", validate_reached)

    with caplog.at_level(logging.WARNING, logger="erp_core.modules.registration"):
        result = await register_modules({"orphan": _entry("orphan", register)})
    assert result.hooks.hooks_for("orphan.Widget", "validate") == [validate_reached]
    assert [record for record in caplog.records if record.levelno >= logging.WARNING] == []


async def test_unregistered_global_controller_warns_and_strict_fails(
    isolated_globals: None, caplog: pytest.LogCaptureFixture
) -> None:
    @extends("probe.Thing", module="probe_ext")
    class ThingMixin:
        pass

    with caplog.at_level(logging.WARNING, logger="erp_core.modules.registration"):
        await register_modules({"core": _entry("core")})
    warnings = [
        record.getMessage() for record in caplog.records if record.levelno == logging.WARNING
    ]
    assert any("ThingMixin" in message and "register_mixin" in message for message in warnings), (
        warnings
    )

    with pytest.raises(ControllerRegistryError, match="ThingMixin"):
        await register_modules({"core": _entry("core")}, strict_global_decorators=True)


async def test_reached_global_controller_is_silent(
    isolated_globals: None, caplog: pytest.LogCaptureFixture
) -> None:
    from erp_core.controllers import controller

    @controller("core.Widget", module="core")
    class Widget(Controller):
        pass

    def register(ctx: RegistrationContext) -> None:
        ctx.controllers.register_owner("core.Widget", Widget)

    with caplog.at_level(logging.WARNING, logger="erp_core.modules.registration"):
        result = await register_modules({"core": _entry("core", register)})
    assert result.controllers.get("core.Widget") is not None
    assert [record for record in caplog.records if record.levelno >= logging.WARNING] == []
