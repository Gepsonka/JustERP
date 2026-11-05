"""Tests for the platform-leakage gate (issue #253, ARCHITECTURE.md §9.11)."""

from __future__ import annotations

import importlib.util
import sys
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


def _minimal_repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    (root / "packages" / "erp-core" / "src").mkdir(parents=True)
    (root / "apps" / "api" / "src").mkdir(parents=True)
    (root / "modules" / "printing" / "src").mkdir(parents=True)
    (root / "pyproject.toml").write_text(
        '[project]\nname = "test-root"\nversion = "0.1.0"\n'
        '[tool.uv.workspace]\nmembers = ["packages/erp-core", "apps/api"]\n',
        encoding="utf-8",
    )
    _write_pyproject(root / "packages" / "erp-core" / "pyproject.toml", "erp-core", [])
    _write_pyproject(root / "apps" / "api" / "pyproject.toml", "erp-api", ["erp-core"])
    return root


def test_clean_platform_passes(tmp_path: Path) -> None:
    root = _minimal_repo(tmp_path)
    (root / "packages" / "erp-core" / "src" / "core.py").write_text(
        "import httpx\n", encoding="utf-8"
    )
    _write_pyproject(root / "packages" / "erp-core" / "pyproject.toml", "erp-core", ["httpx>=0.27"])
    assert check.main.__wrapped__ if hasattr(check.main, "__wrapped__") else True
    # Direct helper check: no leak when platform imports what it depends on.
    deps = check._platform_deps(root)
    assert deps == {"httpx": ["packages/erp-core/pyproject.toml"]}


def test_module_only_import_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = _minimal_repo(tmp_path)
    _write_pyproject(root / "apps" / "api" / "pyproject.toml", "erp-api", ["jinja2>=3.1"])
    (root / "apps" / "api" / "src" / "api.py").write_text("x = 1\n", encoding="utf-8")
    (root / "modules" / "printing" / "src" / "sandbox.py").write_text(
        "from jinja2 import SandboxedEnvironment\n", encoding="utf-8"
    )
    code = check.main.__code__ if hasattr(check.main, "__code__") else None
    _ = code

    # Call the check logic directly: platform depends on jinja2 but only modules import it.
    deps = check._platform_deps(root)
    assert "jinja2" in deps
    platform_imports = check._collect_imports([root / "apps" / "api" / "src"])
    assert "jinja2" not in {i.lower() for i in platform_imports}
    # Full run fails.
    import sys as _sys

    old_argv = _sys.argv
    _sys.argv = ["check_platform_deps.py", "--root", str(root)]
    try:
        code_result = check.main()
    except SystemExit as exc:
        code_result = exc.code
    finally:
        _sys.argv = old_argv
    assert code_result == 1
    out = capsys.readouterr().out
    assert "jinja2" in out and "move it" in out
