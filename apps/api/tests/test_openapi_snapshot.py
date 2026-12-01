"""Snapshot freshness test for the committed static OpenAPI document (issue #104).

``apps/api/openapi/openapi.v1.json`` is the canonical tenant-agnostic
contract: this test rebuilds it from the live ``create_app().openapi()``
document and fails when the committed file drifts, so a stale contract can
never be published. Regenerate with::

    uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py

Needs no database: the static document describes route shapes only. The
breaking-change gate itself (snapshot-vs-snapshot across a PR, with the
version-bump rule) lives in ``tools/ci/openapi_diff.py`` and its tests.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "apps" / "api" / "scripts"
SNAPSHOT = REPO_ROOT / "apps" / "api" / "openapi" / "openapi.v1.json"


def _load_dumper() -> ModuleType:
    path = SCRIPTS_DIR / "dump_openapi.py"
    spec = importlib.util.spec_from_file_location("dump_openapi", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["dump_openapi"] = module
    spec.loader.exec_module(module)
    return module


def test_snapshot_is_fresh() -> None:
    """Committed snapshot must match the live document byte for byte."""
    dumper = _load_dumper()
    rendered = dumper.render(dumper.build_spec())
    committed = SNAPSHOT.read_text() if SNAPSHOT.is_file() else ""
    assert committed == rendered, (
        "static OpenAPI snapshot drifted — regenerate with:\n"
        "  uv run --all-packages --all-groups python apps/api/scripts/dump_openapi.py"
    )


def test_snapshot_build_is_deterministic() -> None:
    """Two builds produce identical bytes (sorted keys, fixed indent)."""
    dumper = _load_dumper()
    assert dumper.render(dumper.build_spec()) == dumper.render(dumper.build_spec())


def test_snapshot_carries_a_version_for_the_gate() -> None:
    """``info.version`` is the baseline the version-bump rule compares."""
    spec = json.loads(SNAPSHOT.read_text())
    version = spec.get("info", {}).get("version", "")
    assert isinstance(version, str) and version.strip(), "info.version must be set"
    assert spec.get("paths"), "snapshot has no paths"


def test_snapshot_is_canonically_serialized() -> None:
    """The file itself is sorted-keys + indent-2 so diffs stay minimal."""
    dumper = _load_dumper()
    committed = SNAPSHOT.read_text()
    assert committed == dumper.render(json.loads(committed))
