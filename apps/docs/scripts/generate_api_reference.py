"""Render the platform OpenAPI document to Markdown reference pages.

The public API reference is generated, never copied by hand
(``skills/DOCS.md`` rule 2): this script reads the global static document
(``GET /openapi.json`` — the same object the API serves, without
tenant-specific custom fields) via :func:`erp_api.main.create_app` and
writes deterministic Markdown under
``apps/docs/public/api-reference/``.

Usage::

    uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py
    uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py --check

``--check`` regenerates into a temporary directory and diffs it against the
committed pages (like ``build:theme --check``); it exits non-zero when the
reference drifted so the ``api-reference`` CI scope fails instead of
publishing a stale reference. The committed pages keep the node-only docs
build (``pnpm --filter @justerp/docs build``) self-contained: generating at
Docusaurus build time would couple it to the Python workspace.
"""

from __future__ import annotations

import argparse
import difflib
import sys
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPTS_DIR.parents[2]
OUT_DIR = REPO_ROOT / "apps" / "docs" / "public" / "api-reference"

GENERATED_NOTE = (
    "GENERATED — do not edit by hand. Regenerate with:\n"
    "`uv run --all-packages --all-groups"
    " python apps/docs/scripts/generate_api_reference.py`"
)

METHOD_ORDER = ["get", "post", "put", "patch", "delete", "head", "options"]


def _schema_type(schema: dict[str, Any]) -> str:
    """Short type label for an OpenAPI schema object."""
    if "$ref" in schema:
        return str(schema["$ref"].split("/")[-1])
    if schema.get("type") == "array":
        items = schema.get("items", {})
        inner = _schema_type(items) if isinstance(items, dict) else "?"
        return f"array[{inner}]"
    if "enum" in schema and isinstance(schema["enum"], list):
        return " | ".join(repr(v) for v in schema["enum"])
    for combinator in ("anyOf", "oneOf", "allOf"):
        members = schema.get(combinator)
        if isinstance(members, list) and members:
            # ``X | None`` is ``anyOf`` with a null member; flattening it would read "object".
            labels = [_schema_type(m) for m in members if isinstance(m, dict)]
            return " | ".join(dict.fromkeys(labels))
    type_name = str(schema.get("type", "object"))
    if schema.get("format"):
        type_name += f" ({schema['format']})"
    return type_name


def _cell(text: str) -> str:
    """Escape ``|`` so a union type stays inside one Markdown table cell."""
    return text.replace("|", "\\|")


def _operation_block(path: str, method: str, operation: dict[str, Any]) -> list[str]:
    """Render one ``METHOD path`` operation as Markdown lines."""
    lines = [f"### `{method.upper()} {path}`", ""]
    summary = operation.get("summary")
    if summary:
        lines += [str(summary), ""]
    operation_id = operation.get("operationId")
    if operation_id:
        lines += [f"Operation ID: `{operation_id}`", ""]
    tags = operation.get("tags")
    if tags:
        lines += ["Tags: " + ", ".join(f"`{t}`" for t in tags), ""]
    parameters = operation.get("parameters", [])
    if parameters:
        lines += ["| Parameter | In | Required | Type |", "| --- | --- | --- | --- |"]
        for param in parameters:
            schema = param.get("schema", {})
            lines.append(
                f"| `{param.get('name')}` | {param.get('in')}"
                f" | {'yes' if param.get('required') else 'no'}"
                f" | `{_cell(_schema_type(schema))}` |"
            )
        lines += [""]
    request_body = operation.get("requestBody")
    if isinstance(request_body, dict):
        content = request_body.get("content", {})
        json_body = content.get("application/json", {})
        schema = json_body.get("schema", {})
        if schema:
            lines += [f"Request body: `{_schema_type(schema)}`", ""]
    responses = operation.get("responses", {})
    if responses:
        lines += ["| Status | Description |", "| --- | --- |"]
        for status in sorted(responses, key=str):
            description = responses[status].get("description", "")
            lines += [f"| `{status}` | {description} |"]
        lines += [""]
    return lines


def render_paths_page(spec: dict[str, Any]) -> str:
    """Render every path and operation of the OpenAPI document."""
    lines = [
        "---",
        'title: "REST endpoints"',
        "sidebar_position: 2",
        "---",
        "",
        "<!--",
        GENERATED_NOTE,
        "-->",
        "",
        "# REST endpoints",
        "",
        "Every path of the global OpenAPI document (`GET /openapi.json`). "
        "Per-tenant differences — grant-gated operations, custom fields, "
        "module routes — are described in the [API guide](../api/index.md).",
        "",
        f"OpenAPI version: `{spec.get('openapi')}`.",
        "",
    ]
    paths = spec.get("paths", {})
    for path in sorted(paths):
        item = paths[path]
        if not isinstance(item, dict):
            continue
        lines += [f"## `{path}`", ""]
        for method in METHOD_ORDER:
            operation = item.get(method)
            if isinstance(operation, dict):
                lines += _operation_block(path, method, operation)
    return "\n".join(lines).rstrip() + "\n"


def render_schemas_page(spec: dict[str, Any]) -> str:
    """Render the ``components/schemas`` index of the OpenAPI document."""
    schemas = spec.get("components", {}).get("schemas", {})
    lines = [
        "---",
        'title: "Schemas"',
        "sidebar_position: 3",
        "---",
        "",
        "<!--",
        GENERATED_NOTE,
        "-->",
        "",
        "# Schemas",
        "",
        "Component schemas of the global OpenAPI document (`GET /openapi.json`). "
        "Tenant documents add per-entity `Create`/`Update` models that carry "
        "the tenant's custom fields — see the [API guide](../api/index.md).",
        "",
    ]
    for name in sorted(schemas):
        schema = schemas[name]
        if not isinstance(schema, dict):
            continue
        lines += [f"## `{name}`", ""]
        lines += [f"Type: `{_schema_type(schema)}`", ""]
        required = schema.get("required", [])
        if required:
            lines += ["Required: " + ", ".join(f"`{r}`" for r in required), ""]
        properties = schema.get("properties", {})
        if isinstance(properties, dict) and properties:
            lines += ["| Property | Type |", "| --- | --- |"]
            for prop in sorted(properties):
                prop_schema = properties[prop]
                lines.append(f"| `{prop}` | `{_cell(_schema_type(prop_schema))}` |")
            lines += [""]
    return "\n".join(lines).rstrip() + "\n"


def render_index_page(spec: dict[str, Any]) -> str:
    """Render the reference landing page with counts and links."""
    paths = spec.get("paths", {})
    operations = sum(
        1
        for item in paths.values()
        if isinstance(item, dict)
        for method in item
        if method in set(METHOD_ORDER)
    )
    schemas = spec.get("components", {}).get("schemas", {})
    title = spec.get("info", {}).get("title", "JustERP API")
    version = spec.get("info", {}).get("version", "")
    lines = [
        "---",
        'title: "API reference"',
        "sidebar_position: 1",
        "---",
        "",
        "<!--",
        GENERATED_NOTE,
        "-->",
        "",
        "# API reference",
        "",
        f"Generated from `{title}` (version `{version}`), the global static "
        "OpenAPI document the API serves at `GET /openapi.json`. "
        "It describes route shapes only: no tenant data, no custom fields.",
        "",
        f"This reference covers **{len(paths)} paths** "
        f"({operations} operations) and **{len(schemas)} schemas**.",
        "",
        "- [REST endpoints](paths.md) — every path and operation.",
        "- [Schemas](schemas.md) — every component schema.",
        "",
        "Tenant differences (authentication, the filters DSL, pagination, "
        "optimistic locking, errors, bulk, aggregate, rate limits, and the "
        "per-tenant document at `GET /api/v1/openapi.json`) are explained in "
        "the [API guide](../api/index.md).",
        "",
    ]
    return "\n".join(lines)


def generate(out_dir: Path) -> dict[str, str]:
    """Build the OpenAPI document and render every reference page."""
    # Imported here so `--help` stays dependency-free.
    from erp_api.main import create_app

    spec = create_app().openapi()
    if not isinstance(spec, dict):
        raise TypeError("create_app().openapi() must return a dict")
    return {
        "index.md": render_index_page(spec),
        "paths.md": render_paths_page(spec),
        "schemas.md": render_schemas_page(spec),
    }


def write_pages(pages: dict[str, str], out_dir: Path) -> None:
    """Write rendered pages, creating the output directory if needed."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for filename in sorted(pages):
        (out_dir / filename).write_text(pages[filename])


def check(pages: dict[str, str], out_dir: Path) -> list[str]:
    """Diff rendered pages against the committed ones; return drift lines."""
    drift: list[str] = []
    committed = {path.name for path in out_dir.glob("*.md")} if out_dir.is_dir() else set()
    for filename in sorted(set(pages) | committed):
        expected = pages.get(filename)
        actual_path = out_dir / filename
        actual = actual_path.read_text() if actual_path.is_file() else None
        if expected is None:
            drift.append(f"extra committed file not produced by the generator: {filename}")
        elif actual != expected:
            diff = "".join(
                difflib.unified_diff(
                    (actual or "").splitlines(keepends=True),
                    expected.splitlines(keepends=True),
                    fromfile=f"committed/{filename}",
                    tofile=f"generated/{filename}",
                )
            )
            drift.append(f"drift in {filename}:\n{diff}")
    return drift


def main(argv: list[str] | None = None) -> int:
    """Regenerate the reference, or verify it with ``--check``."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the committed pages match the generator instead of writing them",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=OUT_DIR,
        help="output directory (default: apps/docs/public/api-reference)",
    )
    args = parser.parse_args(argv)
    out_dir: Path = args.out
    # generate() is deterministic (sorted paths and schemas, fixed method
    # order), so comparing the in-memory output against the committed files
    # is exact — no temporary directory round-trip needed.
    pages = generate(out_dir)
    if args.check:
        drift = check(pages, out_dir)
        if drift:
            print("API reference drifted. Regenerate with:", file=sys.stderr)
            print(
                "  uv run --all-packages --all-groups"
                " python apps/docs/scripts/generate_api_reference.py",
                file=sys.stderr,
            )
            for entry in drift:
                print(entry, file=sys.stderr)
            return 1
        print(f"API reference is fresh ({len(pages)} pages).")
        return 0
    write_pages(pages, out_dir)
    print(f"wrote {len(pages)} pages to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
