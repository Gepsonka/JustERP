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
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Final

__all__ = ["DEFINITIONS_PACKAGE", "NO_FOLDERS", "Names", "impurities", "names_of", "unused_names"]

DEFINITIONS_PACKAGE: Final = "erp_core.definitions"
_COLUMN_MODULE: Final = f"{DEFINITIONS_PACKAGE}.column"
#: The message for a file that nothing would read.
NO_FOLDERS: Final = "the loader does not read folders inside 'definitions'"
#: What a class of a definition file is.
_BASES: Final = (
    *("Entity", "Table", "EntityPatch"),
    *("FormView", "ListView", "KanbanView", "CalendarView"),
)

#: Expressions that only combine what the file holds. A set is not among them:
#: its order differs from process to process. Nor is a generator, which says
#: nothing but its address when it lands in a text.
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
    ast.AnnAssign: "an annotation",
    ast.Import: "'import' (write 'from erp_core.definitions import ...')",
    ast.Try: "'try'",
    ast.With: "'with'",
}


def impurities(tree: ast.Module) -> list[tuple[int, str]]:
    """What a definition file does besides describing, as ``(line, message)``."""
    return sorted(set(_File().check(tree)))


@dataclass(frozen=True, slots=True)
class Names:
    """The values that a file names outside its classes, and the names that it uses."""

    #: The line of each value.
    values: Mapping[str, int]
    used: frozenset[str]
    #: What it imports from its neighbours, as ``(file, name)``.
    borrowed: frozenset[tuple[str, str]]


def names_of(tree: ast.Module) -> Names:
    """The names of one file, for :func:`unused_names`."""
    nodes = list(ast.walk(tree))
    return Names(
        values={
            name: statement.lineno
            for statement in tree.body
            if isinstance(statement, ast.Assign)
            for name in _names_given(statement)
        },
        used=frozenset(
            node.id
            for node in nodes
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
        ),
        borrowed=frozenset(
            (node.module, alias.name)
            for node in nodes
            if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module
            for alias in node.names
        ),
    )


def unused_names(files: Mapping[str, Names]) -> list[tuple[str, int, str]]:
    """Values that no file of the folder uses, as ``(file, line, message)``.

    That is what is left of a field or an option that lost its indentation: it
    is no part of the class any more, and nobody would notice.
    """
    borrowed = frozenset[tuple[str, str]]().union(*(names.borrowed for names in files.values()))
    return [
        (file, line, f"{name!r} is not used; indent it if it belongs to a class")
        for file, names in files.items()
        for name, line in names.values.items()
        if name not in names.used and (file, name) not in borrowed
    ]


@dataclass(slots=True)
class _File:
    """The names a file may use, and what it does wrong."""

    #: Definition classes and helpers: the only things that may be called.
    callable: set[str] = field(default_factory=set)
    #: Those of them that a class of the file can be based on.
    bases: set[str] = field(default_factory=set)
    #: Imported modules whose attributes may be called (``column``).
    modules: set[str] = field(default_factory=set)
    #: Classes of this file, and what it takes from its neighbours: ``SalesOrder.customer``.
    owners: set[str] = field(default_factory=set)
    #: Everything else that has a name.
    values: set[str] = field(default_factory=set)

    def check(self, tree: ast.Module) -> Iterator[tuple[int, str]]:
        yield from _repeated_names(tree.body)
        for statement in tree.body:
            for name in _names_given(statement):
                if name.startswith("__"):
                    yield statement.lineno, f"{name!r} belongs to Python"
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
            for alias in statement.names:
                if alias.name.startswith("_"):
                    yield statement.lineno, f"{alias.name!r} is private"
            self.values.update(names)
            self.owners.update(names)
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
                if alias.name in _BASES:
                    self.bases.add(name)

    def _class(self, statement: ast.ClassDef) -> Iterator[tuple[int, str]]:
        if statement.decorator_list or statement.keywords or statement.type_params:
            yield statement.lineno, "a definition class has a base class and nothing else"
        bases = [base.id if isinstance(base, ast.Name) else "" for base in statement.bases]
        if len(bases) != 1 or bases[0] not in self.bases:
            yield (
                statement.lineno,
                f"a definition class has one base class: {', '.join(_BASES)}",
            )
        yield from _repeated_names(statement.body)
        own: set[str] = set()
        for part in statement.body:
            for name in _names_given(part):
                if name.startswith("_"):
                    yield part.lineno, f"{name!r}: a name in a class cannot start with '_'"
            yield from self._assignment(part, own)
        self.values.add(statement.name)
        self.owners.add(statement.name)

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
            yield from self._attribute(node)
            return
        if isinstance(node, ast.Call):
            yield from self._call(node, names)
            return
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            yield from self._expression(node.left, names)
            yield from self._expression(node.right, names)
            return
        if isinstance(node, ast.ListComp | ast.DictComp):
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

    def _attribute(self, node: ast.Attribute) -> Iterator[tuple[int, str]]:
        """Only modules and entities have attributes: those of a field know the path of the file.

        What comes from a neighbour may be no entity; the loader sees that.
        """
        if node.attr.startswith("_"):
            yield node.lineno, f"{node.attr!r} is private"
        if not isinstance(node.value, ast.Name) or node.value.id not in self.modules | self.owners:
            what = ast.unparse(node.value)
            yield node.lineno, f"only 'column' and entities have attributes, not {what}"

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
        self, node: ast.ListComp | ast.DictComp, names: set[str]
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


def _names_given(statement: ast.stmt) -> list[str]:
    """The names that a statement binds."""
    if isinstance(statement, ast.ImportFrom):
        return [alias.asname or alias.name for alias in statement.names]
    if isinstance(statement, ast.ClassDef):
        return [statement.name]
    if isinstance(statement, ast.Assign):
        return [target.id for target in statement.targets if isinstance(target, ast.Name)]
    return []


def _repeated_names(body: list[ast.stmt]) -> Iterator[tuple[int, str]]:
    """The first of two things with one name would vanish without a word."""
    seen: set[str] = set()
    for statement in body:
        for name in _names_given(statement):
            if name in seen:
                yield statement.lineno, f"{name!r} is assigned twice"
            seen.add(name)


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
