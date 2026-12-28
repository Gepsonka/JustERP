"""Say whether everything that ships still describes the same as at another commit (issue #561).

    uv run python tools/definitions/compare_definitions.py origin/master

Reads the definitions of the kernel, of every module and of the example modules in both
states, each with the code of its own state, so it also works when the reader of one of
them is gone. It compares

- the definitions as data, with their order,
- the rows for ``meta.*`` that the sync writes from them,
- the statements that create the tables of each module,
- the keys of the translations.

It prints what differs and ends with 1, or says how much is the same. The database
agrees when ``erp modules install --all`` then says "up to date" for every module and
``erp db check`` finds nothing. It goes away with the converter (issue #563).
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import subprocess
import sys
import tarfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Final

ROOT: Final = Path(__file__).resolve().parents[2]
#: The code that reads definitions, which each state brings along.
_CODE: Final = ("packages/erp-core/src", "tools/erp-cli/src")

#: What is described: ``crm.Customer: definition`` and the lines that say it.
type State = dict[str, list[str]]


def describe(root: Path) -> State:
    """Everything that follows from the definitions of the repository in ``root``."""
    from erp_cli.i18n import extract_keys, metadata_label_keys
    from erp_core.definitions.loader import kernel_folders, load_definitions, module_folders
    from erp_core.kernel.sync import load_kernel_metadata
    from erp_core.metadata.sync import load_module_metadata
    from erp_core.modules.manifest import load_manifest
    from erp_core.schema.compiler import compile_module_schema, load_schema_catalog
    from erp_core.schema.sql import schema_ddl

    if not Path(load_definitions.__code__.co_filename).is_relative_to(root):
        raise SystemExit(f"{root}: read with the code of another state")
    names = sorted(path.parent.name for path in root.glob("modules/*/module.yaml"))
    catalog = load_schema_catalog(root, names)
    state: State = {"the code: translation keys": sorted(extract_keys(root))}
    state |= _described("core", load_definitions(kernel_folders()), load_kernel_metadata())
    state["core: translation keys"] = sorted(metadata_label_keys(kernel_folders()))
    for name in names:
        folder = root / "modules" / name
        folders = module_folders(name, folder)
        rows = load_module_metadata(name, repo_root=root)
        state |= _described(name, load_definitions(folders), rows)
        manifest = load_manifest(folder / "module.yaml")
        state[f"{name}: statements"] = [
            line
            for statement in schema_ddl(compile_module_schema(manifest, catalog))
            for line in statement.splitlines()
        ]
        state[f"{name}: translation keys"] = sorted(metadata_label_keys(folders))
    for manifest_file in sorted(root.glob("examples/*/modules/*/module.yaml")):
        folder = manifest_file.parent
        with _own_repository(root, folder.parent) as example:
            rows = load_module_metadata(folder.name, repo_root=example)
        folders = module_folders(folder.name, folder)
        state |= _described(f"example {folder.name}", load_definitions(folders), rows)
    return state


def _described(name: str, found: Any, metadata: Any) -> State:
    """The definitions and the rows of one module, or of the kernel."""
    state: State = {}
    for kind in ("entities", "tables", "patches"):
        for item in getattr(found, kind):
            state[f"{item.definition.key}: definition"] = _lines(item.definition.to_json())
        state[f"{name}: list of {kind}"] = [item.definition.key for item in getattr(found, kind)]
    for kind, rows in asdict(metadata).items():
        state[f"{name}: rows of {kind}"] = _lines(rows)
    return state


@contextmanager
def _own_repository(root: Path, modules: Path) -> Iterator[Path]:
    """A folder with the ``modules`` of an example, and what the sync needs beside them."""
    with TemporaryDirectory() as folder:
        for name, target in {"modules": modules, "schemas": root / "schemas"}.items():
            (Path(folder) / name).symlink_to(target)
        yield Path(folder)


def _lines(data: Any) -> list[str]:
    return json.dumps(data, indent=1, ensure_ascii=False, default=str).splitlines()


def differences(before: Mapping[str, list[str]], after: Mapping[str, list[str]]) -> Iterator[str]:
    """What is not the same, as the lines of a diff."""
    for name in sorted({*before, *after}):
        old, new = before.get(name, []), after.get(name, [])
        if name not in after or name not in before or old != new:
            both = name in before and name in after
            yield f"{name}: {'changed' if both else 'gone' if name in before else 'new'}"
            yield from difflib.unified_diff(old, new, "before", "after", lineterm="", n=2)


def described_by_itself(root: Path) -> State:
    """:func:`describe` with the code that is in ``root``."""
    paths = os.pathsep.join(str(root / folder) for folder in _CODE)
    done = subprocess.run(  # noqa: S603 this file, with the code of that state
        [sys.executable, str(Path(__file__).resolve()), "--describe", str(root)],
        env={**os.environ, "PYTHONPATH": paths},
        stdout=subprocess.PIPE,
        text=True,
        check=True,
    )
    state: State = json.loads(done.stdout)
    return state


def state_at(commit: str) -> State:
    """What the repository described at ``commit``."""
    with TemporaryDirectory() as folder:
        archive = Path(folder) / "tree.tar"
        root = Path(folder).resolve() / "tree"
        subprocess.run(  # noqa: S603 a commit that a developer names
            ["git", "archive", "-o", str(archive), commit],  # noqa: S607 git from PATH
            cwd=ROOT,
            check=True,
        )
        with tarfile.open(archive) as tree:
            tree.extractall(root, filter="data")
        return described_by_itself(root)


def main() -> int:
    """Compare a commit with the files as they are now."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("commit", nargs="?", default="origin/master")
    parser.add_argument("--describe", type=Path, help=argparse.SUPPRESS)
    options = parser.parse_args()
    if options.describe:
        json.dump(describe(options.describe), sys.stdout)
        return 0
    before, after = state_at(options.commit), described_by_itself(ROOT)
    if found := list(differences(before, after)):
        print("\n".join(found))
        return 1
    definitions = sum(name.endswith(": definition") for name in after)
    print(f"the same as at {options.commit}: {definitions} definitions, {len(after)} parts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
