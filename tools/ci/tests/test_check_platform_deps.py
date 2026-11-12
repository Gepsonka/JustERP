"""Tests for the platform-leakage gate (ARCHITECTURE.md §9.11).

End-to-end through ``main()`` on fixture trees, plus focused
``run_check()`` cases with injected import maps (the alias path and the
shared-dependency path cannot rely on whatever happens to be installed).
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import sys
import tempfile
from pathlib import Path
from types import ModuleType

import pytest


def _load_script(name: str) -> ModuleType:
    path = Path(__file__).resolve().parents[1] / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


check = _load_script("check_platform_deps")


def _write_pyproject(path: Path, name: str, dependencies: list[str]) -> None:
    deps = ", ".join(f'"{dep}"' for dep in dependencies)
    path.write_text(
        f'[project]\nname = "{name}"\nversion = "0.1.0"\ndependencies = [{deps}]\n',
        encoding="utf-8",
    )


def _fixture_root(tmp_path: Path) -> Path:
    """Minimal workspace: one platform package plus one module."""
    root = tmp_path / "repo"
    (root / "packages" / "erp-core" / "src").mkdir(parents=True)
    (root / "apps" / "api" / "src").mkdir(parents=True)
    (root / "modules" / "printing" / "src").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "test-root"\nversion = "0.1.0"\n'
        '[tool.uv.workspace]\nmembers = ["packages/erp-core", "apps/api", "modules/printing"]\n',
        encoding="utf-8",
    )
    _write_pyproject(root / "packages" / "erp-core" / "pyproject.toml", "erp-core", [])
    _write_pyproject(root / "apps" / "api" / "pyproject.toml", "erp-api", ["erp-core"])
    return root


def _run_main(root: Path) -> int:
    old_argv = sys.argv
    sys.argv = ["check_platform_deps.py", "--root", str(root)]
    try:
        return int(check.main())
    finally:
        sys.argv = old_argv


def test_clean_platform_passes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A platform dep imported by platform code is clean, via ``main()``."""
    root = _fixture_root(tmp_path)
    _write_pyproject(root / "packages" / "erp-core" / "pyproject.toml", "erp-core", ["httpx>=0.27"])
    (root / "packages" / "erp-core" / "src" / "core.py").write_text(
        "import httpx\n", encoding="utf-8"
    )
    (root / "apps" / "api" / "src" / "api.py").write_text("x = 1\n", encoding="utf-8")
    (root / "modules" / "printing" / "src" / "sandbox.py").write_text("x = 1\n", encoding="utf-8")
    assert _run_main(root) == 0
    out = capsys.readouterr().out
    assert "0 violation(s)" in out


def test_module_only_import_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A platform dep imported only by a module fails, via ``main()``."""
    root = _fixture_root(tmp_path)
    _write_pyproject(root / "apps" / "api" / "pyproject.toml", "erp-api", ["jinja2>=3.1"])
    (root / "apps" / "api" / "src" / "api.py").write_text("x = 1\n", encoding="utf-8")
    (root / "modules" / "printing" / "src" / "sandbox.py").write_text(
        "from jinja2 import SandboxedEnvironment\n", encoding="utf-8"
    )
    assert _run_main(root) == 1
    out = capsys.readouterr().out
    assert "jinja2" in out
    assert "1 violation(s)" in out


def test_shared_dependency_is_clean() -> None:
    """A dep imported by both platform and module code is not a leak."""
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        (repo / "packages" / "erp-core" / "src").mkdir(parents=True)
        (repo / "modules" / "shop" / "src").mkdir(parents=True)
        (repo / "pyproject.toml").write_text(
            '[project]\nname = "t"\nversion = "0.1.0"\n'
            '[tool.uv.workspace]\nmembers = ["packages/erp-core", "modules/shop"]\n',
            encoding="utf-8",
        )
        _write_pyproject(
            repo / "packages" / "erp-core" / "pyproject.toml", "erp-core", ["httpx>=0.27"]
        )
        (repo / "packages" / "erp-core" / "src" / "core.py").write_text(
            "import httpx\n", encoding="utf-8"
        )
        (repo / "modules" / "shop" / "src" / "api.py").write_text(
            "import httpx\n", encoding="utf-8"
        )
        assert check.run_check(repo) == []


def test_alias_path_uses_installed_metadata() -> None:
    """``python-barcode`` (import ``barcode``) resolves through real metadata."""
    mapping = check._import_to_dists()
    assert "python-barcode" in mapping.get("barcode", set())


def test_alias_leak_is_flagged(tmp_path: Path) -> None:
    """A module-only lib whose import differs from its dist is still caught."""
    root = _fixture_root(tmp_path)
    _write_pyproject(root / "apps" / "api" / "pyproject.toml", "erp-api", ["python-barcode>=0.15"])
    (root / "apps" / "api" / "src" / "api.py").write_text("x = 1\n", encoding="utf-8")
    (root / "modules" / "printing" / "src" / "filters.py").write_text(
        "from barcode import Code128\n", encoding="utf-8"
    )
    injected = {"barcode": {"python-barcode"}}
    violations = check.run_check(root, injected)
    assert len(violations) == 1 and "python-barcode" in violations[0]


def test_tests_only_import_is_ignored(tmp_path: Path) -> None:
    """A module test client does not make a platform dep module-only."""
    root = _fixture_root(tmp_path)
    _write_pyproject(root / "packages" / "erp-core" / "pyproject.toml", "erp-core", ["httpx>=0.27"])
    (root / "packages" / "erp-core" / "src" / "core.py").write_text("x = 1\n", encoding="utf-8")
    tests_dir = root / "modules" / "printing" / "src" / "tests"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_client.py").write_text("import httpx\n", encoding="utf-8")
    assert check.run_check(root, {}) == []


def test_missing_metadata_fails_loudly(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without installed-package metadata the gate exits 2 instead of passing."""
    root = _fixture_root(tmp_path)

    def _boom() -> dict[str, list[str]]:
        raise RuntimeError("no metadata here")

    monkeypatch.setattr(importlib.metadata, "packages_distributions", _boom)
    old_argv = sys.argv
    sys.argv = ["check_platform_deps.py", "--root", str(root)]
    try:
        assert check.main() == 2
    finally:
        sys.argv = old_argv
    assert "project environment" in capsys.readouterr().err
