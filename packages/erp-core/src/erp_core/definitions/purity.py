"""Definition files only describe (ADR 0015).

A definition must be the same on every machine and every day, and a file that
came with a module must not be able to do anything when it is read. So a file
may contain classes, plain values and calls of the definition classes, and
nothing else: no other import, no condition, no function, no name it did not
import or write itself. The loader checks every file before it runs it, and
``tools/ci/check_definitions.py`` the whole repository.
"""

from __future__ import annotations

import ast
import builtins
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Final

__all__ = ["DEFINITIONS_PACKAGE", "impurities"]

DEFINITIONS_PACKAGE: Final = "erp_core.definitions"
_COLUMN_MODULE: Final = f"{DEFINITIONS_PACKAGE}.column"

#: Expressions that only combine what the file holds. A set is not among them:
#: its order differs from process to process.
_PLAIN: Final = (
    ast.Constant,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Starred,
    ast.JoinedStr,
    ast.FormattedValue,
    ast.keyword,
    ast.ListComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.UnaryOp,
    ast.USub,
    ast.expr_context,
)

_NAMES_OF_STATEMENTS: Final = {
    ast.If: "a condition",
    ast.For: "a loop statement (write a comprehension)",
    ast.While: "a loop statement",
    ast.FunctionDef: "a function",
    ast.AsyncFunctionDef: "a function",
    ast.Import: "'import' (write 'from erp_core.definitions import ...')",
    ast.Try: "'try'",
    ast.With: "'with'",
}


def impurities(tree: ast.Module) -> list[tuple[int, str]]:
    """What a definition file does besides describing, as ``(line, message)``."""
    return sorted(set(_File().check(tree)))


@dataclass(slots=True)
class _File:
    """The names a file may use, and what it does wrong."""

    #: Definition classes and helpers: the only things that may be called.
    callable: set[str] = field(default_factory=set)
    #: Imported modules whose attributes may be called (``column``).
    modules: set[str] = field(default_factory=set)
    #: Everything else that has a name.
    values: set[str] = field(default_factory=set)

    def check(self, tree: ast.Module) -> Iterator[tuple[int, str]]:
        for statement in tree.body:
            if isinstance(statement, ast.ImportFrom):
                yield from self._import(statement)
            elif isinstance(statement, ast.ClassDef):
                yield from self._class(statement)
            else:
                yield from self._assignment(statement, self.values)

    def _import(self, statement: ast.ImportFrom) -> Iterator[tuple[int, str]]:
        names = [alias.asname or alias.name for alias in statement.names]
        if "*" in names:
            yield statement.lineno, "import each name, not '*'"
        elif statement.level == 1 and statement.module and "." not in statement.module:
            self.values.update(names)
        elif statement.level == 0 and statement.module == "__future__":
            pass
        elif statement.level == 0 and statement.module in {DEFINITIONS_PACKAGE, _COLUMN_MODULE}:
            yield from self._definition_names(statement)
        else:
            source = "." * statement.level + (statement.module or "")
            allowed = f"{DEFINITIONS_PACKAGE} and its neighbours ('from .customer import ...')"
            yield statement.lineno, f"a definition may import {allowed}, not {source!r}"

    def _definition_names(self, statement: ast.ImportFrom) -> Iterator[tuple[int, str]]:
        from erp_core import definitions
        from erp_core.definitions import column

        public = column if statement.module == _COLUMN_MODULE else definitions
        for alias in statement.names:
            name = alias.asname or alias.name
            if alias.name not in public.__all__:
                yield statement.lineno, f"{statement.module} has no {alias.name!r} for definitions"
            elif alias.name == "column":
                self.modules.add(name)
            else:
                self.callable.add(name)

    def _class(self, statement: ast.ClassDef) -> Iterator[tuple[int, str]]:
        if statement.decorator_list or statement.keywords or statement.type_params:
            yield statement.lineno, "a definition class has a base class and nothing else"
        for base in statement.bases:
            if not isinstance(base, ast.Name) or base.id not in self.callable:
                yield base.lineno, "the base class must come from the definitions package"
        own: set[str] = set()
        for part in statement.body:
            if isinstance(part, ast.Assign):
                for target in part.targets:
                    if isinstance(target, ast.Name) and target.id in own:
                        yield part.lineno, f"{target.id!r} is assigned twice"
            yield from self._assignment(part, own)
        self.values.add(statement.name)

    def _assignment(self, statement: ast.stmt, names: set[str]) -> Iterator[tuple[int, str]]:
        """A statement that gives plain values a name; the names go to ``names``."""
        if isinstance(statement, ast.Pass) or _is_docstring(statement):
            return
        if not isinstance(statement, ast.Assign):
            what = _NAMES_OF_STATEMENTS.get(type(statement), type(statement).__name__)
            yield statement.lineno, f"a definition only describes, {what} is not possible"
            return
        yield from self._expression(statement.value, self.values | names)
        for target in statement.targets:
            if isinstance(target, ast.Name):
                names.add(target.id)
            else:
                yield target.lineno, "assign to one name"

    def _expression(self, node: ast.AST, names: set[str]) -> Iterator[tuple[int, str]]:
        if isinstance(node, ast.Name):
            yield from self._name(node, names)
            return
        if isinstance(node, ast.Attribute):
            yield from self._attribute(node, names)
            return
        if isinstance(node, ast.Call):
            yield from self._call(node, names)
            return
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            yield from self._expression(node.left, names)
            yield from self._expression(node.right, names)
            return
        if isinstance(node, ast.ListComp | ast.DictComp | ast.GeneratorExp):
            yield from self._comprehension(node, names)
            return
        if isinstance(node, ast.Dict):
            yield from _repeated_keys(node)
        if not isinstance(node, _PLAIN):
            line = getattr(node, "lineno", 0)
            yield line, f"a definition only describes, {type(node).__name__} is not possible"
            return
        for child in ast.iter_child_nodes(node):
            yield from self._expression(child, names)

    def _name(self, node: ast.Name, names: set[str]) -> Iterator[tuple[int, str]]:
        if node.id in names or node.id in self.callable:
            return
        origin = "a builtin" if hasattr(builtins, node.id) else "not known"
        yield node.lineno, f"{node.id!r} is {origin}; use what the file imports or writes itself"

    def _attribute(self, node: ast.Attribute, names: set[str]) -> Iterator[tuple[int, str]]:
        if node.attr.startswith("_"):
            yield node.lineno, f"{node.attr!r} is private"
        if not isinstance(node.value, ast.Name):
            yield node.lineno, "only an attribute of an imported or written name is possible"
        elif node.value.id not in self.modules:
            yield from self._name(node.value, names)

    def _call(self, node: ast.Call, names: set[str]) -> Iterator[tuple[int, str]]:
        called = node.func
        is_part = isinstance(called, ast.Name) and called.id in self.callable
        is_column = (
            isinstance(called, ast.Attribute)
            and isinstance(called.value, ast.Name)
            and called.value.id in self.modules
            and not called.attr.startswith("_")
        )
        if not is_part and not is_column:
            yield node.lineno, f"only definition classes may be called, not {ast.unparse(called)}"
        for argument in [*node.args, *node.keywords]:
            yield from self._expression(argument, names)

    def _comprehension(
        self, node: ast.ListComp | ast.DictComp | ast.GeneratorExp, names: set[str]
    ) -> Iterator[tuple[int, str]]:
        inner = set(names)
        for generator in node.generators:
            if generator.ifs or generator.is_async:
                yield node.lineno, "a definition only describes, a condition is not possible"
            yield from self._expression(generator.iter, inner)
            inner |= {name.id for name in ast.walk(generator.target) if isinstance(name, ast.Name)}
        results = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
        for result in results:
            yield from self._expression(result, inner)


def _is_docstring(statement: ast.stmt) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )


def _repeated_keys(node: ast.Dict) -> Iterator[tuple[int, str]]:
    """The second of two equal keys would silently win."""
    seen: set[object] = set()
    for key in node.keys:
        if isinstance(key, ast.Constant):
            if key.value in seen:
                yield key.lineno, f"{key.value!r} is there twice"
            seen.add(key.value)
