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
    uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py \
        --distribution standard
    uv run --all-packages --all-groups python apps/docs/scripts/generate_api_reference.py \
        --modules webhooks,notifications

``--check`` regenerates into a temporary directory and diffs it against the
committed pages (like ``build:theme --check``); it exits non-zero when the
reference drifted so the ``api-reference`` CI scope fails instead of
publishing a stale reference. The committed pages keep the node-only docs
build (``pnpm --filter @justerp/docs build``) self-contained: generating at
Docusaurus build time would couple it to the Python workspace.

``--distribution`` (a named file under ``distributions/``, default
``standard``) or ``--modules`` (an explicit list) selects which modules
the reference covers; the kernel pages stay the same, and each selected
module with routes gets its own page under ``modules/<name>.md`` (issue
#221, ``ARCHITECTURE.md`` sections 9.11 to 9.14). The docs site builds the
``standard`` reference.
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
        (
            "Every path of the distribution OpenAPI document. "
            "Per-tenant differences — grant-gated operations and custom "
            "fields — are described in the [API guide](../api/index.md); "
            "each optional module's operations also have their own page "
            "(see the [reference index](index.md))."
        ),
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
        (
            "Component schemas of the distribution OpenAPI document. "
            "Tenant documents add per-entity `Create`/`Update` models that carry "
            "the tenant's custom fields — see the [API guide](../api/index.md)."
        ),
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


def render_index_page(spec: dict[str, Any], modules: list[str] | None = None) -> str:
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
        (
            f"Generated from `{title}` (version `{version}`), the static "
            "OpenAPI document the API serves at `GET /openapi.json`. "
            "It describes route shapes only: no tenant data, no custom fields."
        ),
        "",
        (
            f"This reference covers **{len(paths)} paths** "
            f"({operations} operations) and **{len(schemas)} schemas**."
        ),
        "",
        "- [REST endpoints](paths.md) — every path and operation.",
        "- [Schemas](schemas.md) — every component schema.",
        *[
            f"- [{module} module](modules/{module}.md) — its operations."
            for module in modules or []
        ],
        "",
        (
            "Tenant differences (authentication, the filters DSL, pagination, "
            "optimistic locking, errors, bulk, aggregate, rate limits, and the "
            "per-tenant document at `GET /api/v1/openapi.json`) are explained in "
            "the [API guide](../api/index.md)."
        ),
        "",
    ]
    return "\n".join(lines)


def resolve_distribution_modules(distribution: str | None, modules: str | None) -> list[str] | None:
    """Module names for the reference: explicit list, named distribution, or default.

    ``None`` means the default: the ``standard`` distribution when the
    checkout has one, else every installed module. ``--modules`` wins over
    ``--distribution``. Follows ``extends:`` chains like ``erp build``
    (warns and skips entries missing from the checkout instead of
    schema-validating, so the generator stays dependency-free).
    """
    if modules:
        return [item.strip() for item in modules.split(",") if item.strip()]
    name = distribution or "standard"
    distributions_dir = REPO_ROOT / "distributions"
    if not (distributions_dir / f"{name}.yaml").is_file():
        return None
    ordered: list[str] = []
    seen: set[str] = set()
    chain: list[str] = []
    current: str | None = name
    while current is not None:
        if current in chain:
            raise ValueError(f"extends cycle detected: {' -> '.join([*chain, current])}")
        chain.append(current)
        extends, members = _parse_named_distribution(distributions_dir / f"{current}.yaml")
        ordered = members + ordered
        current = extends
    available = (
        {p.name for p in (REPO_ROOT / "modules").iterdir()}
        if (REPO_ROOT / "modules").is_dir()
        else set()
    )
    for module in ordered:
        if module == "core":
            raise ValueError("distributions must not list 'core' (§9.11): it is the kernel")
        if module not in seen:
            seen.add(module)
            if module not in available:
                print(f"warning: distribution lists missing module {module!r}; skipping.")
                continue
    return [module for module in ordered if module in available]


def _parse_named_distribution(path: Path) -> tuple[str | None, list[str]]:
    """Minimal ``(extends, [modules])`` parse of a named distribution file."""
    import re

    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None, []
    extends: str | None = None
    members: list[str] = []
    in_modules = False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        stripped = line.strip()
        if stripped.startswith("extends:"):
            extends = stripped.split(":", 1)[1].strip().strip("'\"")
            in_modules = False
            continue
        if stripped.startswith("modules:"):
            rest = stripped.split(":", 1)[1].strip()
            in_modules = rest != "[]"
            continue
        if in_modules:
            if not (line.startswith((" ", "-")) or stripped.startswith("-")):
                in_modules = False
                continue
            match = re.search(r"name\s*:\s*['\"]?([a-z0-9_]+)['\"]?", stripped)
            if match:
                members.append(match.group(1))
                continue
            match = re.match(r"-\s*['\"]?([a-z0-9_]+)['\"]?\s*$", stripped)
            if match:
                members.append(match.group(1))
    return extends, members


def build_distribution_spec(selected: list[str] | None) -> tuple[dict[str, Any], list[str]]:
    """Distribution document plus the selected modules with routes.

    ``None`` selects every installed module (today's behaviour). Otherwise
    the app is built with only the selected modules' routers, so the
    reference covers exactly the distribution — kernel plus the selected
    modules' stable-prefix mounts (issue #221).
    """
    # Imported here so `--help` stays dependency-free.
    import asyncio

    from erp_api.main import create_app
    from erp_api.module_routers import build_module_router_registrations

    if selected is None:
        spec = create_app().openapi()
        with_routes: list[str] = []
        registrations = asyncio.run(build_module_router_registrations())
        with_routes = sorted({reg.module for reg in registrations})
    else:
        registrations = asyncio.run(build_module_router_registrations())
        kept = [reg for reg in registrations if reg.module in selected]
        spec = create_app(module_routers=kept).openapi()
        with_routes = sorted({reg.module for reg in kept})
    if not isinstance(spec, dict):
        raise TypeError("create_app().openapi() must return a dict")
    return spec, with_routes


def module_operation_paths(spec: dict[str, Any], module: str, prefix: str | None) -> dict[str, Any]:
    """Paths of ``spec`` attributed to ``module`` (first tag wins, path fallback)."""
    default_base = f"/api/v1/m/{module}"
    selected: dict[str, Any] = {}
    paths = spec.get("paths", {})
    if not isinstance(paths, dict):
        return selected
    for path, item in paths.items():
        if not isinstance(item, dict):
            continue
        methods = {m for m in item if m in set(METHOD_ORDER)}
        if not methods:
            continue
        tagged = any(
            isinstance(item[m], dict)
            and isinstance(item[m].get("tags"), list)
            and item[m]["tags"][:1] == [module]
            for m in methods
        )
        under_prefix = prefix is not None and (path == prefix or path.startswith(prefix + "/"))
        under_default = path == default_base or path.startswith(default_base + "/")
        if tagged or under_prefix or under_default:
            selected[path] = {m: item[m] for m in sorted(methods)}
    return selected


def render_module_page(spec: dict[str, Any], module: str, prefix: str | None) -> str | None:
    """Render one module's operations; ``None`` when it has no in-schema paths."""
    paths = module_operation_paths(spec, module, prefix)
    if not paths:
        return None
    lines = [
        "---",
        f'title: "{module} module"',
        "sidebar_position: 4",
        "---",
        "",
        "<!--",
        GENERATED_NOTE,
        "-->",
        "",
        f"# `{module}` module",
        "",
        (
            "Operations of this optional module (`ARCHITECTURE.md` §9.11). "
            "They exist only in distributions that include the module; "
            "excluding it removes these paths and changes nothing else."
        ),
        "",
    ]
    for path in sorted(paths):
        lines += [f"## `{path}`", ""]
        for method in METHOD_ORDER:
            if method in paths[path]:
                lines += _operation_block(path, method, paths[path][method])
    return "\n".join(lines).rstrip() + "\n"


def generate(
    out_dir: Path, *, distribution: str | None = None, modules: str | None = None
) -> dict[str, str]:
    """Build the distribution document and render every reference page."""
    selected = resolve_distribution_modules(distribution, modules)
    spec, with_routes = build_distribution_spec(selected)
    prefixes = _distribution_prefixes(with_routes)
    module_pages: dict[str, str] = {}
    for module in with_routes:
        if selected is not None and module not in selected:
            continue
        page = render_module_page(spec, module, prefixes.get(module))
        if page is not None:
            module_pages[f"modules/{module}.md"] = page
    module_names = sorted(path.rsplit("/", 1)[-1].removesuffix(".md") for path in module_pages)
    return {
        "index.md": render_index_page(spec, module_names),
        "paths.md": render_paths_page(spec),
        "schemas.md": render_schemas_page(spec),
        **module_pages,
    }


def _distribution_prefixes(modules: list[str]) -> dict[str, str]:
    """Declared ``api_prefix`` per module (empty when manifests are absent)."""
    from erp_core.modules.discovery import load_repo_manifests

    directory = REPO_ROOT / "modules"
    if not directory.is_dir():
        return {}
    try:
        manifests = load_repo_manifests(directory)
    except Exception:
        return {}
    return {
        name: str(manifest.api_prefix)
        for name, manifest in manifests.items()
        if name in modules and manifest.api_prefix
    }


def write_pages(pages: dict[str, str], out_dir: Path) -> None:
    """Write rendered pages, creating the output directory if needed."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for filename in sorted(pages):
        target = out_dir / filename
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(pages[filename])


def check(pages: dict[str, str], out_dir: Path) -> list[str]:
    """Diff rendered pages against the committed ones; return drift lines."""
    drift: list[str] = []
    committed = (
        {path.relative_to(out_dir).as_posix() for path in out_dir.rglob("*.md")}
        if out_dir.is_dir()
        else set()
    )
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
    parser.add_argument(
        "--distribution",
        default=None,
        help=(
            "named distribution from distributions/ (default: standard when present,"
            " else every installed module)"
        ),
    )
    parser.add_argument(
        "--modules",
        default=None,
        help="comma-separated module list (overrides --distribution)",
    )
    args = parser.parse_args(argv)
    out_dir: Path = args.out
    # generate() is deterministic (sorted paths and schemas, fixed method
    # order), so comparing the in-memory output against the committed files
    # is exact — no temporary directory round-trip needed.
    try:
        pages = generate(out_dir, distribution=args.distribution, modules=args.modules)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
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
