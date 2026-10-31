"""Previous-release mode for the upgrade suite (issue #42).

Installs the module set from a previous git ref into a scratch database,
adds the fixture customizations from
``packages/erp-core/tests/upgrade_fixtures.py`` on two tenants, upgrades to
the checked-out version, and verifies the customizations still apply by
comparing compiled-metadata snapshots before and after::

    uv run python tools/ci/upgrade_from_ref.py --from-ref v0.1.0

The previous ref is exported with ``git archive <ref>`` into a temporary
directory: the working tree is never touched (no ``checkout``) and no
``worktree`` registration is left behind.

The flow, in order:

1. Export the old ref to a temp dir; read its ``supabase/migrations/*.sql``.
2. Create a scratch database ``uprel_<random>`` (dropped in a ``finally``;
   the shared dev database is never touched) and apply a scratch-only shim
   (``extensions``/``pgmq`` schemas plus a minimal ``auth.users`` table —
   the supabase-managed auth schema is not part of ``supabase/migrations``)
   followed by the old ref's platform migrations in filename order.
3. Install the old ref's modules at their old versions from the exported
   tree (same engine as ``erp modules install --all --repo-root <export>``),
   discover a form+list entity at runtime (no business-module names in this
   tool), create two tenants, and add every fixture customization kind
   through the real ``meta.customization`` path.
4. Snapshot the compiled metadata for every tenant (canonical JSON,
   volatile keys stripped).
5. Move the same database to the checked-out version: apply the platform
   migrations this checkout has beyond the old ref, run the real module
   upgrade (verify, apply, sync, orphan refresh) and snapshot again.
6. Compare with ``upgrade_snapshot.check_release_diff`` against an explicit,
   reviewable expected-diff file (``--expected-diff``; empty or absent
   means the snapshots must match exactly, apart from changes on entities
   the orphan report lists).

There is no release tag yet: when none exists the mode reports
``no previous release to upgrade from`` and succeeds (exit 0), so the
upgrade job stays green on a project with no releases.

Importing this module is standard library only; the database flow imports
``asyncpg``/``erp_core``/``erp_cli`` lazily so unit tests stay dependency-free.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import upgrade_snapshot as snap

__all__ = [
    "check_release_verdict",
    "discover_fixture_binding",
    "export_ref_to_dir",
    "install_tree_modules",
    "list_release_tags",
    "load_expected_diff",
    "load_fixture_builders",
    "platform_files",
    "resolve_from_ref",
    "run_previous_release_upgrade",
    "scratch_engine_url_for",
    "scratch_url_for",
]

#: Scratch database name prefix (random hex suffix per run).
SCRATCH_DB_PREFIX = "uprel_"

#: Scratch-only shim: supabase-managed schemas that ``supabase/migrations``
#: does not create, applied before the old ref's platform files. ``auth`` is
#: a minimal FK target for ``core."user"``; nothing here alters platforms.
_SHIM_SQL = """\
create schema if not exists extensions;
create schema if not exists pgmq;
create schema if not exists auth;
create table if not exists auth.users (
  id uuid primary key,
  email text,
  encrypted_password text
);
"""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _git_bytes(repo: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        check=False,
    )


def list_release_tags(repo: Path) -> list[str]:
    """Return ``v*`` tags sorted newest-first (empty when no release yet)."""
    proc = _git(repo, "tag", "--list", "v*", "--sort=-v:refname")
    if proc.returncode != 0:
        return []
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def resolve_from_ref(repo: Path, from_ref: str | None) -> str | None:
    """Resolve the ref to upgrade from, or ``None`` when no release exists.

    An explicit ``--from-ref`` always wins (verified to exist); otherwise
    the newest ``v*`` tag is used. ``None`` means "no previous release to
    upgrade from" and the caller must succeed without doing anything.
    """
    if from_ref:
        proc = _git(repo, "rev-parse", "--verify", "--quiet", f"{from_ref}^{{commit}}")
        if proc.returncode != 0:
            raise SystemExit(f"unknown git ref {from_ref!r}")
        return from_ref
    tags = list_release_tags(repo)
    return tags[0] if tags else None


def export_ref_to_dir(repo: Path, ref: str, dest: Path) -> Path:
    """Export ``ref`` into ``dest`` with ``git archive`` (working tree untouched)."""
    dest.mkdir(parents=True, exist_ok=True)
    archive = _git_bytes(repo, "archive", ref)
    if archive.returncode != 0:
        detail = archive.stderr.decode("utf-8", "replace").strip()
        raise SystemExit(f"cannot archive git ref {ref!r}: {detail}")
    # ``git archive`` writes a tar to stdout: feed it straight into tarfile
    # without shelling out to ``tar`` (Windows-safe, stdlib-only).
    import io

    with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r") as tar:
        # git archive never emits absolute paths or "..", but guard anyway.
        for member in tar.getmembers():
            target = (dest / member.name).resolve()
            if target != dest.resolve() and dest.resolve() not in target.parents:
                raise SystemExit(f"ref {ref!r} escapes the export dir: {member.name}")
        tar.extractall(path=dest, filter="data")
    return dest


def _toplevel(repo: Path) -> Path:
    """Resolve the worktree root for ``repo`` (falls back to ``repo``)."""
    proc = _git(repo, "rev-parse", "--show-toplevel")
    if proc.returncode == 0 and proc.stdout.strip():
        return Path(proc.stdout.strip())
    return repo


def _short_sha(repo: Path, ref: str) -> str:
    proc = _git(repo, "rev-parse", "--short", ref)
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    return ref


def platform_files(root: Path) -> list[Path]:
    """Sorted ``supabase/migrations/*.sql`` under ``root``."""
    return sorted((root / "supabase" / "migrations").glob("*.sql"))


def scratch_url_for(admin_url: str, name: str) -> str:
    """Swap the database path of ``admin_url`` for scratch database ``name``."""
    parts = urlsplit(admin_url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{name}", parts.query, parts.fragment))


def scratch_engine_url_for(admin_url: str, db_name: str) -> str:
    """Engine URL for a scratch DB: same server, ``erp_engine`` role.

    The engine pool must connect as ``erp_engine`` (password ``postgres``
    per ``0001_platform.sql``, matching CI's ``ENGINE_DATABASE_URL``),
    never as the admin superuser: the RLS policies target ``erp_engine``
    and superusers bypass RLS, so compiling as superuser would leak every
    tenant's customizations into one document (phantom collisions).
    """
    base = scratch_url_for(admin_url, db_name)
    scheme, rest = base.split("://", 1)
    host = rest.split("@", 1)[1] if "@" in rest else rest
    return f"{scheme}://erp_engine:postgres@{host}"


def load_expected_diff(path: Path | None) -> dict[str, list[str]]:
    """Read the expected-diff file (absent means exact match)."""
    if path is None or not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"expected-diff {path}: cannot read ({exc})") from exc
    if not isinstance(raw, dict):
        raise SystemExit(f"expected-diff {path} must be a JSON object")
    expected: dict[str, list[str]] = {}
    for entity, lines in raw.items():
        if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
            raise SystemExit(f"expected-diff {path}: {entity!r} must map to a list of lines")
        expected[str(entity)] = [str(line) for line in lines]
    return expected


def load_fixture_builders(new_root: Path) -> Any:
    """Load ``packages/erp-core/tests/upgrade_fixtures.py`` from a repo root.

    ``importlib`` (not ``sys.path``) so static tooling stays clean and the
    The checkout enclosing this tool is the fallback, so temp repos used
    in tests (which carry only migrations, schemas and modules) still bind
    the checkout's fixtures.
    """
    tool_root = Path(__file__).resolve().parents[2]
    candidates = [new_root] if tool_root == new_root else [new_root, tool_root]
    for root in candidates:
        path = root / "packages" / "erp-core" / "tests" / "upgrade_fixtures.py"
        if path.exists():
            break
    else:
        raise SystemExit(
            "cannot load fixture builders from " + ", ".join(str(root) for root in candidates)
        )
    spec = importlib.util.spec_from_file_location("upgrade_fixtures", path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load fixture builders from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _walk_refs(node: Any) -> Iterator[tuple[str, str]]:
    """Yield ``(id, field)`` pairs from a view layout, depth-first."""
    if isinstance(node, dict):
        element_id = node.get("id")
        field = node.get("field")
        if isinstance(element_id, str) and isinstance(field, str):
            yield element_id, field
        for value in node.values():
            yield from _walk_refs(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk_refs(item)


async def discover_fixture_binding(conn: Any) -> dict[str, Any] | None:
    """Pick a form+list entity and bind fixture names to its real refs.

    Returns ``None`` when no active entity has both a form and a list view.
    ``field`` is the first non-required ``data``/``text``/``select`` field
    (fallback: the first non-required field); the custom field name falls
    back to a numbered variant when taken.
    """
    views = await conn.fetch(
        "select key, entity_key, view_type, layout from meta.view"
        " where is_active order by entity_key, key"
    )
    by_entity: dict[str, dict[str, Any]] = {}
    for row in views:
        slot = by_entity.setdefault(row["entity_key"], {})
        layout = row["layout"]
        if isinstance(layout, str):
            try:
                layout = json.loads(layout)
            except ValueError:
                continue  # not our layout shape; ignore this view
        slot.setdefault(row["view_type"], []).append({**row, "layout": layout})
    for entity_key in sorted(by_entity):
        slot = by_entity[entity_key]
        if "form" not in slot or "list" not in slot:
            continue
        form_refs = [pair for view in slot["form"] for pair in _walk_refs(view["layout"])]
        list_refs = [pair for view in slot["list"] for pair in _walk_refs(view["layout"])]
        if not form_refs or not list_refs:
            continue
        fields = await conn.fetch(
            "select fieldname, fieldtype, required from meta.field"
            " where entity_key = $1 order by fieldname",
            entity_key,
        )
        candidates = [row for row in fields if not row["required"]]
        if not candidates:
            continue
        picked = next(
            (row for row in candidates if row["fieldtype"] in ("data", "text", "select")),
            candidates[0],
        )
        field = str(picked["fieldname"])
        taken = {str(row["fieldname"]) for row in fields}
        custom_name = "x_topic"
        counter = 2
        while custom_name in taken:
            custom_name = f"x_topic_{counter}"
            counter += 1
        kanban = slot.get("kanban")
        kanban_refs = [pair for view in (kanban or []) for pair in _walk_refs(view["layout"])]
        naming = await conn.fetchval(
            "select naming_rule from meta.entity where key = $1", entity_key
        )
        return {
            "entity_key": entity_key,
            "field": field,
            "form_key": str(slot["form"][0]["key"]),
            "form_element": form_refs[0][0],
            "list_key": str(slot["list"][0]["key"]),
            "list_element": list_refs[0][0],
            "kanban_key": str(kanban[0]["key"]) if kanban else None,
            "kanban_element": kanban_refs[0][0] if kanban_refs else None,
            "custom_field_name": custom_name,
            "has_naming": naming is not None,
        }
    return None


async def install_tree_modules(
    conn: Any, root: Path, wanted: Sequence[str] | None = None
) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """Run the real module upgrade engine (verify, apply, sync, orphans).

    Same steps as ``erp modules install``/``upgrade`` for every module in
    dependency order; returns ``(outcomes, orphan_report)``.
    """
    from erp_cli.common import manifests_or_error, ordered_for
    from erp_core.metadata.customizations import refresh_orphan_flags
    from erp_core.metadata.sync import MetadataError, sync_module_metadata
    from erp_core.modules.migrations import (
        apply_module_migrations,
        verify_module_migrations,
    )

    manifests = manifests_or_error(root)
    if wanted is None:
        wanted = sorted(manifests)
    ordered = ordered_for(list(wanted), manifests)
    targets = [(name, root / "modules" / name / "migrations") for name in ordered]
    await verify_module_migrations(conn, targets)
    outcomes: dict[str, Any] = {}
    for name in ordered:
        applied = await apply_module_migrations(conn, name, root / "modules" / name / "migrations")
        try:
            result = await sync_module_metadata(name, conn=conn, repo_root=root)
        except MetadataError as exc:
            raise SystemExit(f"metadata sync failed for module {name}: {exc}") from exc
        outcomes[name] = {"applied": len(applied.applied), "result": result}
    try:
        orphan_report = await refresh_orphan_flags(conn)
    except Exception:
        orphan_report = {"orphaned": [], "revived": []}
    return outcomes, orphan_report


async def _make_flow_member(conn: Any, tag: str) -> tuple[Any, Any]:
    """Create a tenant + user + Tenant Admin role (mirrors the v1/v2 suite)."""
    import uuid

    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    role_id = uuid.uuid4()
    await conn.execute(
        "INSERT INTO auth.users (id, email, encrypted_password) VALUES ($1, $2, 'x')",
        user_id,
        f"uprel-{tag}-{user_id.hex[:8]}@test.example",
    )
    await conn.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"UpRel {tag}",
        f"uprel-{tag}-{tenant_id.hex[:8]}",
    )
    await conn.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await conn.execute(
        "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, 'Tenant Admin')",
        role_id,
        tenant_id,
    )
    await conn.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        user_id,
        role_id,
    )
    return tenant_id, user_id


def _entity_for_target(target: str, entities: Sequence[str]) -> str | None:
    """Map an orphan target back to its entity via longest-prefix matching."""
    for name in sorted(entities, key=len, reverse=True):
        if target == name or target.startswith(f"{name}."):
            return name
    return None


async def run_previous_release_upgrade(
    *,
    new_root: Path,
    ref: str,
    admin_url: str,
    expected: Mapping[str, Sequence[str]] | None = None,
    export_parent: Path | None = None,
    keep_export: bool = False,
    keep_db: bool = False,
    progress: Any = print,
) -> dict[str, Any]:
    """Install ``ref``, customize, upgrade to ``new_root``, compare snapshots.

    Returns a summary dict with ``ok`` (bool), ``ref``, ``db``, ``diffs``,
    ``problems``, ``orphaned``/``revived`` rows and snapshot sizes. The
    scratch database is always dropped unless ``keep_db`` (debugging only).
    """
    import asyncpg
    from erp_core.db import engine_transaction_for
    from erp_core.metadata.compiler import get_compiled_entity

    uf = load_fixture_builders(new_root)
    summary: dict[str, Any] = {"ref": ref, "ok": False}
    dest = Path(tempfile.mkdtemp(prefix="upgrade-from-", dir=export_parent))
    old_root = export_ref_to_dir(new_root, ref, dest)
    summary["export"] = str(dest)
    try:
        old_files = platform_files(old_root)
        if not old_files:
            raise SystemExit(f"ref {ref!r} has no supabase/migrations/*.sql")
        db_name = f"{SCRATCH_DB_PREFIX}{secrets.token_hex(4)}"
        summary["db"] = db_name
        scratch_url = scratch_url_for(admin_url, db_name)

        async def _compile(pool: Any, tenant_id: Any, user_id: Any, entity: str) -> Any:
            async with engine_transaction_for(
                user_id=str(user_id), tenant_id=str(tenant_id), pool=pool
            ) as tx:
                document, _etag = await get_compiled_entity(
                    tx, tenant_id=tenant_id, entity_key=entity
                )
                data = document.model_dump() if hasattr(document, "model_dump") else dict(document)
                return snap.snapshot_to_canonical(data)

        async def _flow() -> dict[str, Any]:
            admin = await asyncpg.connect(admin_url)
            try:
                await admin.execute(f'CREATE DATABASE "{db_name}"')
            finally:
                await admin.close()
            result: dict[str, Any] = {}
            conn = await asyncpg.connect(scratch_url)
            pool = await asyncpg.create_pool(scratch_engine_url_for(admin_url, db_name))
            try:
                await conn.execute(_SHIM_SQL)
                for path in old_files:
                    await conn.execute(path.read_text())
                result["platform_old"] = [path.name for path in old_files]
                old_names = [path.name for path in old_files]
                await install_tree_modules(conn, old_root)
                binding = await discover_fixture_binding(conn)
                if binding is None:
                    raise SystemExit(f"ref {ref!r}: no form+list entity to customize")
                result["entity"] = binding["entity_key"]
                members = [await _make_flow_member(conn, f"t{i}") for i in (0, 1)]
                rows = uf.upgrade_customizations_for(
                    binding["entity_key"],
                    form_key=binding["form_key"],
                    list_key=binding["list_key"],
                    kanban_key=binding["kanban_key"],
                    field=binding["field"],
                    form_element=binding["form_element"],
                    list_element=binding["list_element"],
                    kanban_element=binding["kanban_element"] or "k_title",
                    custom_field_name=binding["custom_field_name"],
                )
                if not binding["has_naming"]:
                    rows = [row for row in rows if row[0] != "naming_override"]
                import json as _json

                custom_count = 0
                for tenant_id, _user_id in members:
                    for kind, target, payload in rows:
                        await conn.execute(
                            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                            " VALUES ($1, $2, $3, $4::jsonb)",
                            tenant_id,
                            target,
                            kind,
                            _json.dumps(payload),
                        )
                        custom_count += 1
                result["customizations"] = custom_count

                async def compile_fn(tenant: str, user: str, entity: str) -> Any:
                    return await _compile(pool, tenant, user, entity)

                before = await snap.snapshot_database(scratch_url, compile_fn)
                new_files = platform_files(new_root)
                pending = [path for path in new_files if path.name not in set(old_names)]
                for path in pending:
                    await conn.execute(path.read_text())
                result["platform_new"] = [path.name for path in pending]
                _outcomes, orphan_report = await install_tree_modules(conn, new_root)
                orphaned = list(orphan_report.get("orphaned", ()))
                revived = list(orphan_report.get("revived", ()))
                after = await snap.snapshot_database(scratch_url, compile_fn)
                return {
                    **result,
                    "before": len(before),
                    "after": len(after),
                    "orphaned": orphaned,
                    "revived": revived,
                    "before_snapshot": before,
                    "after_snapshot": after,
                }
            finally:
                await pool.close()
                await conn.close()

        flow_result = await _flow()
        summary.update(
            {key: value for key, value in flow_result.items() if not key.endswith("_snapshot")}
        )
        entities = sorted(
            {key.split(":", 1)[1] for key in flow_result["after_snapshot"] if ":" in key}
        )
        orphan_entities = {
            entity
            for row in (*flow_result["orphaned"], *flow_result["revived"])
            if (entity := _entity_for_target(str(row["target"]), entities)) is not None
        }
        summary["orphan_entities"] = sorted(orphan_entities)
        diffs = snap.diff_snapshots(flow_result["before_snapshot"], flow_result["after_snapshot"])
        ok, problems = snap.check_release_diff(dict(diffs), dict(expected or {}), orphan_entities)
        summary["diffs"] = dict(diffs)
        summary["problems"] = problems
        summary["ok"] = ok

        progress(f"previous-release upgrade: from {ref} to worktree {new_root}")
        progress(
            f"scratch database: {db_name} (two tenants, {summary['customizations']} customizations)"
        )
        progress(
            f"platform migrations: {len(summary['platform_old'])} old + "
            f"{len(summary['platform_new'])} new applied"
        )
        progress(f"entity under test: {summary['entity']}")
        progress(
            f"snapshots: {summary['before']} -> {summary['after']} documents; "
            f"orphaned {len(flow_result['orphaned'])},"
            f" revived {len(flow_result['revived'])}"
        )
        for row in (*flow_result["orphaned"], *flow_result["revived"]):
            progress(
                f"  orphan report: {row['kind']} on {row['target']}: {row.get('reason', 'revived')}"
            )
        if ok:
            progress(f"result: PASS ({len(diffs)} unexpected diff(s): none)")
        else:
            progress("result: FAIL")
            for problem in problems:
                progress(f"  {problem}")
    finally:
        if not keep_export:
            shutil.rmtree(dest, ignore_errors=True)
        else:
            progress(f"export kept at {dest}")
        if keep_db:
            progress(f"scratch database kept: {summary.get('db')} (drop it manually)")
        else:
            drop_ok = await _drop_database(admin_url, summary["db"])
            if not drop_ok:
                raise SystemExit(f"could not drop scratch database {summary['db']}")
    return summary


async def _drop_database(admin_url: str, db_name: str) -> bool:
    import asyncpg

    try:
        admin = await asyncpg.connect(admin_url)
    except Exception:
        return False
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        return True
    except Exception:
        return False
    finally:
        await admin.close()


def check_release_verdict(summary: Mapping[str, Any]) -> int:
    """Exit code for a flow summary (0 when the upgrade verified clean)."""
    return 0 if summary.get("ok") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=".", help="git repository (default: cwd)")
    parser.add_argument(
        "--from-ref", default=None, help="previous release ref (default: newest v* tag)"
    )
    parser.add_argument(
        "--database-url", default=None, help="admin Postgres URL (default: $DATABASE_URL)"
    )
    parser.add_argument(
        "--expected-diff",
        default=None,
        help="JSON file mapping entity keys to expected diff lines (default: "
        "tools/ci/upgrade-expected-diff.json when present, else exact match)",
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help="export the ref here too (default: temp dir only, removed after)",
    )
    parser.add_argument(
        "--keep-export", action="store_true", help="keep the export dir for inspection"
    )
    parser.add_argument(
        "--keep-db", action="store_true", help="keep the scratch database for inspection"
    )
    args = parser.parse_args(argv)
    import os

    repo = Path(args.repo)
    new_root = _toplevel(repo)
    ref = resolve_from_ref(repo, args.from_ref)
    if ref is None:
        print("no previous release to upgrade from")
        return 0
    admin_url = args.database_url or os.environ.get("DATABASE_URL", "")
    if not admin_url:
        raise SystemExit("no database URL: pass --database-url or set DATABASE_URL")
    default_expected = new_root / "tools" / "ci" / "upgrade-expected-diff.json"
    expected_arg = args.expected_diff
    if expected_arg is None and default_expected.exists():
        expected_arg = str(default_expected)
    expected = load_expected_diff(Path(expected_arg) if expected_arg else None)
    old_sha = _short_sha(repo, ref)
    new_sha = _short_sha(repo, "HEAD")
    print(f"previous-release upgrade: from {ref} ({old_sha}) to worktree ({new_sha})")
    if args.out_dir:
        dest = Path(args.out_dir)
        export_ref_to_dir(repo, ref, dest)
        print(f"exported {ref} -> {dest} (kept)")
    import asyncio as _asyncio

    summary = _asyncio.run(
        run_previous_release_upgrade(
            new_root=new_root,
            ref=ref,
            admin_url=admin_url,
            expected=expected,
            keep_export=args.keep_export or args.out_dir is not None,
            keep_db=args.keep_db,
        )
    )
    return check_release_verdict(summary)


if __name__ == "__main__":
    raise SystemExit(main())
