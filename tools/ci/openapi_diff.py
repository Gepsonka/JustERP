r"""OpenAPI breaking-change classifier (issue #104, slice 1).

Compares two static OpenAPI documents (the committed snapshot at two refs,
or the snapshot against the live document) and classifies every difference
as breaking or non-breaking. The ``openapi-contract`` CI scope runs it on
the snapshot diff of a PR: a breaking change fails the check unless the API
version in the document's ``info.version`` increased.

Breaking (clients written against the old document may fail):

* removed path or removed method on a path;
* removed schema, or removed property (renames surface as remove + add);
* a property that became required (newly listed in ``required``);
* a property type change (``type``/``format``/``$ref``/combinator shape,
  ignoring documentation-only members);
* a removed enum value;
* a removed response status;
* a new required parameter, a removed parameter, or a parameter that became
  required;
* a request body that became required.

Non-breaking: added paths/methods/schemas/properties, added optional
parameters or response statuses, added enum values, a property that became
optional, description/summary/title/example/default changes, and the version
bump itself.

Usage::

    python3 tools/ci/openapi_diff.py --base base.json --head head.json
    python3 tools/ci/openapi_diff.py --base base.json --head head.json \\
        --require-version-bump-on-breaking
    python3 tools/ci/openapi_diff.py --base base.json --head head.json --format json
    python3 tools/ci/openapi_diff.py --base kernel-base.json --head kernel.json \
        --target kernel --require-version-bump-on-breaking

``--target`` (issue #221) labels which contract the gate compares
(``kernel``, ``module:<name>`` or ``merged``); the classifier itself is
target-agnostic. CI runs the gate once per target, so a breaking change
in a module bumps that module's version (and changelog section), never
the kernel's.

Exit codes: ``0`` when there is nothing breaking, or when breaking changes
ride with a version increase under ``--require-version-bump-on-breaking``;
``1`` when breaking changes are present (and, under the flag, the version
did not increase); ``2`` on usage errors. Standard library only, so it runs
before any dependency is installed.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Change:
    """One classified difference between two documents."""

    breaking: bool
    kind: str
    message: str


@dataclass
class DiffResult:
    """Breaking and non-breaking changes between two OpenAPI documents."""

    breaking: list[Change] = field(default_factory=list)
    non_breaking: list[Change] = field(default_factory=list)
    base_version: str = ""
    head_version: str = ""
    version_increased: bool = False


_METHODS = ("get", "post", "put", "patch", "delete", "head", "options", "trace")

#: Schema members that never affect validation; differing only here is not a change at all.
_DOC_ONLY = frozenset(
    {"description", "summary", "title", "examples", "example", "default", "deprecated"}
)


def _strip_doc(node: Any) -> Any:
    """Remove documentation-only members so cosmetic edits are silent."""
    if isinstance(node, dict):
        return {k: _strip_doc(v) for k, v in node.items() if k not in _DOC_ONLY}
    if isinstance(node, list):
        return [_strip_doc(v) for v in node]
    return node


def _parse_version(value: object) -> tuple[Any, ...]:
    """Coarse version key: numeric runs compare numerically, rest as text."""
    parts: list[Any] = []
    for chunk in str(value).replace("-", ".").split("."):
        parts.append(int(chunk) if chunk.isdigit() else chunk)
    return tuple(parts)


def _versions_increased(base: str, head: str) -> bool:
    return base != head and _parse_version(head) > _parse_version(base)


def _diff_schemas(base: dict[str, Any], head: dict[str, Any], result: DiffResult) -> None:
    for name in sorted(set(base) | set(head)):
        if name not in base:
            result.non_breaking.append(Change(False, "schema_added", f"schema added: {name}"))
            continue
        if name not in head:
            result.breaking.append(Change(True, "schema_removed", f"schema removed: {name}"))
            continue
        _diff_schema(name, base[name], head[name], result)


def _diff_schema(name: str, base: Any, head: Any, result: DiffResult) -> None:
    if not isinstance(base, dict) or not isinstance(head, dict):
        if _strip_doc(base) != _strip_doc(head):
            result.breaking.append(Change(True, "schema_changed", f"schema changed shape: {name}"))
        return
    base_props = base.get("properties", {})
    head_props = head.get("properties", {})
    if not isinstance(base_props, dict):
        base_props = {}
    if not isinstance(head_props, dict):
        head_props = {}
    for prop in sorted(set(base_props) | set(head_props)):
        if prop not in base_props:
            head_required = head.get("required", [])
            if isinstance(head_required, list) and prop in head_required:
                result.breaking.append(
                    Change(
                        True,
                        "field_became_required",
                        f"schema {name}: new required field {prop!r}",
                    )
                )
            else:
                result.non_breaking.append(
                    Change(
                        False,
                        "field_added",
                        f"schema {name}: optional field added {prop!r}",
                    )
                )
            continue
        if prop not in head_props:
            result.breaking.append(
                Change(True, "field_removed", f"schema {name}: field removed {prop!r}")
            )
            continue
        _diff_property(name, prop, base_props[prop], head_props[prop], result)
    base_required = base.get("required", [])
    head_required = head.get("required", [])
    if isinstance(base_required, list) and isinstance(head_required, list):
        for prop in sorted(set(head_required) - set(base_required)):
            if prop in base_props and prop in head_props:
                result.breaking.append(
                    Change(
                        True,
                        "field_became_required",
                        f"schema {name}: field became required {prop!r}",
                    )
                )
        for prop in sorted(set(base_required) - set(head_required)):
            result.non_breaking.append(
                Change(
                    False,
                    "field_became_optional",
                    f"schema {name}: field became optional {prop!r}",
                )
            )


def _diff_property(schema: str, prop: str, base: Any, head: Any, result: DiffResult) -> None:
    where = f"schema {schema}: field {prop!r}"
    if not isinstance(base, dict) or not isinstance(head, dict):
        if _strip_doc(base) != _strip_doc(head):
            result.breaking.append(Change(True, "type_changed", f"{where} changed shape"))
        return
    base_enum = base.get("enum")
    head_enum = head.get("enum")
    if isinstance(base_enum, list) and isinstance(head_enum, list):
        for value in base_enum:
            if value not in head_enum:
                result.breaking.append(
                    Change(
                        True,
                        "enum_value_removed",
                        f"{where}: enum value removed {value!r}",
                    )
                )
        for value in head_enum:
            if value not in base_enum:
                result.non_breaking.append(
                    Change(
                        False,
                        "enum_value_added",
                        f"{where}: enum value added {value!r}",
                    )
                )
    elif ("enum" in base) != ("enum" in head):
        result.breaking.append(Change(True, "type_changed", f"{where} enum constraint changed"))
    rest_base = {k: v for k, v in base.items() if k not in ("enum", *_DOC_ONLY)}
    rest_head = {k: v for k, v in head.items() if k not in ("enum", *_DOC_ONLY)}
    if _strip_doc(rest_base) != _strip_doc(rest_head):
        result.breaking.append(Change(True, "type_changed", f"{where} type changed"))


def _operation_params(operation: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    params: dict[tuple[str, str], dict[str, Any]] = {}
    raw = operation.get("parameters", [])
    if isinstance(raw, list):
        for param in raw:
            if isinstance(param, dict) and "name" in param:
                params[(str(param.get("in", "query")), str(param["name"]))] = param
    return params


def _diff_parameters(
    location: str,
    base: dict[tuple[str, str], dict[str, Any]],
    head: dict[tuple[str, str], dict[str, Any]],
    result: DiffResult,
) -> None:
    all_keys: list[tuple[str, str]] = sorted(set(base) | set(head))
    for key in all_keys:
        where, name = key
        if key not in base:
            if head[key].get("required") is True:
                result.breaking.append(
                    Change(
                        True,
                        "required_parameter_added",
                        f"{location}: new required {where} parameter {name!r}",
                    )
                )
            else:
                result.non_breaking.append(
                    Change(
                        False,
                        "parameter_added",
                        f"{location}: optional {where} parameter added {name!r}",
                    )
                )
            continue
        if key not in head:
            result.breaking.append(
                Change(
                    True,
                    "parameter_removed",
                    f"{location}: {where} parameter removed {name!r}",
                )
            )
            continue
        was_required = base[key].get("required") is True
        now_required = head[key].get("required") is True
        if not was_required and now_required:
            result.breaking.append(
                Change(
                    True,
                    "parameter_became_required",
                    f"{location}: {where} parameter became required {name!r}",
                )
            )
        elif was_required and not now_required:
            result.non_breaking.append(
                Change(
                    False,
                    "parameter_became_optional",
                    f"{location}: {where} parameter became optional {name!r}",
                )
            )


def _diff_operation(
    location: str, base: dict[str, Any], head: dict[str, Any], result: DiffResult
) -> None:
    _diff_parameters(location, _operation_params(base), _operation_params(head), result)
    base_body = base.get("requestBody")
    head_body = head.get("requestBody")
    if isinstance(base_body, dict) and isinstance(head_body, dict):
        if not base_body.get("required", False) and head_body.get("required", False):
            result.breaking.append(
                Change(True, "request_body_became_required", f"{location}: body became required")
            )
        elif base_body.get("required", False) and not head_body.get("required", False):
            result.non_breaking.append(
                Change(
                    False,
                    "request_body_became_optional",
                    f"{location}: body became optional",
                )
            )
    elif (base_body is None) != (head_body is None):
        if head_body is not None:
            if isinstance(head_body, dict) and head_body.get("required", False):
                result.breaking.append(
                    Change(
                        True,
                        "request_body_became_required",
                        f"{location}: required body added",
                    )
                )
            else:
                result.non_breaking.append(
                    Change(False, "request_body_added", f"{location}: request body documented")
                )
        else:
            result.breaking.append(
                Change(True, "request_body_removed", f"{location}: request body removed")
            )
    base_responses = base.get("responses", {})
    head_responses = head.get("responses", {})
    if not isinstance(base_responses, dict):
        base_responses = {}
    if not isinstance(head_responses, dict):
        head_responses = {}
    for status in sorted(set(base_responses) | set(head_responses)):
        if status not in head_responses:
            result.breaking.append(
                Change(
                    True,
                    "response_removed",
                    f"{location}: response status removed {status!r}",
                )
            )
        elif status not in base_responses:
            result.non_breaking.append(
                Change(
                    False,
                    "response_added",
                    f"{location}: response status added {status!r}",
                )
            )


def _diff_paths(base: dict[str, Any], head: dict[str, Any], result: DiffResult) -> None:
    for path in sorted(set(base) | set(head)):
        if path not in base:
            result.non_breaking.append(Change(False, "path_added", f"path added: {path}"))
            continue
        if path not in head:
            removed = sorted(
                m for m in _METHODS if isinstance(base[path], dict) and m in base[path]
            )
            suffix = f" ({', '.join(removed)})" if removed else ""
            result.breaking.append(Change(True, "path_removed", f"path removed: {path}{suffix}"))
            continue
        base_item = base[path] if isinstance(base[path], dict) else {}
        head_item = head[path] if isinstance(head[path], dict) else {}
        for method in sorted(set(base_item) & set(_METHODS) | set(head_item) & set(_METHODS)):
            if method not in base_item:
                result.non_breaking.append(
                    Change(
                        False,
                        "method_added",
                        f"operation added: {method.upper()} {path}",
                    )
                )
            elif method not in head_item:
                result.breaking.append(
                    Change(
                        True,
                        "method_removed",
                        f"operation removed: {method.upper()} {path}",
                    )
                )
            elif isinstance(base_item[method], dict) and isinstance(head_item[method], dict):
                _diff_operation(
                    f"{method.upper()} {path}", base_item[method], head_item[method], result
                )


def diff_documents(base: dict[str, Any], head: dict[str, Any]) -> DiffResult:
    """Classify every difference between two OpenAPI documents."""
    result = DiffResult()
    base_info = base.get("info", {})
    head_info = head.get("info", {})
    result.base_version = str(base_info.get("version", "")) if isinstance(base_info, dict) else ""
    result.head_version = str(head_info.get("version", "")) if isinstance(head_info, dict) else ""
    result.version_increased = _versions_increased(result.base_version, result.head_version)
    base_paths = base.get("paths", {})
    head_paths = head.get("paths", {})
    _diff_paths(
        base_paths if isinstance(base_paths, dict) else {},
        head_paths if isinstance(head_paths, dict) else {},
        result,
    )
    base_schemas = (
        base.get("components", {}).get("schemas", {})
        if isinstance(base.get("components", {}), dict)
        else {}
    )
    head_schemas = (
        head.get("components", {}).get("schemas", {})
        if isinstance(head.get("components", {}), dict)
        else {}
    )
    _diff_schemas(
        base_schemas if isinstance(base_schemas, dict) else {},
        head_schemas if isinstance(head_schemas, dict) else {},
        result,
    )
    return result


def format_text(result: DiffResult) -> str:
    """Render a diff result as plain text."""
    lines = [
        f"base version: {result.base_version or '(missing)'}",
        f"head version: {result.head_version or '(missing)'}",
        f"version increased: {'yes' if result.version_increased else 'no'}",
        f"breaking: {len(result.breaking)}",
    ]
    for change in result.breaking:
        lines.append(f"  BREAKING [{change.kind}] {change.message}")
    lines.append(f"non-breaking: {len(result.non_breaking)}")
    for change in result.non_breaking:
        lines.append(f"  ok [{change.kind}] {change.message}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    """Diff two OpenAPI documents; return the exit code."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True, help="base OpenAPI JSON document")
    parser.add_argument("--head", type=Path, required=True, help="head OpenAPI JSON document")
    parser.add_argument(
        "--require-version-bump-on-breaking",
        action="store_true",
        help="exit 1 when breaking changes ride without an info.version increase",
    )
    parser.add_argument("--format", choices=("text", "json"), default="text")
    parser.add_argument(
        "--target",
        default="merged",
        help="contract under comparison: 'kernel', 'module:<name>' or 'merged'"
        " (default). Labels the report; the classifier is unchanged.",
    )
    args = parser.parse_args(argv)
    for label, path in (("base", args.base), ("head", args.head)):
        if not path.is_file():
            print(f"error: {label} document not found: {path}", file=sys.stderr)
            return 2
    try:
        base = json.loads(args.base.read_text())
        head = json.loads(args.head.read_text())
    except json.JSONDecodeError as exc:
        print(f"error: invalid JSON: {exc}", file=sys.stderr)
        return 2
    if not isinstance(base, dict) or not isinstance(head, dict):
        print("error: documents must be JSON objects", file=sys.stderr)
        return 2
    result = diff_documents(base, head)
    if args.format == "json":
        print(
            json.dumps(
                {
                    "target": args.target,
                    "base_version": result.base_version,
                    "head_version": result.head_version,
                    "version_increased": result.version_increased,
                    "breaking": [{"kind": c.kind, "message": c.message} for c in result.breaking],
                    "non_breaking": [
                        {"kind": c.kind, "message": c.message} for c in result.non_breaking
                    ],
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(f"target: {args.target}")
        print(format_text(result))
    if args.require_version_bump_on_breaking and result.breaking and not result.version_increased:
        if args.target in ("merged", "kernel"):
            changelog = "apps/api/openapi/CHANGELOG.md"
        else:
            changelog = "apps/api/openapi/modules/CHANGELOG.md"
        print(
            f"error: breaking API changes in {args.target} require an info.version bump"
            f" (see {changelog})",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
