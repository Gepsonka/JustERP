"""The one reader of shipped entities, tables and entity patches (ADR 0015).

A module describes them in Python, in ``src/<package>/definitions/``. Until the
last one is converted (epic #567), a module may still have YAML files under
``metadata/`` instead; both give the same :class:`Definitions`, and nobody else
opens either.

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

from erp_core.definitions.classes import Declared
from erp_core.definitions.entity import Entity, EntityDefinition
from erp_core.definitions.errors import DefinitionError
from erp_core.definitions.model import Definition
from erp_core.definitions.patch import EntityPatch, EntityPatchDefinition
from erp_core.definitions.purity import impurities
from erp_core.definitions.table import Table, TableDefinition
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
]

type _Class = type[Entity | Table | EntityPatch]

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
    """Every entity, table and entity patch, checked.

    Raises :class:`DefinitionError` naming the file, the line and the field.
    """
    classes = _classes(folders)
    if classes is None:
        result = Definitions(
            entities=tuple(_from_yaml(EntityDefinition, folders.metadata, "entities")),
            tables=tuple(_from_yaml(TableDefinition, folders.metadata, "tables")),
            patches=tuple(_from_yaml(EntityPatchDefinition, folders.metadata, "patches")),
        )
    else:
        result = Definitions(
            entities=tuple(_shipped(EntityDefinition, classes)),
            tables=tuple(_shipped(TableDefinition, classes)),
            patches=tuple(_shipped(EntityPatchDefinition, classes)),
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
    files = sorted(folders.code.glob("*.py")) if folders.code.is_dir() else []
    if not files:
        return None
    for kind in ("entities", "tables", "patches"):
        for leftover, _ in yaml_files(folders.metadata, kind):
            raise DefinitionError(
                f"{leftover}: the module describes its entities and tables in {folders.code};"
                " convert this file or delete it, both at once are not possible"
            )
    return _run(folders.code, files)


def _shipped[D: Definition](kind: type[D], classes: Sequence[_Class]) -> Iterator[Shipped[D]]:
    for owner in classes:
        declared = owner._declared  # noqa: SLF001 one package
        definition = declared.definition
        if isinstance(definition, kind):
            yield Shipped(definition, str(declared.origin))


def _from_yaml[D: Definition](kind: type[D], metadata: Path, folder: str) -> Iterator[Shipped[D]]:
    for path, data in yaml_files(metadata, folder):
        yield Shipped(kind.from_json(data, source=str(path)), str(path))


def _check_names(module: str, found: Definitions) -> None:
    """Every definition belongs to the module, and to one file."""
    seen: dict[str, str] = {}
    owned = [
        *((item.definition.key, item.source, "entity") for item in found.entities),
        *((item.definition.key, item.source, "table") for item in found.tables),
    ]
    for key, source, kind in owned:
        if key.partition(".")[0] != module:
            raise DefinitionError(f"{source}: the {kind} must be '{module}.<name>', got {key!r}")
        if key in seen:
            raise DefinitionError(f"{source}: {key!r} is declared twice, also in {seen[key]}")
        seen[key] = source


# -- Running the files ---------------------------------------------------------
def _run(folder: Path, files: Sequence[Path]) -> list[_Class]:
    """Run the files under a package name of their own; their classes, file by file."""
    package = f"_erp_definitions_{next(_counter)}"
    codes = {f"{package}.{path.stem}": _compiled(path) for path in files}
    classes: list[_Class] = []
    with _importable(package, folder, codes):
        for name in codes:
            module = _import(name, folder)
            classes += [
                value
                for value in vars(module).values()
                if isinstance(value, type)
                and value.__module__ == name
                and issubclass(value, Entity | Table | EntityPatch)
            ]
    return classes


def _compiled(path: Path) -> CodeType:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, ValueError) as error:
        line = getattr(error, "lineno", None) or 1
        raise DefinitionError(f"{path}:{line}: not valid Python: {error}") from error
    if problems := impurities(tree):
        raise DefinitionError("\n".join(f"{path}:{line}: {message}" for line, message in problems))
    # Docstrings describe tables, so they stay even with `python -OO`.
    return compile(tree, str(path), "exec", dont_inherit=True, optimize=0)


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
def _importable(package: str, folder: Path, codes: dict[str, CodeType]) -> Iterator[None]:
    """Let the files import each other (``from .customer import ...``) while they run."""
    parent = ModuleType(package)
    parent.__path__ = [str(folder)]
    finder = _Finder(codes)
    sys.modules[package] = parent
    sys.meta_path.insert(0, finder)
    try:
        yield
    finally:
        sys.meta_path.remove(finder)
        for name in (package, *codes):
            sys.modules.pop(name, None)


class _Finder(MetaPathFinder, Loader):
    """Finds the files of one folder, already checked and compiled.

    Python's own finder would take them from ``__pycache__``, unchecked.
    """

    def __init__(self, codes: dict[str, CodeType]) -> None:
        self._codes = codes

    @override
    def find_spec(
        self, fullname: str, path: Sequence[str] | None, target: ModuleType | None = None
    ) -> ModuleSpec | None:
        return ModuleSpec(fullname, self) if fullname in self._codes else None

    @override
    def exec_module(self, module: ModuleType) -> None:
        exec(self._codes[module.__name__], vars(module))  # noqa: S102 checked by impurities()
