"""Module catalog commands: list, install and upgrade (ARCHITECTURE.md §9.5, §9.7).

Install and upgrade share one forward-only engine: for each module in
dependency order, apply pending ``modules/<name>/migrations/*.sql`` files
via :func:`erp_core.modules.migrations.apply_module_migrations` (tracked
in ``meta.module_migrations`` with SHA-256 checksums) and sync the module
YAML into ``meta.*`` via :func:`erp_core.metadata.sync.sync_module_metadata`.
Both are idempotent: a repeat run with no new migrations and no YAML
change is a silent no-op that reports the current version.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import asyncpg
import typer
from erp_core.db import CheckedConnection, resolve_database_url
from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.loader import load_definitions, module_folders
from erp_core.metadata.sync import MetadataError, SyncResult
from erp_core.modules.manifest import ModuleManifest
from erp_core.modules.migrations import MigrationChecksumError
from erp_core.modules.registration import Module

from erp_cli.common import (
    manifests_or_error,
    ordered_for,
    register_module_services,
    repo_root,
    validate_module_name,
)

modules_app = typer.Typer(
    name="modules",
    help="List, install and upgrade ERP modules (migrate + sync metadata).",
)


async def _fetch_installed(
    conn: asyncpg.Connection,
) -> tuple[dict[str, tuple[str, str]], dict[str, int]]:
    """Installed state and per-module enabled-tenant counts (missing tables -> empty)."""
    try:
        rows = await conn.fetch("select name, version, state from meta.installed_module")
    except asyncpg.UndefinedTableError:
        return {}, {}
    installed = {r["name"]: (str(r["version"]), str(r["state"])) for r in rows}
    try:
        counts = await conn.fetch(
            "select module, count(*)::int as tenants from meta.tenant_module"
            " where state = 'enabled' group by module"
        )
    except asyncpg.UndefinedTableError:
        return installed, {}
    return installed, {r["module"]: int(r["tenants"]) for r in counts}


async def _ensure_many(
    names: list[str], database_url: str, root: Path
) -> tuple[dict[str, tuple[int, int, SyncResult]], list[str]]:
    """Apply pending migrations and sync metadata for ``names`` in order.

    Shared engine: :func:`erp_core.platform.modules.ensure_modules` owns
    the checksummed verify-then-apply loop, the metadata sync, and the
    orphan refresh — the same function the platform API jobs call — so the
    CLI and the API cannot diverge. The CLI keeps its direct database path
    (it must work when the API is down); only the engine is shared.
    """
    from erp_core.platform.modules import (
        PlatformModuleError,
        check_before_migrating,
        ensure_modules,
    )

    conn = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    try:
        try:
            await check_before_migrating(conn, names, manifests_or_error(root), root / "modules")
            shared, warnings = await ensure_modules(conn, names, root / "modules")
        except PlatformModuleError as exc:
            raise MetadataError(str(exc)) from exc
        return (
            {
                name: (item.migrations_applied, item.migration_files, item.sync)
                for name, item in shared.items()
            },
            warnings,
        )
    finally:
        await conn.close()


def _run_kernel_sync(database_url: str, root: Path) -> None:
    """Best-effort kernel sync before module installs (fresh DBs need it)."""
    from erp_core.kernel.sync import sync_kernel_metadata
    from erp_core.metadata.sync import MetadataError as _MetadataError

    try:
        result = asyncio.run(sync_kernel_metadata(database_url=database_url, repo_root=root))
    except _MetadataError as exc:
        raise typer.BadParameter(f"kernel sync failed: {exc}") from exc
    if result.changed:
        typer.echo(
            f"kernel: synced ({result.entities} entities,"
            f" {result.fields} fields, version {result.version})"
        )


def _echo_outcome(verb: str, name: str, applied: int, total: int, result: SyncResult) -> None:
    if applied or result.changed:
        typer.echo(
            f"module {name}: {verb}"
            f" ({applied} migration(s) applied,"
            f" {result.entities} entities, {result.fields} fields,"
            f" {result.views} views, version {result.version})"
        )
    else:
        typer.echo(
            f"module {name}: already up to date"
            f" ({total} migration file(s), version {result.version})"
        )


def _refuse_colliding_prefixes(manifests: dict[str, ModuleManifest]) -> None:
    """Refuse modules whose ``api_prefix`` would collide once installed.

    Runs before any migration, so a refused install changes nothing (issue
    #221, ``ARCHITECTURE.md`` §9.11). The kernel shadow rule needs the
    kernel routes: read from a module-free app build when ``erp_api`` is
    importable, otherwise module-module collisions and the reserved
    namespace still fail the command, with a warning naming the gap.
    """
    from erp_core.modules.api_prefixes import ApiPrefixCollisionError, validate_api_prefixes

    kernel_paths: set[str] = set()
    try:
        from erp_api.main import create_app
        from fastapi.routing import APIRoute

        kernel_paths = {
            route.path
            for route in create_app(module_routers=[]).routes
            if isinstance(route, APIRoute) and route.path
        }
    except Exception as exc:  # degraded envs still check module-module collisions
        typer.echo(
            f"warning: skipping the api_prefix kernel-shadow check ({exc}); "
            "module-module collisions are still enforced."
        )
    try:
        validate_api_prefixes(manifests, kernel_paths)
    except ApiPrefixCollisionError as exc:
        raise typer.BadParameter(str(exc)) from exc


def _repo_root(repo_root_opt: str) -> Path:
    """Resolve the repo root holding ``modules/`` (issue #42).

    ``--repo-root`` (or ``$JUSTERP_REPO_ROOT``) installs another checkout's
    modules with this checkout's engine (manual use); empty means the
    checked-out repo.
    """
    if repo_root_opt:
        root = Path(repo_root_opt).expanduser().resolve()
        if not (root / "modules").is_dir():
            raise typer.BadParameter(f"no modules/ under --repo-root {root}")
        return root
    return repo_root()


def _targets(name: str | None, all_modules: bool, root: Path) -> tuple[list[str], Path]:
    manifests = manifests_or_error(root)
    if all_modules and name:
        raise typer.BadParameter("pass either MODULE or --all, not both")
    if all_modules:
        wanted = sorted(manifests)
    elif name:
        validate_module_name(name)
        if name == "core":
            raise typer.BadParameter(
                "module 'core': core is the kernel and is always present"
                " (§9.11, issue #218); sync it with 'erp kernel sync'."
            )
        if name not in manifests:
            raise typer.BadParameter(f"unknown module: {name!r}")
        wanted = [name]
    else:
        raise typer.BadParameter("pass a MODULE name or --all")
    ordered = ordered_for(wanted, manifests)
    _refuse_colliding_prefixes({name: manifests[name] for name in ordered})
    for target in wanted:
        if (
            _has_tables(target, root / "modules" / target)
            and not (root / "modules" / target / "migrations").is_dir()
        ):
            raise typer.BadParameter(f"no migrations dir for module: {target!r}")
    return ordered, root


def _has_tables(module: str, module_dir: Path) -> bool:
    """Whether the module declares tables, which only its migrations create."""
    try:
        shipped = load_definitions(module_folders(module, module_dir))
    except DefinitionError as exc:
        raise typer.BadParameter(str(exc)) from exc
    return bool(shipped.entities or shipped.tables)


def _run_ensure(verb: str, ordered: list[str], database_url: str, root: Path) -> None:
    # The kernel syncs separately (``erp kernel sync``): installing modules
    # never writes a ``core`` row. ``install --all`` also ensures the kernel
    # metadata is present, so a fresh database serves kernel entities.
    from erp_core.schema import SchemaError

    if len(ordered) > 1 or (ordered and ordered != ["core"]):
        _run_kernel_sync(database_url, root)
    try:
        outcomes, warnings = asyncio.run(_ensure_many(ordered, database_url, root))
    except MigrationChecksumError as exc:
        # Tampered migration: non-zero exit naming module, file, both hashes.
        raise typer.BadParameter(str(exc)) from exc
    except SchemaError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except MetadataError as exc:
        raise typer.BadParameter(f"metadata sync failed: {exc}") from exc
    for warning in warnings:
        typer.echo(f"warning: {warning}")
    for mod in ordered:
        applied, total, result = outcomes[mod]
        _echo_outcome(verb, mod, applied, total, result)


async def _fetch_versions(database_url: str, names: list[str]) -> dict[str, str | None]:
    """Installed versions before an upgrade (None when never installed)."""
    conn = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    try:
        rows = await conn.fetch(
            "select name, version from meta.installed_module where name = any($1)",
            names,
        )
        found = {str(row["name"]): str(row["version"]) for row in rows}
        return {name: found.get(name) for name in names}
    finally:
        await conn.close()


def _module_instances() -> dict[str, Module]:
    """Installed ``Module`` objects for upgrade hooks (empty when unavailable)."""
    try:
        from erp_core.modules.discovery import discover_modules

        return dict(discover_modules())
    except Exception:
        return {}


async def _run_upgrade_hooks(
    database_url: str, ordered: list[str], old_versions: dict[str, str | None], root: Path
) -> None:
    """Run ``on_upgrade`` for tenants of modules whose version moved.

    One transaction per tenant; a failing tenant is reported and skipped
    while the others still run. Exits non-zero naming the failed modules.
    """
    from erp_core.modules.lifecycle import fetch_enabled_tenant_ids, run_upgrade_for_tenants

    manifests = manifests_or_error(root)
    instances = _module_instances()
    if instances:
        await register_module_services()
    conn = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    try:
        failures: list[str] = []
        for name in ordered:
            old = old_versions.get(name)
            manifest = manifests.get(name)
            new = str(manifest.version) if manifest is not None else None
            if old is None or new is None or old == new:
                continue
            module = instances.get(name)
            if module is None:
                continue  # metadata-only or code not installed: no hook to run.
            tenant_ids = await fetch_enabled_tenant_ids(conn, name)
            if not tenant_ids:
                continue
            # Slugs for readable per-tenant reporting (platform facts only).
            slug_rows = await conn.fetch(
                "select m.tenant_id, t.slug from meta.tenant_module m"
                " join core.tenant t on t.id = m.tenant_id"
                " where m.module = $1 and m.state = 'enabled' order by t.slug",
                name,
            )
            slugs = {str(r["tenant_id"]): str(r["slug"]) for r in slug_rows}
            outcomes = await run_upgrade_for_tenants(
                conn, module=module, from_version=str(old), tenant_ids=tenant_ids
            )
            for outcome in outcomes:
                slug = slugs.get(str(outcome.tenant_id), str(outcome.tenant_id))
                if outcome.ok:
                    typer.echo(f"module {name}: tenant {slug!r} upgraded ({old} -> {new})")
                else:
                    typer.echo(f"module {name}: tenant {slug!r} on_upgrade failed: {outcome.error}")
                    failures.append(f"{name}:{slug}")
        if failures:
            raise typer.BadParameter(
                f"on_upgrade failed for {', '.join(failures)} (tenant data kept)"
            )
    finally:
        await conn.close()


@modules_app.command("check")
def check(
    modules_opt: str = typer.Option(
        "",
        "--modules",
        help="Comma-separated modules to report on (default: every module).",
    ),
    strict_features: bool = typer.Option(
        False,
        "--strict-features",
        help="Fail when any reported module uses a feature nobody in the build provides.",
    ),
    repo_root_opt: str = typer.Option(
        "",
        "--repo-root",
        envvar="JUSTERP_REPO_ROOT",
        help="Repo root holding modules/ (default: this checkout).",
    ),
) -> None:
    """Print the feature degradation report (``ARCHITECTURE.md`` §9.12).

    For every module in the resolved set, each ``uses`` entry whose
    provider is absent, the fallback, and which module would provide it.
    A ``uses`` of a feature nobody provides is allowed (that is the
    point), so the default only reports; ``--strict-features`` turns any
    unmet ``uses`` into an error. A link field to a module that is neither
    in ``depends`` nor behind a ``uses`` feature is always an error.
    """
    from erp_core.modules.errors import DuplicateFeatureError
    from erp_core.modules.features import build_degradation, format_degradation
    from erp_core.schema import (
        SchemaError,
        check_modules,
        load_schema_catalog,
    )

    root = _repo_root(repo_root_opt)
    manifests = manifests_or_error(root)
    wanted = [item.strip() for item in modules_opt.split(",") if item.strip()]
    if wanted:
        unknown = sorted(name for name in wanted if name not in manifests)
        if unknown:
            raise typer.BadParameter(f"unknown module(s): {', '.join(unknown)}")
        selected = {name: manifests[name] for name in wanted}
    else:
        selected = dict(manifests)
    try:
        # With what they depend on: a patch names another module's entity.
        needed = {need.name for item in selected.values() for need in item.requirements}
        catalog = load_schema_catalog(root, sorted(set(selected) | needed & set(manifests)))
        check_modules(
            {name: (selected[name], root / "modules" / name) for name in sorted(selected)}, catalog
        )
    except (MetadataError, SchemaError) as exc:
        raise typer.BadParameter(str(exc)) from exc
    try:
        entries = build_degradation(selected, catalog=manifests)
    except DuplicateFeatureError as exc:
        raise typer.BadParameter(str(exc)) from exc
    typer.echo(format_degradation(entries))
    if strict_features and entries:
        raise typer.Exit(code=1)


@modules_app.command("list")
def list_modules(
    database_url: str = typer.Option(
        "",
        "--database-url",
        envvar="DATABASE_URL",
        help="Postgres URL (defaults to $DATABASE_URL; list works without it)",
    ),
) -> None:
    """List available modules with version, installed state and enabled tenants."""
    root = repo_root()
    manifests = manifests_or_error(root)
    installed: dict[str, tuple[str, str]] = {}
    counts: dict[str, int] = {}
    url = database_url or os.environ.get("DATABASE_URL", "")
    if url:
        try:
            installed, counts = asyncio.run(_fetch_lists(url))
        except (OSError, asyncpg.PostgresError) as exc:
            typer.echo(f"warning: cannot reach database ({exc}); showing manifests only")
    typer.echo("name\tversion\tinstalled\ttenants")
    for name in sorted(manifests):
        version = str(manifests[name].version)
        state = installed.get(name, ("-", "available"))[1]
        tenants = str(counts.get(name, 0)) if url and (installed or counts) else "-"
        typer.echo(f"{name}\t{version}\t{state}\t{tenants}")


async def _fetch_lists(
    database_url: str,
) -> tuple[dict[str, tuple[str, str]], dict[str, int]]:
    conn = await asyncpg.connect(database_url, connection_class=CheckedConnection)
    try:
        return await _fetch_installed(conn)
    finally:
        await conn.close()


@modules_app.command("install")
def install(
    name: str | None = typer.Argument(None, help="Module name, e.g. crm"),
    all_modules: bool = typer.Option(
        False, "--all", help="Install every available module in dependency order"
    ),
    database_url: str = typer.Option(
        "",
        "--database-url",
        envvar="DATABASE_URL",
        help="Postgres URL (defaults to $DATABASE_URL)",
    ),
    repo_root_opt: str = typer.Option(
        "",
        "--repo-root",
        envvar="JUSTERP_REPO_ROOT",
        help="Repo root holding modules/ (default: this checkout).",
    ),
) -> None:
    """Apply pending migrations for a module, then sync its YAML metadata (idempotent)."""
    url = resolve_database_url(database_url)
    root = _repo_root(repo_root_opt)
    ordered, _ = _targets(name, all_modules, root)
    _run_ensure("installed", ordered, url, root)


@modules_app.command("upgrade")
def upgrade(
    name: str | None = typer.Argument(None, help="Module name, e.g. crm"),
    all_modules: bool = typer.Option(
        False, "--all", help="Upgrade every available module in dependency order"
    ),
    database_url: str = typer.Option(
        "",
        "--database-url",
        envvar="DATABASE_URL",
        help="Postgres URL (defaults to $DATABASE_URL)",
    ),
    repo_root_opt: str = typer.Option(
        "",
        "--repo-root",
        envvar="JUSTERP_REPO_ROOT",
        help="Repo root holding modules/ (default: this checkout).",
    ),
) -> None:
    """Apply new migrations and re-sync metadata (no-op when nothing changed)."""
    url = resolve_database_url(database_url)
    root = _repo_root(repo_root_opt)
    ordered, _ = _targets(name, all_modules, root)
    old_versions = asyncio.run(_fetch_versions(url, ordered))
    _run_ensure("upgraded", ordered, url, root)
    asyncio.run(_run_upgrade_hooks(url, ordered, old_versions, root))


@modules_app.command("publish-frontend")
def publish_frontend(
    name: str = typer.Argument(..., help="Module name, e.g. crm"),
    bundle_dir: str = typer.Option(
        "",
        "--bundle-dir",
        help="Directory holding bundle.json (default: modules/<name>/frontend/dist)",
    ),
    sign_key_file: str = typer.Option(
        "",
        "--sign-key-file",
        help="Ed25519 private key (PEM) to sign the bundle entry with",
    ),
    key_id: str = typer.Option(
        "",
        "--key-id",
        envvar="JUSTERP_FRONTEND_SIGNING_KEY_ID",
        help="Key id recorded in the signature (defaults to $JUSTERP_FRONTEND_SIGNING_KEY_ID)",
    ),
    database_url: str = typer.Option(
        "",
        "--database-url",
        envvar="DATABASE_URL",
        help="Postgres URL (defaults to $DATABASE_URL)",
    ),
    repo_root_opt: str = typer.Option(
        "",
        "--repo-root",
        envvar="JUSTERP_REPO_ROOT",
        help="Repo root holding modules/ (default: this checkout).",
    ),
) -> None:
    """Validate a frontend bundle and publish it to a running platform.

    The bundle (built with ``pnpm --filter <pkg> build:bundle``) is
    validated exactly like the Platform API install job validates it —
    manifest, platform range, sizes, SHA-384 of every file, then the
    Ed25519 signature — copied into the bundle store
    (``$JUSTERP_FRONTEND_BUNDLES_DIR``) and recorded in
    ``meta.frontend_bundle``. The API and the CLI must point at the same
    store directory (a shared volume in production) or the serving route
    cannot find the published files.
    """
    import json
    from importlib import metadata as importlib_metadata

    from erp_core.frontend import (
        BundleError,
        bundle_store_dir,
        install_bundle_from_dir,
        sign_entry_bytes,
        signing_previous_public_key,
        signing_public_key,
        signing_settings,
        upsert_bundle_row,
    )

    url = resolve_database_url(database_url)
    root = _repo_root(repo_root_opt)
    validate_module_name(name)
    directory = (
        Path(bundle_dir).expanduser()
        if bundle_dir
        else root / "modules" / name / "frontend" / "dist"
    )
    manifest_path = directory / "bundle.json"
    if not manifest_path.is_file():
        raise typer.BadParameter(
            f"no bundle.json in {directory} (build it with"
            f" `pnpm --filter <pkg> build:bundle` first)"
        )
    if sign_key_file:
        try:
            private_pem = Path(sign_key_file).expanduser().read_text(encoding="utf-8")
        except OSError as exc:
            raise typer.BadParameter(f"cannot read --sign-key-file: {exc}") from exc
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise typer.BadParameter(f"unreadable bundle.json: {exc}") from exc
        if not isinstance(raw, dict):
            raise typer.BadParameter("bundle.json must be a JSON object")
        entry_rel = raw.get("entry")
        if not isinstance(entry_rel, str) or not entry_rel:
            raise typer.BadParameter("bundle.json needs a non-empty 'entry' string")
        try:
            entry_bytes = (directory / entry_rel).read_bytes()
        except OSError as exc:
            raise typer.BadParameter(f"cannot read bundle entry {entry_rel!r}: {exc}") from exc
        try:
            signature = sign_entry_bytes(entry_bytes, private_pem)
        except BundleError as exc:
            raise typer.BadParameter(str(exc)) from exc
        raw["signature"] = {"keyId": key_id or "default", "value": signature}
        manifest_path.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        typer.echo(f"module {name}: bundle entry signed (key id {raw['signature']['keyId']!r})")
    try:
        platform_version = importlib_metadata.version("erp-core")
    except importlib_metadata.PackageNotFoundError as exc:
        raise typer.BadParameter(
            "cannot determine the platform version: package 'erp-core' is not installed"
        ) from exc
    required, _active_key_id, public_key = signing_settings()
    public_pem = public_key or signing_public_key()
    if sign_key_file and public_pem is None:
        # The operator signs locally without a configured public key:
        # verify against the key they just signed with.
        from cryptography.hazmat.primitives import serialization

        private_key = serialization.load_pem_private_key(
            Path(sign_key_file).expanduser().read_bytes(), password=None
        )
        public_pem = (
            private_key.public_key()
            .public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
            .decode("utf-8")
        )
    try:
        manifest = install_bundle_from_dir(
            directory,
            module=name,
            platform_version=platform_version,
            root=bundle_store_dir(),
            require_signature=required,
            public_key_pem=public_pem,
            previous_public_key_pem=signing_previous_public_key(),
        )
    except BundleError as exc:
        raise typer.BadParameter(f"frontend bundle for {name!r} is invalid: {exc}") from exc

    async def _record() -> None:
        conn = await asyncpg.connect(url, connection_class=CheckedConnection)
        try:
            await upsert_bundle_row(conn, manifest)
        finally:
            await conn.close()

    try:
        asyncio.run(_record())
    except (OSError, asyncpg.PostgresError) as exc:
        raise typer.BadParameter(f"cannot record the frontend bundle: {exc}") from exc
    typer.echo(
        f"module {name}: frontend bundle {manifest.version} published"
        f" ({len(manifest.files)} file(s), entry {manifest.entry})"
    )
