"""The CI module import guard (issue #347): clean on the repository, loud on a violation."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "ci"))

import check_module_imports as guard  # noqa: E402


def _targets(source: str) -> list[str]:
    return [finding.target for finding in guard.check_source(source, "m.py")]


def test_repository_passes_the_guard() -> None:
    assert guard.main(["--root", str(ROOT)]) == 0


@pytest.mark.parametrize(
    ("source", "target"),
    [
        ("import erp_api", "erp_api"),
        ("import erp_api.main as app", "erp_api.main"),
        ("from erp_api.resource.read import read_document", "erp_api.resource.read"),
        ("from erp_api import registries", "erp_api"),
        ("def f():\n    from erp_api.main import create_app", "erp_api.main"),
        ("import importlib\nimportlib.import_module('erp_api.main')", "erp_api.main"),
        ("__import__('erp_api')", "erp_api"),
        ("from erp_core.permissions import _matching", "erp_core.permissions._matching"),
        ("from erp_core import _secret as public", "erp_core._secret"),
        ("from erp_core.data._impl import thing", "erp_core.data._impl"),
        ("import erp_core._private", "erp_core._private"),
    ],
)
def test_forbidden_imports_are_reported(source: str, target: str) -> None:
    assert _targets(source) == [target]


@pytest.mark.parametrize(
    "source",
    [
        "from erp_core.sdk import read_document, EngineHandle",
        "from erp_core.sdk.query import read_spec",
        "from erp_core import errors as _errors",
        "from erp_core.testing import create_app",
        "from erp_core import __version__",
        "from erp_apiary import honey",
        "from . import _local",
        "from erp_crm._internal import helper",
        "path = repo / 'apps' / 'api' / 'src' / 'erp_api'",
    ],
)
def test_public_kernel_and_module_imports_pass(source: str) -> None:
    assert _targets(source) == []


def test_a_planted_app_import_fails_the_scan(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Mutation proof: one ``erp_api`` import in a copied module test fails CI."""
    shutil.copytree(
        ROOT / "modules" / "crm",
        tmp_path / "modules" / "crm",
        ignore=shutil.ignore_patterns("node_modules", "__pycache__"),
    )
    victim = tmp_path / "modules" / "crm" / "tests" / "conftest.py"
    victim.write_text(
        victim.read_text(encoding="utf-8") + "\nfrom erp_api.main import create_app\n",
        encoding="utf-8",
    )

    assert guard.main(["--root", str(tmp_path)]) == 1
    report = capsys.readouterr().out
    assert "modules/crm/tests/conftest.py" in report
    assert "erp_api.main" in report
