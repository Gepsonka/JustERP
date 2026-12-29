"""The guard over definition files (``tools/ci/check_definitions.py``)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from check_definitions import definition_files, main, scan

GOOD = '''from erp_core.definitions import Data, Entity


class Thing(Entity):
    """A thing."""

    table = "shop.thing"

    code = Data()
'''


def _write(root: Path, name: str, text: str) -> None:
    path = root / "modules/shop/src/erp_shop/definitions" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_the_repository_only_describes() -> None:
    root = Path(__file__).resolve().parents[3]
    assert scan(root) == []
    assert any("webhooks" in path.parts for path in definition_files(root))


def test_a_violation_names_file_and_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "thing.py", GOOD)
    assert main(["--root", str(tmp_path)]) == 0
    _write(tmp_path, "thing.py", f"import os\n{GOOD}")
    assert main(["--root", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "modules/shop/src/erp_shop/definitions/thing.py:1: a definition only describes" in out


def test_a_folder_that_the_loader_skips_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, "more/thing.py", GOOD)
    assert "does not read folders" in scan(tmp_path)[0]


def test_a_field_that_lost_its_indentation_is_refused(tmp_path: Path) -> None:
    _write(tmp_path, "thing.py", f"{GOOD}\nDUE = Data()\nshared = 3\n")
    _write(tmp_path, "other.py", "from .thing import shared\n")
    [message] = scan(tmp_path)
    assert message.startswith(
        "modules/shop/src/erp_shop/definitions/thing.py:11: no definition file uses 'DUE'"
    )
