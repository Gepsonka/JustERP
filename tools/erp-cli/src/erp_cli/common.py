"""Shared CLI helpers: repo layout, module manifests, dependency order (ARCH §9.5)."""

from __future__ import annotations

import os
from pathlib import Path

import typer
from erp_core.modules.discovery import load_repo_manifests
from erp_core.modules.errors import ManifestError, ModuleDiscoveryError, ModuleResolutionError
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.resolver import resolve

_VALID_MODULE_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


def repo_root() -> Path:
    """Repo root: ``$JUSTERP_REPO_ROOT``, else this checkout (common.py, 4 levels up).

    Images install the CLI into a virtualenv outside the tree and set
    ``JUSTERP_REPO_ROOT`` to where ``db/``, ``modules/`` and ``schemas/`` are.
    """
    override = os.environ.get("JUSTERP_REPO_ROOT", "")
    if override:
        return Path(override).expanduser().resolve()
    return Path(__file__).resolve().parents[4]


def validate_module_name(name: str) -> None:
    """Reject names that cannot be a module directory or SQL identifier part."""
    if (
        not name
        or name[0] not in "abcdefghijklmnopqrstuvwxyz"
        or any(ch not in _VALID_MODULE_CHARS for ch in name)
    ):
        raise typer.BadParameter(f"invalid module name: {name!r}")


def manifests_or_error(root: Path) -> dict[str, ModuleManifest]:
    """Load every ``modules/*/module.yaml`` or exit with a readable error."""
    try:
        loaded = load_repo_manifests(root / "modules")
    except (ManifestError, ModuleDiscoveryError) as exc:
        raise typer.BadParameter(f"cannot read module manifests: {exc}") from exc
    return dict(loaded)


def closure(target: str, manifests: dict[str, ModuleManifest]) -> set[str]:
    """``target`` plus its required and present-optional dependencies, transitively.

    ``core`` (the kernel, §9.11) is implicit: legacy edges never enter.
    """
    from erp_core.kernel import KERNEL_NAME

    seen: set[str] = set()
    stack = [target]
    while stack:
        name = stack.pop()
        if name in seen:
            continue
        if name == KERNEL_NAME:
            continue  # the kernel is always present: no manifest, no closure.
        manifest = manifests.get(name)
        if manifest is None:
            raise typer.BadParameter(f"unknown module: {name!r}")
        seen.add(name)
        for req in (*manifest.requirements, *manifest.optional_requirements):
            if req.name == KERNEL_NAME:
                continue  # implicit kernel dependency (§9.11).
            if req.name not in manifests:
                # Absent optional deps are ignored (ARCH §9.2); missing
                # required deps are a hard error.
                if any(req.name == r.name for r in manifest.requirements):
                    raise typer.BadParameter(f"module {name!r} needs missing module {req.name!r}")
                continue
            if req.name not in seen:
                stack.append(req.name)
    return seen


def ordered_for(targets: list[str], manifests: dict[str, ModuleManifest]) -> list[str]:
    """Dependency order for ``targets`` and everything they need, ending with them."""
    try:
        order = resolve(manifests).order
    except ModuleResolutionError as exc:
        raise typer.BadParameter(f"cannot resolve module dependencies: {exc}") from exc
    wanted: set[str] = set()
    for target in targets:
        wanted |= closure(target, manifests)
    return [name for name in order if name in wanted]


async def register_module_services() -> None:
    """Register every installed module so lifecycle hooks find each other's services.

    ``on_install`` / ``on_upgrade`` hooks reach other modules through the
    process service registry (issue #348: Sales seeds its print formats
    through ``printing.formats``). The API and the worker build it at
    startup; the CLI builds it before running hooks. Registration needs no
    database. A module that fails to register is reported and its
    services stay absent, so hooks degrade as they would without it.
    """
    from erp_core.registries import build_engine_registries

    try:
        await build_engine_registries()
    except Exception as exc:  # noqa: BLE001 - report and degrade, like module discovery
        typer.echo(f"warning: module services unavailable to lifecycle hooks: {exc}", err=True)
