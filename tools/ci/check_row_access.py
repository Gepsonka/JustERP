"""Fail when a query can show child rows without asking about their parent (issue #415).

A user may see the row of a child table exactly when they may see the
document it belongs to. The engine decides that in one place
(``apps/api/src/erp_api/resource/row_access.py``, reached through
``_record_clause`` and the SDK's ``record_clause``), so a read path is safe
as long as it goes through there. This guard reads the runtime sources of the
apps and modules and reports what does not:

- a function that selects from an entity table chosen at run time
  (``_qualified(...)``, ``qualified(...)``) and never calls the record
  clause or a function of the same file that does;
- a function that reads a child table without that rule: SQL that names it,
  directly, through a constant or through an attribute that holds its name
  (``kind.line_table``), SQL on any computed table by ``parent_id``, and an
  ``EntityStore`` for the child type. SQL kept in a constant of a module or
  class is reported where it is written, whoever runs it. Such reads are fine in posting,
  validation and conversions, after the document itself was checked, and each
  one says so in ``tools/ci/row_access_allowlist.toml``;
- a call to ``record_filter`` or ``user_permission_filter``: they know one
  entity's own rules and nothing of a parent's;
- a child type of a module that no ``table`` field
  holds. Its rows would follow no document, so nobody could read them.

SQL is folded like in the tenant SQL guard. This is a lint, not a proof, and
it does not see:

- a table name computed at run time by other means, such as
  ``FROM {compiled.table}``, unless the SQL also mentions ``parent_id``;
- a helper imported under another name (``qualified as q``);
- a second query without the clause in a function that also has a guarded one;
- a clause that is built and then left out of the SQL.

``apps/api/tests/test_row_access.py`` and ``test_access_table.py`` prove the
behaviour, path by path.

Run with the project environment::

    uv run python tools/ci/check_row_access.py

Exit codes: ``0`` clean, ``1`` at least one finding or an allow-list problem
(stale entry, changed finding count, reason not a sentence).
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from check_module_sql import sql_tables
from check_tenant_sql import (
    SQL_BODY,
    SQL_START,
    Finding,
    TooManyVariantsError,
    evaluate,
    fold_string,
    is_string_expr,
    load_allowlist,
)
from erp_core.definitions.entity import EntityDefinition
from erp_core.definitions.loader import load_definitions, module_folders

ROOT = Path(__file__).resolve().parents[2]
ALLOWLIST = ROOT / "tools" / "ci" / "row_access_allowlist.toml"

SOURCE_GLOBS = ("apps/*/src/**/*.py", "modules/*/src/**/*.py")

#: The one place that decides, and the two files that expose it.
ENGINE_FILES = frozenset(
    {
        "apps/api/src/erp_api/resource/row_access.py",
        "apps/api/src/erp_api/resource/compiled.py",
        "apps/api/src/erp_api/sdk_backend.py",
    }
)

#: Helpers that name the table of whichever entity a request asks for.
ENTITY_TABLE_CALLS = frozenset({"_qualified", "qualified"})
#: The access rule for an entity's rows, child types included. ``list_parts`` returns
#: it as one value with the parts that hold it, and ``page_sql`` asks for that value.
ACCESS_CALLS = frozenset({"_record_clause", "record_clause", "list_parts"})
#: Building blocks that judge one entity alone.
PARTIAL_CALLS = frozenset({"record_filter", "user_permission_filter"})

type _Function = ast.FunctionDef | ast.AsyncFunctionDef

#: A table the SQL folding could not name (``check_tenant_sql._hole``).
_COMPUTED_TABLE = re.compile(r"\bFROM\s+\"?__fx\d+__.*\bparent_id\b", re.IGNORECASE | re.DOTALL)


@dataclass(frozen=True, slots=True)
class ChildTypes:
    """What names a child type in code: its key, its table, attributes holding the table."""

    keys: frozenset[str]
    tables: frozenset[str]
    attributes: frozenset[str] = frozenset()


def child_types(root: Path) -> tuple[ChildTypes, list[Finding]]:
    """Every child type the modules ship, and a finding for each without a parent."""
    children: dict[str, tuple[str, str]] = {}
    held: set[str] = set()
    for source, definition in _entities(root):
        key, entity = definition.key, definition.to_json()
        if entity.get("is_child"):
            children[key] = (source, entity["table"])
        held |= {
            field["target"]
            for field in entity["fields"]
            # A type nested in itself has no document at its root.
            if field["type"] == "table" and field["target"] != key
        }
    orphans = [
        Finding(path, key, 1, "no table field holds this child type: nobody can read its rows")
        for key, (path, _) in children.items()
        if key not in held
    ]
    tables = frozenset(table for _, table in children.values())
    return ChildTypes(frozenset(children), tables, _table_attributes(root, tables)), orphans


def _entities(root: Path) -> Iterator[tuple[str, EntityDefinition]]:
    """The entities of every module, with the file that declares each."""
    for manifest in sorted(root.glob("modules/*/module.yaml")):
        folders = module_folders(manifest.parent.name, manifest.parent)
        for item in load_definitions(folders).entities:
            yield item.source.removeprefix(f"{root}/"), item.definition


def _table_attributes(root: Path, tables: frozenset[str]) -> frozenset[str]:
    """Keyword names given a child table (``InvoiceKind(line_table="...")``) anywhere."""
    names: set[str] = set()
    for file in _sources(root):
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.keyword)
                and node.arg is not None
                and isinstance(node.value, ast.Constant)
                and str(node.value.value).lower() in tables
            ):
                names.add(node.arg)
    return frozenset(names)


def _sources(root: Path) -> list[Path]:
    """The runtime sources in scope, the engine's own files excepted."""
    files = {file for pattern in SOURCE_GLOBS for file in root.glob(pattern)}
    return sorted(f for f in files if f.relative_to(root).as_posix() not in ENGINE_FILES)


def _called(node: ast.AST) -> set[str]:
    """Names of the functions called anywhere under ``node``."""
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call):
            func = child.func
            if isinstance(func, ast.Name):
                names.add(func.id)
            elif isinstance(func, ast.Attribute):
                names.add(func.attr)
    return names


def _functions(tree: ast.Module) -> Iterator[tuple[str, _Function]]:
    """Every outermost function with its scope (``Class.method``)."""

    def visit(body: list[ast.stmt], prefix: str) -> Iterator[tuple[str, _Function]]:
        for node in body:
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                yield prefix + node.name, node
            elif isinstance(node, ast.ClassDef):
                yield from visit(node.body, f"{prefix}{node.name}.")

    return visit(tree.body, "")


def _constant_reads(
    tree: ast.Module, children: ChildTypes, tables: dict[str, str]
) -> Iterator[tuple[str, int, set[str]]]:
    """SQL written outside functions that reads a child table: ``(scope, line, tables)``."""

    def visit(body: list[ast.stmt], prefix: str) -> Iterator[tuple[str, int, set[str]]]:
        for node in body:
            if isinstance(node, ast.ClassDef):
                yield from visit(node.body, f"{prefix}{node.name}.")
            elif isinstance(node, ast.If | ast.Try | ast.With):
                yield from visit(
                    [
                        child
                        for child in ast.walk(node)
                        if isinstance(child, ast.Assign | ast.AnnAssign)
                    ],
                    prefix,
                )
            elif isinstance(node, ast.Assign | ast.AnnAssign):
                target = node.targets[0] if isinstance(node, ast.Assign) else node.target
                name = target.id if isinstance(target, ast.Name) else "<constant>"
                reads = _sql_reads(node, children, tables)
                if reads:
                    yield f"{prefix}{name}", node.lineno, reads

    return visit(tree.body, "")


def _constants(tree: ast.Module, values: frozenset[str]) -> dict[str, str]:
    """Names bound to one of ``values`` (child tables or keys) in this file."""
    names: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign | ast.AnnAssign) and isinstance(node.value, ast.Constant):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            value = node.value.value
            if isinstance(value, str) and value in values:
                names.update({t.id: value for t in targets if isinstance(t, ast.Name)})
    return names


def _sql_reads(
    scope: ast.AST, children: ChildTypes, tables: dict[str, str] | None = None
) -> set[str]:
    """Child tables the SQL literals under ``scope`` read (a phrase when not named).

    ``tables`` are names bound to a child table that an f-string may insert.
    """
    inner: set[int] = set()
    found: set[str] = set()
    for node in ast.walk(scope):
        if id(node) in inner or not isinstance(node, ast.expr) or not is_string_expr(node):
            continue
        parts = list(ast.walk(node))
        inner |= {id(part) for part in parts if part is not node}
        try:
            texts = fold_string(node)
        except TooManyVariantsError:
            texts = [
                part.value
                for part in parts
                if isinstance(part, ast.Constant) and isinstance(part.value, str)
            ]
        texts = [text for text in texts if SQL_START.match(text) and SQL_BODY.search(text)]
        for text in texts:
            named = {f"{schema}.{table}" for schema, table in sql_tables(text)}
            found |= named & children.tables
        held = {
            f"a table held in .{part.attr}"
            for part in parts
            if texts and isinstance(part, ast.Attribute) and part.attr in children.attributes
        }
        held |= {
            tables[part.id]
            for part in parts
            if texts and tables and isinstance(part, ast.Name) and part.id in tables
        }
        if not held and any(_COMPUTED_TABLE.search(text) for text in texts):
            held = {"a computed table"}
        found |= held
    return found


def _store_reads(function: _Function, children: ChildTypes, keys: dict[str, str]) -> set[str]:
    """Child types the function opens an ``EntityStore`` for."""
    return {
        str(value)
        for call in ast.walk(function)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Attribute)
        and call.func.attr == "for_entity"
        for arg in (*call.args, *(keyword.value for keyword in call.keywords))
        if (
            value := arg.value
            if isinstance(arg, ast.Constant)
            else keys.get(arg.id)
            if isinstance(arg, ast.Name)
            else None
        )
        in children.keys
    }


def check_source(source: str, path: str, children: ChildTypes) -> list[Finding]:
    """The unguarded reads of child rows in one Python source."""
    tree = ast.parse(source, filename=path)
    functions = list(_functions(tree))
    guarded = {node.name for _, node in functions if _called(node) & ACCESS_CALLS} | ACCESS_CALLS
    tables, keys = _constants(tree, children.tables), _constants(tree, children.keys)
    findings = [
        Finding(path, scope, line, f"reads rows of {name} without asking about their document")
        for scope, line, reads in _constant_reads(tree, children, tables)
        for name in sorted(reads)
    ]
    for scope, node in functions:
        called = _called(node)
        messages: list[str] = []
        if not called & guarded:
            named = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
            reads = _sql_reads(node, children) | _store_reads(node, children, keys)
            reads |= {table for name, table in tables.items() if name in named}
            messages += [
                f"reads rows of {name} without asking about their document"
                for name in sorted(reads)
            ]
            if called & ENTITY_TABLE_CALLS and not reads:
                messages.append("queries an entity table without the record clause")
        messages += [
            f"{name}() ignores the parent of a child type: use the record clause"
            for name in sorted(called & PARTIAL_CALLS)
        ]
        findings += [Finding(path, scope, node.lineno, message) for message in messages]
    return findings


def scan(root: Path) -> list[Finding]:
    """Every finding (before the allow-list) under ``root``."""
    children, findings = child_types(root)
    for file in _sources(root):
        relative = file.relative_to(root).as_posix()
        findings += check_source(file.read_text(encoding="utf-8"), relative, children)
    return findings


def main(argv: list[str] | None = None) -> int:
    """Scan the tree and print every unguarded read; exit 1 when any is not allow-listed."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--allowlist", type=Path, default=ALLOWLIST)
    parser.add_argument(
        "--list", action="store_true", help="print every finding, allow-listed or not"
    )
    args = parser.parse_args(argv)
    findings = scan(args.root)
    if args.list:
        for finding in findings:
            print(finding.render())
        return 0
    remaining, problems = evaluate(findings, load_allowlist(args.allowlist))
    for finding in remaining:
        print(f"ROW ACCESS {finding.render()}")
    for problem in problems:
        print(problem)
    if remaining or problems:
        print(
            f"\n{len(remaining)} unguarded read(s), {len(problems)} allow-list problem(s). Read "
            "rows through the document API or append the record clause; a read that serves no "
            "user (posting, validation, a document already checked) gets an entry and a reason "
            f"in {ALLOWLIST.relative_to(ROOT)}.",
            file=sys.stderr,
        )
        return 1
    print(f"row access guard: {len(findings)} allow-listed read(s), no other")
    return 0


if __name__ == "__main__":
    sys.exit(main())
