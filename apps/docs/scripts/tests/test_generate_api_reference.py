"""Drift test for the generated public API reference (issue #89).

The OpenAPI reference under ``apps/docs/public/api-reference/`` is
committed, like the theme build output: this test regenerates it from the
live ``create_app().openapi()`` document and fails when the committed pages
drift, so a stale reference can never be published. Regenerate with::

    uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py

Needs no database: the global static document describes route shapes only.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPTS_DIR = REPO_ROOT / "apps" / "docs" / "scripts"
OUT_DIR = REPO_ROOT / "apps" / "docs" / "public" / "api-reference"


def _load_generator() -> ModuleType:
    """Load the generator script by path (no install needed)."""
    path = SCRIPTS_DIR / "generate_api_reference.py"
    spec = importlib.util.spec_from_file_location("generate_api_reference", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["generate_api_reference"] = module
    spec.loader.exec_module(module)
    return module


def test_generated_reference_is_fresh() -> None:
    """Committed pages must match the generator output byte for byte."""
    generator = _load_generator()
    pages = generator.generate(OUT_DIR)
    drift = generator.check(pages, OUT_DIR)
    assert not drift, (
        "public API reference drifted — regenerate with:\n"
        "  uv run --all-packages --all-groups"
        " python apps/docs/scripts/generate_api_reference.py\n" + "\n".join(drift)
    )


def test_generator_is_deterministic() -> None:
    """Two runs produce identical bytes (sorted paths, schemas, methods)."""
    generator = _load_generator()
    first = generator.generate(OUT_DIR)
    second = generator.generate(OUT_DIR)
    assert first == second


def test_reference_covers_every_path() -> None:
    """The paths page lists every path of the live OpenAPI document."""
    from erp_api.main import create_app

    generator = _load_generator()
    spec = create_app().openapi()
    assert isinstance(spec, dict)
    rendered = generator.render_paths_page(spec)
    paths = spec.get("paths", {})
    assert isinstance(paths, dict)
    assert paths, "global OpenAPI document has no paths"
    for path in paths:
        assert f"`{path}`" in rendered, f"path {path} missing from the reference"


def test_nullable_and_composed_types_are_not_flattened_to_object() -> None:
    """``X | None`` is ``anyOf`` in OpenAPI; it must read ``X | null``, not ``object``."""
    generator = _load_generator()
    nullable_bool = {"anyOf": [{"type": "boolean"}, {"type": "null"}], "title": "Singleton"}
    assert generator._schema_type(nullable_bool) == "boolean | null"
    ref = {"allOf": [{"$ref": "#/components/schemas/NavigationEntry"}]}
    assert generator._schema_type(ref) == "NavigationEntry"
    union = {"anyOf": [{"type": "string"}, {"type": "integer"}, {"type": "string"}]}
    assert generator._schema_type(union) == "string | integer"
    assert generator._schema_type({"type": "object"}) == "object"


def test_union_types_are_escaped_inside_table_cells() -> None:
    """An unescaped ``|`` would split the cell and shift every column after it."""
    generator = _load_generator()
    assert generator._cell("string | null") == "string \\| null"
    pages = generator.generate(OUT_DIR)
    for name, text in pages.items():
        for line in str(text).splitlines():
            if line.startswith("| `") and "`" in line:
                # A property or parameter row has a fixed number of unescaped separators.
                unescaped = line.replace("\\|", "").count("|")
                assert unescaped in (3, 5), f"{name}: {line}"
