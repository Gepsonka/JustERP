"""Dump the canonical static OpenAPI snapshot (issue #104, slice 1).

The snapshot at ``apps/api/openapi/openapi.v1.json`` is the committed,
tenant-agnostic contract: ``create_app().openapi()`` serialized with
deterministic ordering (sorted keys, fixed indent). The UI-to-API contract
test and the API reference both read it; the breaking-change gate diffs it.

Usage::

    uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py
    uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py --check

``--check`` exits non-zero when the live document differs from the snapshot
(so the ``openapi-contract`` CI scope fails instead of publishing a stale
contract). Regenerating is a one-command step by design: the snapshot
changes whenever any ticket adds routes.
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parents[2]
SNAPSHOT = REPO_ROOT / "apps" / "api" / "openapi" / "openapi.v1.json"


def build_spec() -> dict[str, object]:
    """Build the live static document via the app factory (no database)."""
    from erp_api.main import create_app

    spec = create_app().openapi()
    if not isinstance(spec, dict):
        raise TypeError("create_app().openapi() must return a dict")
    return spec


def render(spec: dict[str, object]) -> str:
    """Deterministic serialization: sorted keys, fixed indent, trailing newline."""
    return json.dumps(spec, sort_keys=True, indent=2, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the snapshot matches the live document instead of writing it",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=SNAPSHOT,
        help="snapshot path (default: apps/api/openapi/openapi.v1.json)",
    )
    args = parser.parse_args(argv)
    rendered = render(build_spec())
    if args.check:
        committed = args.out.read_text() if args.out.is_file() else ""
        if committed != rendered:
            diff = "".join(
                difflib.unified_diff(
                    committed.splitlines(keepends=True),
                    rendered.splitlines(keepends=True),
                    fromfile=f"committed/{args.out.name}",
                    tofile="live/openapi.v1.json",
                )
            )
            print("OpenAPI snapshot drifted. Regenerate with:", file=sys.stderr)
            print(
                "  uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py",
                file=sys.stderr,
            )
            print(diff, file=sys.stderr)
            return 1
        print(f"OpenAPI snapshot is fresh ({len(rendered)} bytes).")
        return 0
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(rendered)
    print(f"wrote snapshot to {args.out} ({len(rendered)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
