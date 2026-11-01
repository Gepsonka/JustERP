"""``api_prefix`` collision rules (issue #221, ``ARCHITECTURE.md`` §9.11).

The guarantees hold for ANY prefix, so these tests use scratch manifests —
never business modules. Covers the reserved default-mount namespace, the
kernel shadow rule, and module-module exact/containment collisions in both
directions, plus the single-module entry point the runtime enable paths use.
"""

from __future__ import annotations

import pytest
from erp_core.modules.api_prefixes import (
    ApiPrefixCollisionError,
    check_module_prefix,
    declared_prefixes,
    validate_api_prefixes,
)
from erp_core.modules.errors import ModuleResolutionError
from erp_core.modules.manifest import ModuleManifest


def _manifests(**prefixes: str | None) -> dict[str, ModuleManifest]:
    """Scratch manifests: ``name='prefix or None'`` per module."""
    return {
        name: ModuleManifest(name=name, version="0.1.0", api_prefix=prefix)
        for name, prefix in prefixes.items()
    }


def test_no_prefixes_validate_clean() -> None:
    """Modules without ``api_prefix`` never collide (default mounts are unique)."""
    validate_api_prefixes(_manifests(alpha=None, beta=None), ["/api/v1/me"])


def test_sibling_prefixes_validate_clean() -> None:
    """Sharing a string prefix is fine: only segment containment collides."""
    validate_api_prefixes(
        _manifests(alpha="/api/v1/webhooks", beta="/api/v1/webhooks2"),
        ["/api/v1/me"],
    )


def test_exact_duplicate_names_both_owners() -> None:
    """The same prefix twice names both modules."""
    with pytest.raises(ApiPrefixCollisionError, match=r"alpha.*beta|beta.*alpha"):
        validate_api_prefixes(
            _manifests(alpha="/api/v1/things", beta="/api/v1/things"),
        )


def test_containment_collides_in_both_directions() -> None:
    """A prefix containing (or contained by) another module's prefix fails."""
    with pytest.raises(ApiPrefixCollisionError, match="collides"):
        validate_api_prefixes(
            _manifests(alpha="/api/v1/things", beta="/api/v1/things/hooks"),
        )
    with pytest.raises(ApiPrefixCollisionError, match="collides"):
        validate_api_prefixes(
            _manifests(alpha="/api/v1/things/hooks", beta="/api/v1/things"),
        )


def test_prefix_shadowing_kernel_route_fails() -> None:
    """A prefix containing a kernel route shadows a kernel top-level path."""
    with pytest.raises(ApiPrefixCollisionError, match="kernel route"):
        validate_api_prefixes(
            _manifests(alpha="/api/v1/meta"),
            ["/api/v1/me", "/api/v1/meta/navigation"],
        )


def test_prefix_equal_to_kernel_route_fails() -> None:
    """A prefix identical to a kernel route fails."""
    with pytest.raises(ApiPrefixCollisionError, match="kernel route"):
        validate_api_prefixes(_manifests(alpha="/api/v1/me"), ["/api/v1/me"])


def test_prefix_below_kernel_route_fails() -> None:
    """A prefix nested under a kernel route fails too."""
    with pytest.raises(ApiPrefixCollisionError, match="kernel route"):
        validate_api_prefixes(_manifests(alpha="/api/v1/things/extra"), ["/api/v1/things"])


def test_reserved_default_mount_namespace_fails() -> None:
    """No stable prefix may live under ``/api/v1/m`` (every default mount)."""
    with pytest.raises(ApiPrefixCollisionError, match="reserved"):
        validate_api_prefixes(_manifests(alpha="/api/v1/m/alpha"))
    with pytest.raises(ApiPrefixCollisionError, match="reserved"):
        validate_api_prefixes(_manifests(alpha="/api/v1/m"))


def test_collision_is_a_resolution_error() -> None:
    """Builds catch collisions alongside other resolution failures."""
    assert issubclass(ApiPrefixCollisionError, ModuleResolutionError)


def test_check_module_prefix_passes_without_prefix() -> None:
    """A module without ``api_prefix`` has nothing to collide."""
    check_module_prefix("alpha", _manifests(alpha=None, beta="/api/v1/things"), ["/api/v1/me"])


def test_check_module_prefix_passes_for_unknown_module() -> None:
    """Unknown modules are the caller's 404: the prefix check stays silent."""
    check_module_prefix("ghost", _manifests(alpha="/api/v1/things"), ["/api/v1/me"])


def test_check_module_prefix_catches_kernel_collision() -> None:
    """The runtime enable path sees the same kernel shadow rule as the build."""
    with pytest.raises(ApiPrefixCollisionError, match="kernel route"):
        check_module_prefix("alpha", _manifests(alpha="/api/v1/me"), ["/api/v1/me"])


def test_check_module_prefix_catches_module_collision() -> None:
    """The runtime enable path names the other module owner."""
    with pytest.raises(ApiPrefixCollisionError, match="beta"):
        check_module_prefix(
            "alpha",
            _manifests(alpha="/api/v1/things/hooks", beta="/api/v1/things"),
        )


def test_declared_prefixes_skips_unset() -> None:
    """Only declared prefixes participate, sorted by module."""
    assert declared_prefixes(_manifests(beta="/api/v1/b", alpha=None)) == {"beta": "/api/v1/b"}
