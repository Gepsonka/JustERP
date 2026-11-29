"""Dump the canonical static OpenAPI snapshots (issues #104 and #221).

The contract is split per target (``ARCHITECTURE.md`` §9.11): the kernel
document (kernel routes only, ``info.version`` is the kernel version from
``create_app``) plus one document and version per module with routes
(``info.version`` and ``x-module-version`` come from the manifest
``version``). Excluding a module changes neither the kernel snapshot nor
the kernel version. The merged ``openapi.v1.json`` stays as the document
the UI-to-API contract test reads (it covers UI calls across every
installed module).

Usage::

    uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py
    uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py --check
    uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py \
        --target kernel
    uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py \
        --target module:webhooks

``--check`` exits non-zero when any selected live document differs from
its snapshot (so the ``openapi-contract`` CI scope fails instead of
publishing a stale contract). Regenerating is a one-command step by
design: the snapshots change whenever any ticket adds routes.
"""

from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parents[2]
OPENAPI_DIR = REPO_ROOT / "apps" / "api" / "openapi"
SNAPSHOT = OPENAPI_DIR / "openapi.v1.json"
KERNEL_SNAPSHOT = OPENAPI_DIR / "kernel.v1.json"
MODULES_DIR = OPENAPI_DIR / "modules"


def build_spec() -> dict[str, object]:
    """Build the live merged document via the app factory (no database)."""
    from erp_api.main import create_app

    spec = create_app().openapi()
    if not isinstance(spec, dict):
        raise TypeError("create_app().openapi() must return a dict")
    return spec


def build_kernel_spec() -> dict[str, Any]:
    """Build the kernel-only document: no module routers, no module paths.

    The builder passes ``module_routers=[]`` explicitly, so the result is
    independent of which modules are installed in the environment: dumping
    from a ``minimal`` and from a ``standard`` build produces byte-identical
    output (issue #221, proven by ``openapi_split_targets_test.py``).
    """
    from erp_api.main import create_app

    spec = create_app(module_routers=[]).openapi()
    if not isinstance(spec, dict):
        raise TypeError("create_app().openapi() must return a dict")
    return spec


def _module_registrations(name: str) -> list[Any]:
    """Router registrations of one module, in module dependency order."""
    from erp_api.module_routers import build_module_router_registrations

    registrations = asyncio.run(build_module_router_registrations())
    return [reg for reg in registrations if reg.module == name]


def module_snapshot_names() -> list[str]:
    """Sorted names of installed modules that register API routers."""
    from erp_api.module_routers import build_module_router_registrations

    registrations = asyncio.run(build_module_router_registrations())
    return sorted({reg.module for reg in registrations})


def _repo_manifests() -> dict[str, Any]:
    """Repo manifests by module name (empty outside a checkout)."""
    from erp_core.modules.discovery import load_repo_manifests

    directory = REPO_ROOT / "modules"
    if not directory.is_dir():
        return {}
    try:
        return dict(load_repo_manifests(directory))
    except Exception:
        return {}


def _collect_refs(node: Any, into: set[str]) -> None:
    """Collect ``#/components/schemas/<Name>`` references under ``node``."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            into.add(ref.rsplit("/", 1)[-1])
        for value in node.values():
            _collect_refs(value, into)
    elif isinstance(node, list):
        for value in node:
            _collect_refs(value, into)


def _prune_schemas(spec: dict[str, Any]) -> dict[str, Any]:
    """Keep only schemas reachable from ``paths`` (transitively)."""
    components = spec.get("components")
    if not isinstance(components, dict):
        return spec
    schemas = components.get("schemas")
    if not isinstance(schemas, dict):
        return spec
    wanted: set[str] = set()
    _collect_refs(spec.get("paths"), wanted)
    keep = set(wanted)
    queue = sorted(wanted)
    while queue:
        name = queue.pop()
        schema = schemas.get(name)
        if not isinstance(schema, dict):
            continue
        before = set(keep)
        _collect_refs(schema, keep)
        queue.extend(sorted(keep - before))
    pruned = {name: schema for name, schema in schemas.items() if name in keep}
    spec["components"] = {**components, "schemas": pruned}
    return spec


def build_module_spec(name: str) -> dict[str, Any]:
    """Build one module's document: its routes only, versioned by manifest.

    Modules declaring ``api_prefix`` snapshot their stable top-level
    surface (the in-schema mount); modules without one snapshot their
    ``/api/v1/m/<module>`` surface instead. Kernel paths never appear:
    excluding the module — or any other — cannot change this document
    except through the module's own routers, and cannot change the kernel
    document at all.
    """
    from erp_api.main import create_app
    from fastapi import FastAPI

    registrations = _module_registrations(name)
    if not registrations:
        raise KeyError(f"module {name!r} registers no API routers: no snapshot")
    manifests = _repo_manifests()
    manifest = manifests.get(name)
    version = str(manifest.version) if manifest is not None else "0"
    kernel_paths = set(build_kernel_spec().get("paths", {}))
    module_app = create_app(module_routers=list(registrations))
    full = module_app.openapi()
    if not isinstance(full, dict):
        raise TypeError("create_app().openapi() must return a dict")
    full_paths = full.get("paths", {})
    module_paths = {
        path: item
        for path, item in (full_paths.items() if isinstance(full_paths, dict) else [])
        if path not in kernel_paths
    }
    if not module_paths:
        # No stable-prefix surface: snapshot the ``/api/v1/m/<module>``
        # mounts instead (a throwaway app gives the full operations, which
        # the deployment app keeps out of schema by design).
        probe = FastAPI(title=f"JustERP {name} module probe", version=version)
        for registration in registrations:
            probe.include_router(
                registration.router,
                prefix=f"/api/v1/m/{registration.module}{registration.prefix}",
                tags=[registration.module, *registration.tags],
            )
        probed = probe.openapi()
        probed_paths = probed.get("paths", {})
        module_paths = dict(probed_paths) if isinstance(probed_paths, dict) else {}
    spec: dict[str, Any] = {
        "openapi": full.get("openapi", "3.1.0"),
        "info": {
            "title": f"JustERP {name} API",
            "version": version,
            "x-module": name,
            "x-module-version": version,
        },
        "paths": module_paths,
        "components": full.get("components", {}),
    }
    return _prune_schemas(spec)


def module_snapshot_path(name: str) -> Path:
    """Committed snapshot path for one module."""
    return MODULES_DIR / f"{name}.json"


def selected_targets(target: str) -> list[str]:
    """Expand ``--target`` to ``['kernel', 'module:<name>', ..., 'merged']``."""
    if target == "all":
        return ["kernel", *[f"module:{name}" for name in module_snapshot_names()], "merged"]
    if target in {"kernel", "merged"}:
        return [target]
    if target.startswith("module:"):
        name = target.split(":", 1)[1]
        if name not in module_snapshot_names():
            raise KeyError(f"unknown module target {target!r}: no API routers registered")
        return [target]
    raise ValueError(
        f"unknown target {target!r} (want 'kernel', 'module:<name>', 'merged' or 'all')."
    )


def build_target(target: str) -> tuple[Path, dict[str, Any]]:
    """Snapshot path and live document for one selected target."""
    if target == "kernel":
        return KERNEL_SNAPSHOT, build_kernel_spec()
    if target == "merged":
        spec = build_spec()
        assert isinstance(spec, dict)
        return SNAPSHOT, spec
    assert target.startswith("module:")
    name = target.split(":", 1)[1]
    return module_snapshot_path(name), build_module_spec(name)


def render(spec: dict[str, object]) -> str:
    """Deterministic serialization: sorted keys, fixed indent, trailing newline."""
    return json.dumps(spec, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def _regenerate_command(target: str) -> str:
    base = "uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py"
    return base if target == "all" else f"{base} --target {target}"


def check_target(target: str) -> str | None:
    """Compare one live document against its snapshot; return drift or ``None``."""
    path, live = build_target(target)
    rendered = render(live)
    committed = path.read_text() if path.is_file() else ""
    if committed == rendered:
        return None
    diff = "".join(
        difflib.unified_diff(
            committed.splitlines(keepends=True),
            rendered.splitlines(keepends=True),
            fromfile=f"committed/{path.name}",
            tofile=f"live/{path.name}",
        )
    )
    return (
        f"OpenAPI snapshot drifted ({target}). Regenerate with:\n"
        f"  {_regenerate_command(target)}\n{diff}"
    )


def main(argv: list[str] | None = None) -> int:
    """Write (or with ``--check`` compare) the OpenAPI snapshots; return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the snapshots match the live documents instead of writing them",
    )
    parser.add_argument(
        "--target",
        default="all",
        help="snapshot target: 'kernel', 'module:<name>', 'merged' or 'all' (default)",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="snapshot path (only with a single --target; default: the committed path)",
    )
    args = parser.parse_args(argv)
    try:
        targets = selected_targets(args.target)
    except (KeyError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.out is not None and len(targets) != 1:
        print("error: --out needs a single --target", file=sys.stderr)
        return 2
    if args.check:
        failures = 0
        for target in targets:
            drift = check_target(target)
            if drift is None:
                path, live = build_target(target)
                print(f"OpenAPI snapshot is fresh ({target}, {len(render(live))} bytes).")
            else:
                print(drift, file=sys.stderr)
                failures += 1
        return 1 if failures else 0
    for target in targets:
        path, live = build_target(target)
        rendered = render(live)
        out = args.out if args.out is not None else path
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(rendered)
        print(f"wrote snapshot {target} to {out} ({len(rendered)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
