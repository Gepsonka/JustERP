"""The converter keeps every definition and every comment (issue #560)."""

from __future__ import annotations

import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
import yaml
from erp_core.definitions.loader import DefinitionFolders, load_definitions, module_folders

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from convert_definitions import KINDS, ROOT, convert, converted, notes_of

FILES = [
    (path, kind)
    for kind in KINDS
    for path in sorted(ROOT.glob(f"modules/*/metadata/{kind}/*.yaml"))
]
CONFIG = ROOT / "pyproject.toml"


@pytest.fixture(scope="module")
def python(tmp_path_factory: pytest.TempPathFactory) -> dict[Path, Path]:
    """Every YAML file of the repository in Python."""
    root = tmp_path_factory.mktemp("converted")
    written = {}
    for path, kind in FILES:
        module = path.parents[2].name
        target = root / module / "definitions" / f"{path.stem}.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(converted(path, KINDS[kind]), encoding="utf-8")
        written[path] = target
    return written


@pytest.mark.usefixtures("python")
def test_every_definition_stays_the_same(python: dict[Path, Path]) -> None:
    for code in {target.parent for target in python.values()}:
        module = code.parent.name
        before = load_definitions(module_folders(module, ROOT / "modules" / module))
        after = load_definitions(DefinitionFolders(module, code, code / "none"))
        for kind in ("entities", "tables", "patches"):
            old = {item.definition for item in getattr(before, kind)}
            assert old == {item.definition for item in getattr(after, kind)}, module


def test_the_files_are_formatted_and_typed(python: dict[Path, Path]) -> None:
    folder = str(next(iter(python.values())).parents[2])
    ruff = [sys.executable, "-m", "ruff", "format", "--check", "--config", str(CONFIG), folder]
    done = subprocess.run(ruff, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stdout


def _words(text: str) -> Counter[str]:
    return Counter(text.split())


def test_every_comment_is_kept(python: dict[Path, Path]) -> None:
    for path, target in python.items():
        source = target.read_text(encoding="utf-8")
        comments = " ".join(
            " ".join((*note.above, note.after)) for note in notes_of(path.read_text()).values()
        )
        found = " ".join(re.findall(r"# ?(.*)", source))
        docstring = source.replace('"""', " ")
        missing = _words(comments) - _words(f"{found} {docstring}")
        assert not missing, (path, missing)


def test_no_comment_is_overlooked() -> None:
    for path, _ in FILES:
        text = path.read_text(encoding="utf-8")
        lines = [line.split("#", 1)[1] for line in text.splitlines() if line.lstrip()[:1] == "#"]
        kept = Counter[str]()
        for note in notes_of(text).values():
            kept += _words(" ".join((*note.above, note.after)))
        missing = _words(" ".join(line for line in lines if "yaml-language" not in line)) - kept
        assert not missing, (path, missing)


YAML = """\
# yaml-language-server: $schema=x
# The first line,
# the second.
entity: Thing
module: shop
table: shop.thing
label: Thing
people_only: false # programs too
fields:
  # About the code.
  - name: code
    type: data
    label: Code
    description: "a # is no comment here"
    read_only: true # set by a hook
checks:
  # Never empty.
  - name: ck_thing_code
    expression: code <> ''
"""


def test_a_module_is_converted_in_place(tmp_path: Path) -> None:
    folders = module_folders("shop", tmp_path)
    entity = folders.metadata / "entities" / "thing.yaml"
    entity.parent.mkdir(parents=True)
    entity.write_text(YAML)
    assert [path.name for path in convert(folders)] == ["__init__.py", "thing.py"]
    assert not entity.parent.exists()
    assert (
        (folders.code / "thing.py").read_text()
        == '''\
from erp_core.definitions import Data, Entity


class Thing(Entity):
    """The first line,
    the second.
    """

    table = "shop.thing"
    people_only = False  # programs too

    # About the code.
    code = Data(read_only=True, description="a # is no comment here")  # set by a hook

    checks = {
        # Never empty.
        "ck_thing_code": "code <> ''",
    }
'''
    )
    [thing] = load_definitions(folders).entities
    assert thing.definition.to_json()["fields"] == yaml.safe_load(YAML)["fields"]
