"""Per-target OpenAPI snapshots (issue #221, ``ARCHITECTURE.md`` §9.11).

The contract is split: ``kernel.v1.json`` (kernel routes only, versioned
by ``create_app``) plus ``modules/<name>.json`` per module with routes
(versioned by the manifest ``version``). These tests use the real app and
the real manifests — never business-module internals — and prove:

* the kernel snapshot is fresh and carries no module surface;
* dumping the kernel from different installed-module sets is
  byte-identical (excluding a module changes neither the kernel snapshot
  nor the kernel version);
* the split is exact (kernel + module-prefix paths == merged paths);
* every module with routes has a fresh snapshot versioned by its manifest;
* a colliding ``api_prefix`` is refused at enable time with 409.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest
from erp_core.errors import ConflictError
from erp_core.modules.manifest import ModuleManifest

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "apps" / "api" / "scripts"
KERNEL_SNAPSHOT = REPO_ROOT / "apps" / "api" / "openapi" / "kernel.v1.json"
MERGED_SNAPSHOT = REPO_ROOT / "apps" / "api" / "openapi" / "openapi.v1.json"
MODULES_SNAPSHOT_DIR = REPO_ROOT / "apps" / "api" / "openapi" / "modules"


def _load_dumper() -> ModuleType:
    path = SCRIPTS_DIR / "dump_openapi.py"
    spec = importlib.util.spec_from_file_location("dump_openapi_split", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["dump_openapi_split"] = module
    spec.loader.exec_module(module)
    return module


dumper = _load_dumper()


def _repo_manifests() -> dict[str, ModuleManifest]:
    from erp_core.modules.discovery import load_repo_manifests

    return dict(load_repo_manifests(REPO_ROOT / "modules"))


def _declared_prefixes() -> dict[str, str]:
    return {
        name: str(manifest.api_prefix)
        for name, manifest in _repo_manifests().items()
        if manifest.api_prefix
    }


def test_kernel_snapshot_is_fresh() -> None:
    """Committed kernel snapshot matches the live kernel document byte for byte."""
    assert KERNEL_SNAPSHOT.is_file(), "kernel.v1.json must be committed (issue #221)"
    assert KERNEL_SNAPSHOT.read_text() == dumper.render(dumper.build_kernel_spec())


def test_kernel_snapshot_carries_no_module_surface() -> None:
    """No ``/api/v1/m/`` mount and no declared ``api_prefix`` in the kernel doc."""
    spec = json.loads(KERNEL_SNAPSHOT.read_text())
    paths = spec.get("paths", {})
    assert paths, "kernel snapshot has no paths"
    assert [p for p in paths if p.startswith("/api/v1/m/")] == []
    for name, prefix in sorted(_declared_prefixes().items()):
        hits = [p for p in paths if p == prefix or p.startswith(prefix + "/")]
        assert hits == [], f"kernel snapshot carries {name} surface: {hits[:3]}"


def test_kernel_snapshot_build_is_deterministic() -> None:
    """Two kernel builds render identical bytes (sorted keys, fixed indent)."""
    assert dumper.render(dumper.build_kernel_spec()) == dumper.render(dumper.build_kernel_spec())


def test_kernel_snapshot_identical_across_distributions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Minimal vs standard installs dump byte-identical kernel snapshots.

    Varying the installed module set (via ``JUSTERP_DEV_MODULES``, the same
    switch ``erp dev`` uses) changes the merged document but never the
    kernel one: excluding a module changes neither the kernel snapshot nor
    the kernel version (issue #221 acceptance).
    """
    from erp_api import module_routers as module_routers_module

    renders: list[str] = []
    merged_counts: list[int] = []
    for selected in ("definitely_not_a_module", None):
        if selected is None:
            monkeypatch.delenv("JUSTERP_DEV_MODULES", raising=False)
        else:
            monkeypatch.setenv("JUSTERP_DEV_MODULES", selected)
        module_routers_module._test_reset_cache()
        try:
            renders.append(dumper.render(dumper.build_kernel_spec()))
            merged_counts.append(len(dumper.build_spec()["paths"]))
        finally:
            module_routers_module._test_reset_cache()
    assert merged_counts[0] != merged_counts[1], (
        "the module switch must actually vary the installed set, "
        f"else this test proves nothing (got {merged_counts})"
    )
    assert renders[0] == renders[1]
    assert renders[0] == KERNEL_SNAPSHOT.read_text()


def test_split_is_exact_against_merged() -> None:
    """Kernel paths + module-prefix paths == merged paths (nothing lost, nothing extra)."""
    kernel_paths = set(dumper.build_kernel_spec().get("paths", {}))
    merged_paths = set(dumper.build_spec().get("paths", {}))
    prefixes = sorted(_declared_prefixes().values())
    module_paths = {
        path
        for path in merged_paths
        if any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)
    }
    assert kernel_paths | module_paths == merged_paths
    assert kernel_paths & module_paths == set()


def test_every_module_with_routes_has_a_fresh_versioned_snapshot() -> None:
    """Each module snapshot is fresh, manifest-versioned, and kernel-free."""
    from erp_api.module_routers import kernel_app_route_paths

    kernel_paths = set(kernel_app_route_paths())
    names = dumper.module_snapshot_names()
    assert names, "no module registers API routers"
    manifests = _repo_manifests()
    for name in names:
        path = MODULES_SNAPSHOT_DIR / f"{name}.json"
        assert path.is_file(), f"modules/{name}.json must be committed (issue #221)"
        assert path.read_text() == dumper.render(dumper.build_module_spec(name))
        spec = json.loads(path.read_text())
        assert spec["info"]["x-module"] == name
        assert spec["info"]["x-module-version"] == str(manifests[name].version)
        assert spec["info"]["version"] == str(manifests[name].version)
        module_paths = set(spec.get("paths", {}))
        assert module_paths, f"module snapshot {name}.json has no paths"
        assert module_paths & kernel_paths == set()


def test_minimal_boot_serves_no_module_surface() -> None:
    """A kernel-only boot serves no module route and documents none (strict absence).

    The app-level half of the §9.11 proof: with no module routers mounted,
    neither the served routes nor the served OpenAPI document contain a
    ``/api/v1/m/`` mount or a declared stable prefix. The build-artifact
    half lives in ``tools/ci/check_minimal_distribution.py``.
    """
    from erp_api.main import create_app
    from erp_api.module_routers import iter_served_routes

    app = create_app(module_routers=[])
    served = {path for path, _methods in iter_served_routes(app.routes)}
    assert dict(app.state.module_route_paths) == {} or not app.state.module_route_paths
    prefixes = sorted(_declared_prefixes().values())
    hits = [
        path
        for path in served
        if path.startswith("/api/v1/m/")
        or any(path == prefix or path.startswith(prefix + "/") for prefix in prefixes)
    ]
    assert hits == []
    document = app.openapi()
    assert isinstance(document, dict)
    doc_paths = set(document.get("paths", {}))
    assert {p for p in doc_paths if p.startswith("/api/v1/m/")} == set()
    assert {p for p in doc_paths if any(p == q or p.startswith(q + "/") for q in prefixes)} == set()


def test_merged_snapshot_still_covers_module_prefixes() -> None:
    """The merged document keeps every declared stable prefix (UI contract reads it)."""
    merged_paths = set(json.loads(MERGED_SNAPSHOT.read_text())["paths"])
    for name, prefix in sorted(_declared_prefixes().items()):
        assert any(p == prefix or p.startswith(prefix + "/") for p in merged_paths), (
            f"merged snapshot lost the {name} surface at {prefix}"
        )


def test_repo_prefixes_validate_against_real_kernel_routes() -> None:
    """The committed manifests pass the build-time collision check as-is."""
    from erp_api.module_routers import kernel_app_route_paths
    from erp_core.modules.api_prefixes import validate_api_prefixes

    validate_api_prefixes(_repo_manifests(), kernel_app_route_paths())


def test_enable_refuses_colliding_prefix_with_409() -> None:
    """A module whose ``api_prefix`` shadows the kernel is refused (409, issue #221).

    Exercises the same refusal the module enable/install endpoints use,
    against the real kernel surface: ``/api/v1/me`` is a kernel route, so a
    module claiming it can never boot.
    """
    from erp_api.modules import _refuse_colliding_prefix

    manifests = _repo_manifests()
    colliding = dict(manifests)
    colliding["probe"] = ModuleManifest(name="probe", version="0", api_prefix="/api/v1/me")
    with pytest.raises(ConflictError, match="kernel route"):
        _refuse_colliding_prefix(colliding, "probe")
    # The real modules keep enabling: no refusal without a collision.
    _refuse_colliding_prefix(manifests, "webhooks")
