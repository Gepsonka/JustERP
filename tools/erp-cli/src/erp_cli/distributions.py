"""Named distributions: list and show ``distributions/<name>.yaml`` (ARCH 9.13)."""

from __future__ import annotations

import typer

from erp_cli.build import (
    BuildError,
    distributions_dir,
    list_named_distributions,
    resolve_named_chain,
)
from erp_cli.common import repo_root

distributions_app = typer.Typer(
    name="distributions",
    help="List and show named distributions (minimal, standard, crm).",
)


@distributions_app.command("list")
def list_distributions() -> None:
    """List named distributions with their direct members."""
    root = repo_root()
    names = list_named_distributions(root)
    if not names:
        typer.echo(f"no named distributions in {distributions_dir(root)}")
        return
    for name in names:
        try:
            sources, _, _ = resolve_named_chain(name, root)
        except BuildError as exc:
            typer.echo(f"{name}: error: {exc}")
            continue
        members = ", ".join(s.name for s in sources) or "(kernel only)"
        typer.echo(f"{name}: {members}")


@distributions_app.command("show")
def show_distribution(
    name: str = typer.Argument(..., help="Named distribution, e.g. minimal."),
    resolved: bool = typer.Option(
        False,
        "--resolved",
        help="Show the full resolved list with the reason each module is included.",
    ),
    strict: bool = typer.Option(
        False,
        "--strict",
        help="Fail when the distribution lists a module missing from this checkout.",
    ),
) -> None:
    """Show a named distribution's members, optionally fully resolved."""
    root = repo_root()
    try:
        sources, origins, chain = resolve_named_chain(name, root, strict=strict)
    except BuildError as exc:
        typer.echo(f"error: {exc}")
        raise typer.Exit(code=1) from exc
    if chain[1:]:
        typer.echo(f"extends: {' -> '.join(chain)}")
    if not resolved:
        if not sources:
            typer.echo(f"{name}: kernel only (no modules listed; core is implicit)")
        else:
            for source in sources:
                typer.echo(f"{source.name}: {origins.get(source.name, '')} ({source.kind})")
        return
    # Resolved: named members plus their required deps and auto-install bridges.
    from erp_core.modules.manifest import load_manifest
    from erp_core.modules.resolver import resolve_auto_install

    manifests = {}
    for source in sources:
        if source.kind != "builtin":
            continue
        manifest_path = root / "modules" / source.name / "module.yaml"
        if not manifest_path.is_file():
            continue
        try:
            manifests[source.name] = load_manifest(manifest_path)
        except Exception as exc:
            raise typer.BadParameter(
                f"cannot read module manifest for '{source.name}': {exc}"
            ) from exc
    # Also consider every repo module as a bridge candidate (ARCH 9.11).
    import erp_core.modules.discovery as discovery

    try:
        all_manifests = dict(discovery.load_repo_manifests(root / "modules"))
    except Exception:
        all_manifests = dict(manifests)
    resolved_origins: dict[str, str] = dict(origins)
    selected = {s.name for s in sources} | {"core"}
    # Core is implicit; drop it from the direct list when it was not listed.
    if "core" not in {s.name for s in sources}:
        resolved_origins.setdefault("core", "kernel (always included)")
    # Closure over required + present-optional deps.
    closure = set(selected)
    stack = list(selected)
    while stack:
        current = stack.pop()
        manifest = manifests.get(current) or all_manifests.get(current)
        if manifest is None:
            continue
        for req in (*manifest.requirements, *manifest.optional_requirements):
            dep = req.name
            if dep not in all_manifests and dep not in manifests:
                continue
            if dep not in closure:
                closure.add(dep)
                resolved_origins.setdefault(dep, f"dependency of '{current}'")
                if dep in all_manifests:
                    manifests[dep] = all_manifests[dep]
                stack.append(dep)
    try:
        bridges = resolve_auto_install(closure, all_manifests)
    except Exception:
        bridges = set()
    for bridge in sorted(bridges):
        if bridge not in closure:
            closure.add(bridge)
            resolved_origins.setdefault(bridge, "bridge")
    # Dependency order for display.
    try:
        from erp_core.modules.resolver import resolve

        order = list(resolve({k: v for k, v in all_manifests.items() if k in closure}).order)
    except Exception:
        order = sorted(closure)
    for mod_name in order:
        typer.echo(f"{mod_name}: {resolved_origins.get(mod_name, 'deploy manifest')}")
