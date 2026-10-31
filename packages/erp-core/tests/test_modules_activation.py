"""Per-tenant enable/disable planning (``ARCHITECTURE.md`` §9.7).

Pure-function tests with neutral scratch modules (``sales``,
``inventory``, ``sales_inventory``): enabling ``sales`` then
``inventory`` auto-enables the bridge; disabling ``inventory``
previews and cascades to the bridge; ``core`` can never be disabled.
"""

from __future__ import annotations

import pytest
from erp_core.modules.activation import (
    CORE_MODULE,
    plan_disable,
    plan_enable,
)
from erp_core.modules.errors import ModuleActivationError
from erp_core.modules.manifest import ModuleManifest


def _manifest(
    name: str,
    depends: tuple[str, ...] = (),
    auto_install: bool | tuple[str, ...] = False,
) -> ModuleManifest:
    return ModuleManifest(name=name, version="1.0.0", depends=depends, auto_install=auto_install)


@pytest.fixture
def scratch() -> dict[str, ModuleManifest]:
    """Neutral app pair plus an auto-install bridge (never ``crm``)."""
    return {
        "core": _manifest("core"),
        "sales": _manifest("sales", depends=("core",)),
        "inventory": _manifest("inventory", depends=("core",)),
        "sales_inventory": _manifest(
            "sales_inventory",
            depends=("sales", "inventory"),
            auto_install=True,
        ),
        "sales_report": _manifest("sales_report", depends=("sales",)),
    }


def test_enable_resolves_missing_dependencies_first(
    scratch: dict[str, ModuleManifest],
) -> None:
    """Enabling ``sales`` pulls ``core`` in before it."""
    plan = plan_enable({"sales"}, set(), scratch)
    assert plan.to_enable == ("core", "sales")
    assert plan.already_enabled == ()


def test_enable_is_idempotent_for_already_enabled(
    scratch: dict[str, ModuleManifest],
) -> None:
    """Enabled modules are reported, never re-enabled."""
    plan = plan_enable({"sales"}, {"core", "sales"}, scratch)
    assert plan.to_enable == ()
    assert plan.already_enabled == ("sales",)


def test_enable_always_includes_core(scratch: dict[str, ModuleManifest]) -> None:
    """Even a module without a ``core`` edge still gets ``core`` first."""
    manifests = {**scratch, "standalone": _manifest("standalone")}
    plan = plan_enable({"standalone"}, set(), manifests)
    assert plan.to_enable[0] == "core"
    assert "standalone" in plan.to_enable


def test_sequential_enable_auto_enables_bridge(
    scratch: dict[str, ModuleManifest],
) -> None:
    """The acceptance case: ``sales`` then ``inventory`` enables the bridge."""
    first = plan_enable({"sales"}, set(), scratch)
    assert "sales_inventory" not in first.to_enable
    enabled = {"core", "sales"}
    second = plan_enable({"inventory"}, enabled, scratch)
    assert second.to_enable == ("inventory", "sales_inventory")


def test_bridge_triggers_only_when_all_triggers_enabled(
    scratch: dict[str, ModuleManifest],
) -> None:
    """One trigger alone never selects the bridge."""
    plan = plan_enable({"inventory"}, {"core"}, scratch)
    assert plan.to_enable == ("inventory",)


def test_enable_unknown_module_fails(scratch: dict[str, ModuleManifest]) -> None:
    """Unknown names fail with the fix (install the module)."""
    with pytest.raises(ModuleActivationError, match="Unknown module"):
        plan_enable({"nope"}, set(), scratch)


def test_disable_cascades_to_bridge(scratch: dict[str, ModuleManifest]) -> None:
    """Disabling ``inventory`` previews and takes ``sales_inventory``."""
    enabled = {"core", "sales", "inventory", "sales_inventory"}
    plan = plan_disable("inventory", enabled, scratch)
    assert set(plan.to_disable) == {"inventory", "sales_inventory"}
    assert plan.unaffected == ("core", "sales")


def test_disable_cascades_transitively(scratch: dict[str, ModuleManifest]) -> None:
    """Disabling ``sales`` takes the bridge and the report module."""
    enabled = {"core", "sales", "inventory", "sales_inventory", "sales_report"}
    plan = plan_disable("sales", enabled, scratch)
    assert set(plan.to_disable) == {"sales", "sales_inventory", "sales_report"}
    assert plan.unaffected == ("core", "inventory")


def test_disable_leaf_touches_nothing_else(
    scratch: dict[str, ModuleManifest],
) -> None:
    """Disabling a leaf disables only itself."""
    enabled = {"core", "sales", "sales_report"}
    plan = plan_disable("sales_report", enabled, scratch)
    assert plan.to_disable == ("sales_report",)
    assert plan.unaffected == ("core", "sales")


def test_disable_core_is_refused(scratch: dict[str, ModuleManifest]) -> None:
    """``core`` is always enabled: the plan refuses outright."""
    with pytest.raises(ModuleActivationError, match="always enabled"):
        plan_disable(CORE_MODULE, {"core", "sales"}, scratch)


def test_disable_not_enabled_is_refused(scratch: dict[str, ModuleManifest]) -> None:
    """Disabling a module the tenant lacks is a no-op error, not silent."""
    with pytest.raises(ModuleActivationError, match="not enabled"):
        plan_disable("inventory", {"core", "sales"}, scratch)
