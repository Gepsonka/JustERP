"""The one reader of shipped entities, tables, entity patches and views (ADR 0015).

A module describes them in Python, in ``src/<package>/definitions/``. Until the
last one is converted (epic #567), a module may still have YAML files under
``metadata/`` instead, for all of its entities and tables or for all of its
views. Both give the same :class:`Definitions`, and nobody else opens either.

The files are read where they are, not imported through the module's package:
that would run its ``__init__`` with its routers and services, which takes
seconds and needs the module installed. ``erp build`` also checks modules that
are only downloaded.
"""

from __future__ import annotations

import ast
import itertools
import re
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from importlib.abc import Loader, MetaPathFinder
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import CodeType, ModuleType
from typing import Final, override

from erp_core.definitions.classes import LINES, Declared, Lines
from erp_core.definitions.entity import Entity, EntityDefinition
from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.fields import Field
from erp_core.definitions.model import Definition, suggestion
from erp_core.definitions.parts import Origin, origin_of
from erp_core.definitions.patch import EntityPatch, EntityPatchDefinition
from erp_core.definitions.purity import NO_FOLDERS, Names, impurities, names_of, unused_names
from erp_core.definitions.table import Table, TableDefinition
from erp_core.definitions.views import View, ViewDefinition
from erp_core.definitions.yaml_files import yaml_files
from erp_core.kernel import KERNEL_NAME

__all__ = [
    "DefinitionFolders",
    "Definitions",
    "Shipped",
    "declared_entities",
    "file_name",
    "kernel_folders",
    "load_definitions",
    "module_folders",
    "read_source",
]

type _Class = type[Entity | Table | EntityPatch | View]

_KERNEL: Final = Path(__file__).resolve().parents[1] / "kernel"
_counter = itertools.count()


@dataclass(frozen=True, slots=True)
class DefinitionFolders:
    """Where a module, or the kernel, keeps its definitions."""

    #: The module's name, which is the schema of its tables.
    module: str
    #: The folder of Python files; it need not exist.
    code: Path
    #: The ``metadata`` folder with the kinds that are still YAML.
    metadata: Path


@dataclass(frozen=True, slots=True)
class Shipped[D: Definition]:
    """A definition and the place to name in messages about it."""

    definition: D
    source: str


@dataclass(frozen=True, slots=True)
class Definitions:
    """What one module, or the kernel, ships."""

    entities: tuple[Shipped[EntityDefinition], ...] = ()
    tables: tuple[Shipped[TableDefinition], ...] = ()
    patches: tuple[Shipped[EntityPatchDefinition], ...] = ()
    views: tuple[Shipped[ViewDefinition], ...] = ()


def module_folders(module: str, module_dir: Path) -> DefinitionFolders:
    """The folders of the module whose ``module.yaml`` is in ``module_dir``."""
    # The Python package is in `src/`, or in `backend/` for a module with both sides.
    found = [
        *sorted(module_dir.glob("src/*/definitions")),
        *sorted(module_dir.glob("backend/src/*/definitions")),
    ]
    if len(found) > 1:
        raise DefinitionError(f"{module_dir}: more than one definitions folder: {found}")
    code = found[0] if found else module_dir / "src" / f"erp_{module}" / "definitions"
    return DefinitionFolders(module, code, module_dir / "metadata")


def kernel_folders(metadata_dir: Path | None = None) -> DefinitionFolders:
    """The kernel's own folders, or those around another ``metadata_dir``."""
    metadata = metadata_dir if metadata_dir is not None else _KERNEL / "metadata"
    return DefinitionFolders(KERNEL_NAME, metadata.parent / "definitions", metadata)


def file_name(entity: str) -> str:
    """The name of the file for an entity: ``GLEntry`` is in ``gl_entry``."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<!^)(?=[A-Z][a-z])", "_", entity).lower()


def load_definitions(folders: DefinitionFolders) -> Definitions:
    """Every entity, table, entity patch and view, checked.

    Raises :class:`DefinitionError` naming the file, the line and the field.
    """
    classes = _classes(folders)
    if classes is None:
        result = Definitions(
            entities=tuple(_from_yaml(EntityDefinition, folders.metadata, "entities")),
            tables=tuple(_from_yaml(TableDefinition, folders.metadata, "tables")),
            patches=tuple(_from_yaml(EntityPatchDefinition, folders.metadata, "patches")),
            views=_yaml_views(folders),
        )
    else:
        result = Definitions(
            entities=tuple(_shipped(EntityDefinition, classes)),
            tables=tuple(_shipped(TableDefinition, classes)),
            patches=tuple(_shipped(EntityPatchDefinition, classes)),
            views=tuple(_shipped(ViewDefinition, classes)) or _yaml_views(folders),
        )
    _check_names(folders.module, result)
    return result


def declared_entities(folders: DefinitionFolders) -> list[Declared[EntityDefinition]]:
    """The entity classes as written, without the checks.

    For the few places that every process passes when it starts and that only
    need the names of the columns.
    """
    classes = _classes(folders) or ()
    return [item._declared for item in classes if issubclass(item, Entity)]  # noqa: SLF001 one package


def _classes(folders: DefinitionFolders) -> list[_Class] | None:
    """The definition classes of the Python files; ``None`` when there are none."""
    if nested := sorted(folders.code.glob("*/**/*.py")):
        raise DefinitionError("\n".join(f"{path}:1: {NO_FOLDERS}" for path in nested))
    files = sorted(folders.code.glob("*.py"))
    if not files:
        return None
    classes = _run(folders.code, files)
    kinds = ["entities", "tables", "patches"]
    if any(issubclass(item, View) for item in classes):
        kinds.append("views")
    for kind in kinds:
        for leftover, _ in yaml_files(folders.metadata, kind):
            raise DefinitionError(
                f"{leftover}: the module describes its {kind} in {folders.code};"
                " convert this file or delete it, both at once are not possible"
            )
    return classes


def _shipped[D: Definition](kind: type[D], classes: Sequence[_Class]) -> Iterator[Shipped[D]]:
    for owner in classes:
        declared = owner._declared  # noqa: SLF001 one package
        definition = declared.definition
        if isinstance(definition, kind):
            yield Shipped(definition, str(declared.origin))


def _yaml_views(folders: DefinitionFolders) -> tuple[Shipped[ViewDefinition], ...]:
    """The views that are still YAML, also beside entities that are Python already."""
    return tuple(_from_yaml(ViewDefinition, folders.metadata, "views"))


def _from_yaml[D: Definition](kind: type[D], metadata: Path, folder: str) -> Iterator[Shipped[D]]:
    for path, data in yaml_files(metadata, folder):
        yield Shipped(kind.from_json(data, source=str(path)), str(path))


def _check_names(module: str, found: Definitions) -> None:
    """Every definition belongs to the module, and to one file."""
    seen: dict[str, str] = {}
    owned = [
        *((item.definition.key, item.source, "entity") for item in found.entities),
        *((item.definition.key, item.source, "table") for item in found.tables),
        *((item.definition.key, item.source, "view") for item in found.views),
    ]
    for key, source, kind in owned:
        if key.partition(".")[0] != module:
            raise DefinitionError(f"{source}: the {kind} must be '{module}.<name>', got {key!r}")
        if key in seen:
            raise DefinitionError(f"{source}: {key!r} is declared twice, also in {seen[key]}")
        seen[key] = source


def read_source(text: str) -> Definition:
    """The one definition that the ``text`` of a file describes; nothing is written."""
    package = f"_erp_definitions_{next(_counter)}"
    file = Path("<source>") / "definition.py"
    found = _classes_of(package, {f"{package}.definition": _checked(text, str(file))}, file.parent)
    if len(found) != 1:
        raise DefinitionError(f"{file}: must have one definition, not {len(found)}")
    definition: Definition = found[0]._declared.definition  # noqa: SLF001 one package
    return definition


# -- Running the files ---------------------------------------------------------
def _run(folder: Path, files: Sequence[Path]) -> list[_Class]:
    """Run the files under a package name of their own; their classes, file by file."""
    package = f"_erp_definitions_{next(_counter)}"
    checked = {f"{package}.{path.stem}": _checked(_text_of(path), str(path)) for path in files}
    return _classes_of(package, checked, folder)


def _classes_of(package: str, files: dict[str, _Checked], folder: Path) -> list[_Class]:
    classes: list[_Class] = []
    with _importable(package, files):
        for name in files:
            module = _import(name, folder)
            classes += [
                value
                for value in vars(module).values()
                if isinstance(value, type)
                and value.__module__ == name
                and issubclass(value, Entity | Table | EntityPatch | View)
            ]
    names = {name.rpartition(".")[2]: file.names for name, file in files.items()}
    if unused := unused_names(names):
        raise DefinitionError(
            "\n".join(f"{folder / file}.py:{line}: {message}" for file, line, message in unused)
        )
    return classes


@dataclass(frozen=True, slots=True)
class _Checked:
    """A file that only describes, ready to run."""

    code: CodeType
    lines: Lines
    names: Names


def _text_of(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except ValueError as error:
        raise DefinitionError(f"{path}:1: not valid Python: {error}") from error


def _checked(text: str, file: str) -> _Checked:
    """Check and compile the ``text`` of ``file``."""
    try:
        tree = ast.parse(text, filename=file)
        problems = impurities(tree)
        lines = _lines(tree)
        names = names_of(tree)
        # Docstrings describe tables, so they stay even with `python -OO`.
        guarded = ast.fix_missing_locations(_Guards().visit(tree))
        code = compile(guarded, file, "exec", dont_inherit=True, optimize=0)
    except (SyntaxError, ValueError, RecursionError, MemoryError) as error:
        line = getattr(error, "lineno", None) or 1
        raise DefinitionError(f"{file}:{line}: not valid Python: {error}") from error
    if problems:
        raise DefinitionError("\n".join(f"{file}:{line}: {message}" for line, message in problems))
    return _Checked(code, lines, names)


def _lines(tree: ast.Module) -> Lines:
    """Where the attributes of the classes are, and each of their checks and indexes."""
    lines: dict[tuple[str | int, ...], int] = {}
    attributes = (
        (owner.name, target.id, statement)
        for owner in tree.body
        if isinstance(owner, ast.ClassDef)
        for statement in owner.body
        if isinstance(statement, ast.Assign)
        for target in statement.targets
        if isinstance(target, ast.Name)
    )
    for owner, name, statement in attributes:
        lines[owner, name] = statement.lineno
        for index, line in enumerate(_entry_lines(statement.value)):
            lines[owner, name, index] = line
    return lines


def _entry_lines(value: ast.expr) -> list[int]:
    """The lines of the entries of a list or a dict, if each entry is written there."""
    entries: Sequence[ast.expr | None] = ()
    if isinstance(value, ast.Dict):
        entries = value.keys
    elif isinstance(value, ast.List):
        entries = value.elts
    written = [entry for entry in entries if isinstance(entry, ast.Constant | ast.Call)]
    # With `*SHARED` the positions are not those of the list.
    return [entry.lineno for entry in written] if len(written) == len(entries) else []


class _Guards(ast.NodeTransformer):
    """Checks while a file runs what cannot be seen in its text.

    An f-string holds only plain values: everything else, such as a class or a
    list of fields, has a text that can differ from process to process. And an
    entity has no attributes but its fields.
    """

    @override
    def visit_FormattedValue(self, node: ast.FormattedValue) -> ast.AST:
        self.generic_visit(node)
        check = ast.Name(_PLAIN, ast.Load())
        node.value = ast.copy_location(ast.Call(check, [node.value], []), node.value)
        return node

    @override
    def visit_Attribute(self, node: ast.Attribute) -> ast.AST:
        self.generic_visit(node)
        check = ast.Name(_MEMBER, ast.Load())
        return ast.copy_location(ast.Call(check, [node.value, ast.Constant(node.attr)], []), node)


#: The global names of :func:`_plain` and :func:`_member`, which no file can use itself.
_PLAIN: Final = "__plain__"
_MEMBER: Final = "__member__"


def _plain(value: object) -> object:
    if not isinstance(value, str | int | float):
        raise DefinitionError(
            f"{_caller_line()}: only text and numbers are possible in an f-string,"
            f" not a {type(value).__name__}"
        )
    return value


def _member(owner: object, name: str) -> object:
    """``SalesOrder.customer``, or ``column.Text``."""
    if isinstance(owner, ModuleType):
        return getattr(owner, name)
    if not (isinstance(owner, type) and issubclass(owner, Entity)):
        raise DefinitionError(f"{_caller_line()}: only entities have fields: {name!r}")
    fields = {key: value for key, value in vars(owner).items() if isinstance(value, Field)}
    if name not in fields:
        close = suggestion(name, fields)
        raise DefinitionError(f"{_caller_line()}: {owner.__name__} has no field {name!r}{close}")
    return fields[name]


def _caller_line() -> Origin:
    return origin_of(sys._getframe(2))  # noqa: SLF001 the line that is running


def _import(name: str, folder: Path) -> ModuleType:
    try:
        __import__(name)
    except DefinitionError:
        raise
    except Exception as error:
        raise DefinitionError(f"{_line_in(folder, error)}: {error}") from error
    return sys.modules[name]


def _line_in(folder: Path, error: BaseException) -> str:
    """The last line of a definition file that the error passed."""
    where = str(folder)
    step = error.__traceback__
    while step is not None:
        if Path(step.tb_frame.f_code.co_filename).parent == folder:
            where = f"{step.tb_frame.f_code.co_filename}:{step.tb_lineno}"
        step = step.tb_next
    return where


@contextmanager
def _importable(package: str, files: dict[str, _Checked]) -> Iterator[None]:
    """Let the files import each other (``from .customer import ...``) while they run."""
    parent = ModuleType(package)
    # Without a path: Python's own finder would run what is in a subfolder, unchecked.
    parent.__path__ = []
    finder = _Finder(files)
    sys.modules[package] = parent
    sys.meta_path.insert(0, finder)
    try:
        yield
    finally:
        sys.meta_path.remove(finder)
        for name in (package, *files):
            sys.modules.pop(name, None)


class _Finder(MetaPathFinder, Loader):
    """Finds the files of one folder, already checked and compiled.

    It is asked first, so that nothing else on this machine can answer for them.
    """

    def __init__(self, files: dict[str, _Checked]) -> None:
        self._files = files

    @override
    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        return ModuleSpec(fullname, self) if fullname in self._files else None

    @override
    def exec_module(self, module: ModuleType) -> None:
        file = self._files[module.__name__]
        vars(module).update({LINES: file.lines, _PLAIN: _plain, _MEMBER: _member})
        exec(file.code, vars(module))  # noqa: S102 checked by impurities()
