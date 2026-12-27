"""Convert a module's entities, tables and entity patches from YAML to Python (ADR 0015).

    uv run python tools/definitions/convert_definitions.py webhooks
    uv run python tools/definitions/convert_definitions.py core      # the kernel

Writes ``src/<package>/definitions/<file>.py`` for every YAML file, with its
comments, checks that the Python says exactly the same, and only then deletes
the YAML. It goes away with the last YAML definition (issue #563).
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Final

import yaml
from erp_core.definitions.entity import EntityDefinition
from erp_core.definitions.loader import (
    DefinitionFolders,
    kernel_folders,
    load_definitions,
    module_folders,
)
from erp_core.definitions.model import Definition
from erp_core.definitions.patch import EntityPatchDefinition
from erp_core.definitions.source import Note, Notes, python_source
from erp_core.definitions.table import TableDefinition
from erp_core.definitions.yaml_files import yaml_files
from erp_core.kernel import KERNEL_NAME

ROOT: Final = Path(__file__).resolve().parents[2]

KINDS: Final[dict[str, type[Definition]]] = {
    "entities": EntityDefinition,
    "tables": TableDefinition,
    "patches": EntityPatchDefinition,
}

#: Keys whose entries have names, so that a comment can belong to one of them.
_LISTS: Final = frozenset(
    {
        *("fields", "internal_columns", "columns", "add_fields", "modify_fields"),
        *("checks", "indexes"),
    }
)
_MODELINE: Final = "yaml-language-server"

type Place = tuple[str, ...]


# -- Comments ------------------------------------------------------------------
def notes_of(text: str) -> dict[Place, Note]:
    """The comments of a YAML definition, by what they are about."""
    places = _places(text)
    first = min(places)
    notes: dict[Place, Note] = {}
    for number, comment, is_alone in _comments(text):
        if is_alone and number < first:
            place: Place = ()
        else:
            # A comment on its own line is about what follows it.
            place = places[min(line for line in places if line >= number)]
        note = notes.get(place, Note())
        # Behind a field, or behind one of its options: both are about the field.
        notes[place] = (
            replace(note, above=(*note.above, comment))
            if is_alone or note.after
            else replace(note, after=comment)
        )
    return {place: _trimmed(note) for place, note in notes.items()}


def _trimmed(note: Note) -> Note:
    """Without empty comment lines at the start and the end."""
    lines = list(note.above)
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return replace(note, above=tuple(lines))


def _comments(text: str) -> Iterator[tuple[int, str, bool]]:
    """Every comment as ``(line, text, stands alone)``."""
    in_scalar = [
        (token.start_mark.index, token.end_mark.index)
        for token in yaml.scan(text)
        if isinstance(token, yaml.ScalarToken)
    ]
    for match in re.finditer(r"(?:^|(?<=\s))#+ ?(.*)$", text, re.MULTILINE):
        start = match.start()
        if _MODELINE in match[1] or any(begin <= start < end for begin, end in in_scalar):
            continue
        line_start = text.rfind("\n", 0, start) + 1
        yield text.count("\n", 0, start), match[1].rstrip(), not text[line_start:start].strip()


def _places(text: str) -> dict[int, Place]:
    """What each line with content belongs to."""
    root = yaml.compose(text)
    if not isinstance(root, yaml.MappingNode):
        raise TypeError("a definition is a mapping")
    places: dict[int, Place] = {}
    for key, value in root.value:
        _cover(places, key, value, (key.value,))
        if key.value in _LISTS:
            for entry in value.value:
                named = {name.value: content.value for name, content in entry.value}
                _cover(places, entry, entry, (key.value, named["name"]))
    lines = text.splitlines()
    return {
        number: place
        for number, place in places.items()
        if lines[number].strip() and not lines[number].lstrip().startswith("#")
    }


def _cover(places: dict[int, Place], start: yaml.Node, end: yaml.Node, place: Place) -> None:
    last = end.end_mark.line - (1 if end.end_mark.column == 0 else 0)
    for number in range(start.start_mark.line, max(last, start.start_mark.line) + 1):
        places[number] = place


# -- Files ---------------------------------------------------------------------
def converted(path: Path, kind: type[Definition]) -> str:
    """The Python source for one YAML file."""
    text = path.read_text(encoding="utf-8")
    definition = kind.from_json(yaml.safe_load(text), source=str(path))
    name = "" if kind is EntityDefinition else "".join(map(str.capitalize, path.stem.split("_")))
    notes: Notes = notes_of(text)
    return python_source(definition, name=name, notes=notes)


def convert(folders: DefinitionFolders) -> list[Path]:
    """Replace the YAML files of a module; the files written."""
    files = [(path, kind) for kind in KINDS for path, _ in yaml_files(folders.metadata, kind)]
    before = load_definitions(folders)
    if len({path.stem for path, _ in files}) != len(files):
        raise SystemExit(f"{folders.metadata}: an entity and a table have the same file name")
    sources = {f"{path.stem}.py": converted(path, KINDS[kind]) for path, kind in files}
    init = f'"""The entities and tables of the module ``{folders.module}`` (ADR 0015)."""\n'
    with TemporaryDirectory() as scratch:
        trial = replace(folders, code=Path(scratch), metadata=Path(scratch) / "none")
        for name, source in {"__init__.py": init, **sources}.items():
            (trial.code / name).write_text(source, encoding="utf-8")
        after = load_definitions(trial)
    for kind in ("entities", "tables", "patches"):
        old = {item.definition for item in getattr(before, kind)}
        new = {item.definition for item in getattr(after, kind)}
        if old != new:
            raise SystemExit(f"{folders.module}: the Python {kind} differ from the YAML ones")
    folders.code.mkdir(parents=True, exist_ok=True)
    written = []
    for name, source in {"__init__.py": init, **sources}.items():
        (folders.code / name).write_text(source, encoding="utf-8")
        written.append(folders.code / name)
    for path, _ in files:
        path.unlink()
    for kind in KINDS:
        folder = folders.metadata / kind
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    return written


def main() -> None:
    """Convert the modules named on the command line."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("modules", nargs="+", help="module names; 'core' is the kernel")
    for module in parser.parse_args().modules:
        folders = (
            kernel_folders()
            if module == KERNEL_NAME
            else module_folders(module, ROOT / "modules" / module)
        )
        for path in convert(folders):
            print(path.relative_to(ROOT))


if __name__ == "__main__":
    main()
