"""Dependency resolution: ordering, missing modules, conflicts, cycles, auto-install."""

from __future__ import annotations

import pytest
from erp_core.modules.errors import (
    DependencyCycleError,
    MissingModuleError,
    VersionConflictError,
)
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.resolver import resolve, resolve_auto_install


def manifest(
    name: str,
    version: str = "1.0.0",
    depends: tuple[str, ...] = (),
    optional_depends: tuple[str, ...] = (),
    auto_install: bool | tuple[str, ...] = False,
) -> ModuleManifest:
    return ModuleManifest(
        name=name,
        version=version,
        depends=depends,
        optional_depends=optional_depends,
        auto_install=auto_install,
    )


def test_linear_chain_orders_dependencies_first() -> None:
    manifests = {
        "sales": manifest("sales", depends=("partners",)),
        "partners": manifest("partners"),
    }

    assert resolve(manifests).order == ("partners", "sales")


def test_diamond_orders_shared_dependency_first() -> None:
    manifests = {
        "bridge": manifest("bridge", depends=("sales", "inventory")),
        "sales": manifest("sales"),
        "inventory": manifest("inventory"),
    }

    resolved = resolve(manifests)

    assert resolved.order[-1] == "bridge"
    assert set(resolved.order[:2]) == {"sales", "inventory"}


def test_independent_modules_order_alphabetically() -> None:
    manifests = {"test": manifest("test"), "hr": manifest("hr")}

    assert resolve(manifests).order == ("hr", "test")


def test_legacy_core_dependency_is_implicit() -> None:
    """Legacy ``depends: [core]`` needs no core manifest and adds no edge."""
    manifests = {
        "sales": manifest("sales", depends=("core",)),
    }

    resolved = resolve(manifests)

    assert resolved.order == ("sales",)
    assert resolved.dependencies == {"sales": ()}


def test_dependencies_map_lists_only_declared_modules() -> None:
    manifests = {
        "sales": manifest("sales", depends=("partners",)),
        "partners": manifest("partners"),
    }

    resolved = resolve(manifests)

    assert resolved.dependencies == {"partners": (), "sales": ("partners",)}


def test_missing_required_dependency_fails_fast() -> None:
    with pytest.raises(
        MissingModuleError, match=r"Module 'sales' depends on missing module 'partners'"
    ):
        resolve({"sales": manifest("sales", depends=("partners",))})


def test_satisfied_version_range_resolves() -> None:
    manifests = {
        "sales": manifest("sales", depends=("partners>=1.0,<2.0",)),
        "partners": manifest("partners", version="1.4.0"),
    }

    assert resolve(manifests).order == ("partners", "sales")


def test_version_conflict_fails_fast() -> None:
    manifests = {
        "sales": manifest("sales", depends=("partners>=2.0",)),
        "partners": manifest("partners", version="1.4.0"),
    }

    with pytest.raises(VersionConflictError, match=r"'sales' requires 'partners>=2.0'"):
        resolve(manifests)


def test_absent_optional_dependency_is_ignored() -> None:
    # "a" optionally depends on "z": with an edge the order would be z, a.
    manifests = {"a": manifest("a", optional_depends=("z",))}

    assert resolve(manifests).order == ("a",)


def test_present_optional_dependency_orders_and_checks_versions() -> None:
    manifests = {
        "m": manifest("m", optional_depends=("z",)),
        "z": manifest("z"),
    }

    assert resolve(manifests).order == ("z", "m")


def test_present_optional_dependency_conflict_fails() -> None:
    manifests = {
        "m": manifest("m", optional_depends=("z>=2.0",)),
        "z": manifest("z", version="1.0.0"),
    }

    with pytest.raises(VersionConflictError, match=r"optionally depends on 'z' as 'z>=2\.0'"):
        resolve(manifests)


def test_self_dependency_is_a_cycle() -> None:
    with pytest.raises(DependencyCycleError, match="a -> a"):
        resolve({"a": manifest("a", depends=("a",))})


def test_two_module_cycle_reports_the_path() -> None:
    manifests = {
        "a": manifest("a", depends=("b",)),
        "b": manifest("b", depends=("a",)),
    }

    with pytest.raises(DependencyCycleError, match="a -> b -> a"):
        resolve(manifests)


def test_longer_cycle_reports_the_path() -> None:
    manifests = {
        "a": manifest("a", depends=("b",)),
        "b": manifest("b", depends=("c",)),
        "c": manifest("c", depends=("a",)),
    }

    with pytest.raises(DependencyCycleError, match="a -> b -> c -> a"):
        resolve(manifests)


def test_auto_install_selects_bridge_when_triggers_present() -> None:
    manifests = {
        "bridge": manifest("bridge", depends=("sales",), auto_install=("sales", "test")),
        "sales": manifest("sales"),
        "test": manifest("test"),
    }

    assert resolve_auto_install({"sales", "test"}, manifests) == {"bridge"}


def test_auto_install_skipped_when_a_trigger_is_missing() -> None:
    manifests = {
        "bridge": manifest("bridge", depends=("sales",), auto_install=("sales", "test")),
        "sales": manifest("sales"),
    }

    assert resolve_auto_install({"sales"}, manifests) == set()


def test_auto_install_skips_already_enabled_modules() -> None:
    manifests = {
        "bridge": manifest("bridge", auto_install=("sales", "test")),
        "sales": manifest("sales"),
        "test": manifest("test"),
    }

    assert resolve_auto_install({"sales", "test", "bridge"}, manifests) == set()


def test_auto_install_true_means_all_triggers() -> None:
    manifests = {
        "bridge": manifest("bridge", depends=("sales",), auto_install=True),
        "sales": manifest("sales"),
    }

    assert resolve_auto_install({"sales"}, manifests) == {"bridge"}


def test_auto_install_iterates_to_a_fixed_point() -> None:
    manifests = {
        "chain": manifest("chain", depends=("bridge",), auto_install=("bridge",)),
        "bridge": manifest("bridge", depends=("sales",), auto_install=("sales",)),
        "sales": manifest("sales"),
    }

    assert resolve_auto_install({"sales"}, manifests) == {"bridge", "chain"}


def test_auto_install_requires_bridge_dependencies_enabled() -> None:
    manifests = {
        "bridge": manifest("bridge", depends=("sales", "banking"), auto_install=("sales",)),
        "sales": manifest("sales"),
        "banking": manifest("banking"),
    }

    assert resolve_auto_install({"sales"}, manifests) == set()
    assert resolve_auto_install({"sales", "banking"}, manifests) == {"bridge"}
