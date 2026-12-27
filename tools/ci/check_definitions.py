"""Definition files only describe (ADR 0015).

A file in a ``definitions/`` folder holds classes and plain values. An import
of anything but ``erp_core.definitions``, a condition or a call of something
else would let a definition differ between two machines, or do something while
it is read. The rule itself is the loader's (``erp_core.definitions.purity``),
which refuses such a file at runtime too; this guard finds it in every module,
installed or not, before anything loads it. Run from the repository root::

    uv run python tools/ci/check_definitions.py
"""

from __future__ import annotations

import argparse
import ast
import sys
from collections.abc import Iterator
from pathlib import Path

from erp_core.definitions.purity import NO_FOLDERS, Names, impurities, names_of, unused_names

ROOT = Path(__file__).resolve().parents[2]

FOLDERS = (
    "packages/erp-core/src/erp_core/kernel/definitions",
    "modules/*/src/*/definitions",
    "modules/*/backend/src/*/definitions",
    "examples/*/modules/*/src/*/definitions",
)


def definition_files(root: Path) -> Iterator[Path]:
    """Every Python file below a definitions folder; the loader only reads its first level."""
    for pattern in FOLDERS:
        for folder in sorted(root.glob(pattern)):
            yield from sorted(folder.rglob("*.py"))


def scan(root: Path) -> list[str]:
    """Every violation as ``file:line: message``."""
    found = []
    folders: dict[Path, dict[str, Names]] = {}
    for path in definition_files(root):
        where = path.relative_to(root).as_posix()
        if path.parent.name != "definitions":
            found.append(f"{where}:1: {NO_FOLDERS}")
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        found += [f"{where}:{line}: {message}" for line, message in impurities(tree)]
        folders.setdefault(path.parent, {})[path.stem] = names_of(tree)
    for folder, files in folders.items():
        where = folder.relative_to(root).as_posix()
        found += [
            f"{where}/{file}.py:{line}: {message}" for file, line, message in unused_names(files)
        ]
    return found


def main(argv: list[str] | None = None) -> int:
    """Print every violation; exit 1 when there is one."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    root = parser.parse_args(argv).root
    problems = scan(root)
    for problem in problems:
        print(problem)
    if problems:
        print(f"\n{len(problems)} problem(s) in definition files (ADR 0015).", file=sys.stderr)
        return 1
    print(f"definition guard: {len(list(definition_files(root)))} file(s) only describe")
    return 0


if __name__ == "__main__":
    sys.exit(main())
