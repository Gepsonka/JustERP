"""Runtime module installs: system validation and module-store installs (issue #253).

Pure tests: no database needed. ``validate_runtime_install`` refuses with a
precise rebuild message when Debian packages / Python imports / shared
libraries are missing; ``install_python_requirements`` pip-installs missing
distributions into ``<store>/<module>/lib`` (mocked pip here) and
``ensure_module_store_on_sys_path`` makes them importable after a rolling
reload.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from erp_core.modules.runtime import (
    ensure_module_store_on_sys_path,
    install_python_requirements,
    missing_python_packages,
    missing_system_libraries,
    module_lib_dir,
    module_store_dir,
    python_requirements_for_module,
    validate_runtime_install,
)


def test_python_requirements_excludes_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module_dir = tmp_path / "printing"
    module_dir.mkdir()
    (module_dir / "pyproject.toml").write_text(
        '[project]\nname = "justerp-module-printing"\nversion = "0.1.0"\n'
        'dependencies = ["jinja2>=3.1", "erp-core", "python-barcode>=0.15"]\n',
        encoding="utf-8",
    )
    reqs = python_requirements_for_module(tmp_path, "printing")
    assert "jinja2>=3.1" in reqs and "python-barcode>=0.15" in reqs
    assert not any("erp-core" in req for req in reqs)
    assert python_requirements_for_module(tmp_path, "missing") == []


def test_missing_python_packages_detects_uninstalled() -> None:
    assert missing_python_packages(["definitely-not-a-real-dist-xyz>=1"]) != []
    # packaging ships with the platform (erp-core depends on it): never missing.
    assert missing_python_packages(["packaging>=24"]) == []


def test_missing_system_libraries_reports_all_kinds(monkeypatch: pytest.MonkeyPatch) -> None:
    # Debian check: pretend dpkg says the package is missing.
    monkeypatch.setattr("erp_core.modules.runtime._debian_package_installed", lambda _pkg: False)
    result = missing_system_libraries(
        debian=("libpango-1.0-0",),
        python_imports=("definitely_not_a_real_module_xyz",),
        system_libraries=("definitely-not-a-real-lib-xyz",),
    )
    assert result["debian"] == ["libpango-1.0-0"]
    assert result["python_imports"] == ["definitely_not_a_real_module_xyz"]
    assert result["system_libraries"] == ["definitely-not-a-real-lib-xyz"]
    # Present imports/libs report nothing (sys is always importable).
    assert missing_system_libraries(python_imports=("sys",)) == {}


def test_validate_runtime_install_refuses_with_rebuild_message() -> None:
    with pytest.raises(ValueError, match="rebuild the backend image"):
        validate_runtime_install(
            module="printing",
            debian=("libpango-1.0-0",),
            python_imports=("definitely_not_a_real_module_xyz",),
            system_libraries=(),
        )
    # Nothing missing: no error.
    validate_runtime_install(module="printing", debian=(), python_imports=("sys",))


def test_install_python_requirements_uses_module_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    calls: list[list[str]] = []

    class FakeProc:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd: list[str], **kwargs: object) -> FakeProc:
        calls.append(cmd)
        # Simulate pip creating the target dir.
        target = Path(cmd[cmd.index("--target") + 1])
        target.mkdir(parents=True, exist_ok=True)
        return FakeProc()

    monkeypatch.setattr("erp_core.modules.runtime.subprocess.run", fake_run)
    monkeypatch.setattr(
        "erp_core.modules.runtime.missing_python_packages",
        lambda reqs: list(reqs),
    )
    installed = install_python_requirements("printing", ["jinja2>=3.1"])
    assert installed == ["jinja2>=3.1"]
    assert calls and "--target" in calls[0]
    assert str(module_lib_dir("printing")) in calls[0]
    # Nothing missing: no pip call.
    monkeypatch.setattr("erp_core.modules.runtime.missing_python_packages", lambda reqs: [])
    assert install_python_requirements("printing", ["jinja2>=3.1"]) == []


def test_ensure_module_store_on_sys_path_adds_libs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "store"
    (store / "printing" / "lib").mkdir(parents=True)
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(store))
    import sys

    try:
        added = ensure_module_store_on_sys_path()
        assert added == [str(store / "printing" / "lib")]
        assert str(store / "printing" / "lib") in sys.path
        # Idempotent: second call adds nothing.
        assert ensure_module_store_on_sys_path() == []
    finally:
        for entry in added:
            if entry in sys.path:
                sys.path.remove(entry)
    assert module_store_dir() == store
