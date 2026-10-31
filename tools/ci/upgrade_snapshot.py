"""Snapshot compiled metadata before/after an upgrade (issue #42).

Standard library plus what the repo already uses (``erp_core`` when a
database URL is present). Pure functions are unit tested without a DB;
the DB helpers compile every entity for every tenant through the real
``get_compiled_entity`` path, so ``erp metadata compile --check`` and
this tool share the definition of "compiles".

Canonical form strips volatile fields (timestamps, ids, ETags) so two
snapshots differ only when the compiled document differs. Failure output
is a readable unified diff per ``(tenant, entity)`` plus an explicit,
reviewable expected-diff list.
"""

from __future__ import annotations

import argparse
import difflib
import inspect
import json
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

__all__ = [
    "VOLATILE_KEYS",
    "canonicalize",
    "diff_snapshots",
    "expected_diff_allows",
    "load_snapshot",
    "save_snapshot",
    "snapshot_to_canonical",
]

#: Keys that never count as a metadata change (timestamps, ids, etags).
VOLATILE_KEYS = frozenset(
    {
        "id",
        "created_at",
        "updated_at",
        "applied_at",
        "orphaned_at",
        "metadata_version",
        "etag",
        "version",
    }
)


def canonicalize(document: Any) -> Any:
    """Strip volatile keys recursively and sort mappings for stable JSON."""
    if isinstance(document, Mapping):
        return {
            key: canonicalize(value)
            for key, value in sorted(document.items())
            if key not in VOLATILE_KEYS
        }
    if isinstance(document, list):
        return [canonicalize(item) for item in document]
    return document


def snapshot_to_canonical(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Canonicalize one compiled document mapping."""
    canonical = canonicalize(dict(raw))
    assert isinstance(canonical, dict)
    return canonical


def save_snapshot(snapshot: Mapping[str, Any], path: Path) -> None:
    """Write ``{(tenant, entity): document}`` as sorted canonical JSON."""
    canonical = {key: canonicalize(value) for key, value in sorted(snapshot.items())}
    path.write_text(json.dumps(canonical, indent=2, sort_keys=True) + "\n")


def load_snapshot(path: Path) -> dict[str, Any]:
    """Read a snapshot file written by :func:`save_snapshot`."""
    data = json.loads(path.read_text())
    assert isinstance(data, dict)
    return data


def _pretty(document: Any) -> list[str]:
    return json.dumps(canonicalize(document), indent=2, sort_keys=True).splitlines()


def diff_snapshots(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, list[str]]:
    """Return ``{key: unified-diff-lines}`` for every changed/added/removed key."""
    diffs: dict[str, list[str]] = {}
    for key in sorted(set(before) | set(after)):
        if key not in before:
            diffs[key] = [f"+ added {key}"]
            diffs[key] += [f"+ {line}" for line in _pretty(after[key])]
        elif key not in after:
            diffs[key] = [f"- removed {key}"]
        elif canonicalize(before[key]) != canonicalize(after[key]):
            diffs[key] = list(
                difflib.unified_diff(
                    _pretty(before[key]),
                    _pretty(after[key]),
                    fromfile=f"before/{key}",
                    tofile=f"after/{key}",
                    lineterm="",
                )
            )
    return diffs


def expected_diff_allows(
    diffs: Mapping[str, Sequence[str]], expected: Sequence[str]
) -> tuple[bool, list[str]]:
    """Check the changed keys are exactly the reviewable ``expected`` list.

    Returns ``(ok, problems)`` where problems names unexpected keys and
    missing expected keys. Callers print the per-key unified diffs from
    :func:`diff_snapshots` so failures are readable without re-running.
    """
    changed = set(diffs)
    wanted = set(expected)
    problems: list[str] = []
    for key in sorted(changed - wanted):
        problems.append(f"unexpected change: {key}")
    for key in sorted(wanted - changed):
        problems.append(f"expected change missing: {key}")
    return (not problems, problems)


def _entity_of_key(key: str) -> str:
    """Snapshot keys are ``"<tenant>:<entity>"``; the gate works per entity."""
    return key.split(":", 1)[1] if ":" in key else key


def _diff_body(lines: Sequence[str]) -> list[str]:
    """Unified-diff body without the ``---``/``+++`` file headers.

    The headers carry the snapshot key (tenant id), which is random per
    run, so expected-diff files list bodies only and stay portable. The
    ``@@`` hunk headers and every ``-``/``+``/`` `` line still compare
    exactly.
    """
    body = list(lines)
    if len(body) >= 2 and body[0].startswith("--- ") and body[1].startswith("+++ "):
        body = body[2:]
    return body


def check_release_diff(
    diffs: Mapping[str, Sequence[str]],
    expected: Mapping[str, Sequence[str]] | None = None,
    orphan_entities: Sequence[str] | set[str] = (),
) -> tuple[bool, list[str]]:
    """Gate a previous-release upgrade on its snapshot diffs.

    A changed key passes when its entity is in ``orphan_entities`` (the
    orphan report lists the change) or when ``expected`` maps its entity
    to exactly these diff lines (file headers excluded, so one entry
    covers every tenant). Every expected entity must appear in the
    diffs. Absent/empty ``expected`` with no orphans means exact match.
    """
    wanted: dict[str, list[str]] = {}
    for entity, lines in (expected or {}).items():
        wanted[entity] = _diff_body(lines)
    orphans = set(orphan_entities)
    problems: list[str] = []
    seen: set[str] = set()
    for key in sorted(diffs):
        entity = _entity_of_key(key)
        seen.add(entity)
        if entity in orphans:
            continue
        want = wanted.get(entity)
        if want is None:
            problems.append(f"unexpected change: {key}")
        elif _diff_body(diffs[key]) != want:
            problems.append(f"changed lines differ: {key}")
    for entity in sorted(wanted):
        if entity not in seen:
            problems.append(f"expected change missing: {entity}")
    return (not problems, problems)


async def snapshot_database(
    database_url: str,
    compile_fn: Callable[[Any, str, str], Any] | None = None,
) -> dict[str, Any]:
    """Compile every entity for every tenant on a real database.

    The default path uses ``erp_core`` (engine transactions +
    ``get_compiled_entity``); tests inject a sync ``compile_fn`` while the
    previous-release flow injects an async one (both are awaited).
    Returns ``{"<tenant>:<entity>": document-dict}`` in canonical form.
    """
    import asyncpg  # repo dependency, not stdlib-only
    from erp_core.db import engine_transaction_for
    from erp_core.metadata.compiler import get_compiled_entity

    snapshot: dict[str, Any] = {}
    conn = await asyncpg.connect(database_url)
    try:
        tenants = [row["id"] for row in await conn.fetch("select id from core.tenant")]
        entities = [
            row["key"] for row in await conn.fetch("select key from meta.entity where is_active")
        ]
    finally:
        await conn.close()
    for tenant_id in tenants:
        # A user in the tenant is needed for the engine transaction; pick
        # any member (upgrade tenants always have one).
        probe = await asyncpg.connect(database_url)
        try:
            user_row = await probe.fetchrow(
                "select user_id from core.user_role where tenant_id = $1 limit 1", tenant_id
            )
        finally:
            await probe.close()
        if user_row is None:
            continue
        user_id = user_row["user_id"]
        for entity_key in entities:
            if compile_fn is not None:
                document = compile_fn(str(tenant_id), str(user_id), entity_key)
                if inspect.isawaitable(document):
                    document = await document
            else:
                async with engine_transaction_for(
                    user_id=str(user_id), tenant_id=str(tenant_id)
                ) as tx:
                    document, _etag = await get_compiled_entity(
                        tx, tenant_id=tenant_id, entity_key=entity_key
                    )
                    document = (
                        document.model_dump() if hasattr(document, "model_dump") else dict(document)
                    )
            snapshot[f"{tenant_id}:{entity_key}"] = snapshot_to_canonical(document)
    return snapshot


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-url", default="", help="Postgres URL (else $DATABASE_URL)")
    parser.add_argument("--out", required=True, help="Write canonical snapshot JSON here")
    args = parser.parse_args(argv)
    import os

    url = args.database_url or os.environ.get("DATABASE_URL", "")
    if not url:
        raise SystemExit("no database URL: pass --database-url or set DATABASE_URL")
    import asyncio as _asyncio

    snapshot = _asyncio.run(snapshot_database(url))
    save_snapshot(snapshot, Path(args.out))
    print(f"snapshot: {len(snapshot)} (tenant, entity) documents -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
