"""Runtime module installs: validation, store provisioning and installs.

``validate_runtime_install`` refuses only what runtime cannot do (system
libraries); ``verify_python_imports`` runs after the pip step. Installs go
through the real ``uv`` binary into a hermetic target (hand-built wheel,
``--no-index`` plus ``--find-links``) — nothing here is mocked away.
"""

from __future__ import annotations

import hashlib
import importlib
import sys
import zipfile
from pathlib import Path

import pytest
from packaging.requirements import Requirement

from erp_core.modules.pydeps import LockPackage
from erp_core.modules.runtime import (
    ensure_module_store_on_sys_path,
    install_python_requirements,
    installer_env,
    missing_python_packages,
    missing_system_libraries,
    module_lib_dir,
    module_store_dir,
    python_requirements_for_module,
    remove_module_store_dir,
    validate_runtime_install,
    verify_python_imports,
)


def _module_dir(tmp_path: Path, name: str, dependencies: list[str]) -> Path:
    base = tmp_path / name
    base.mkdir(parents=True, exist_ok=True)
    quoted = ", ".join(f'"{dep}"' for dep in dependencies)
    (base / "pyproject.toml").write_text(
        f'[project]\nname = "justerp-module-{name}"\nversion = "0.1.0"\n'
        f"dependencies = [{quoted}]\n",
        encoding="utf-8",
    )
    return tmp_path


def test_python_requirements_excludes_workspace(tmp_path: Path) -> None:
    modules = _module_dir(tmp_path, "printing", ["jinja2>=3.1", "erp-core", "python-barcode>=0.15"])
    reqs = python_requirements_for_module(modules, "printing")
    assert [req.name for req in reqs] == ["jinja2", "python-barcode"]
    assert all(isinstance(req, Requirement) for req in reqs)
    assert python_requirements_for_module(modules, "missing") == []


def test_python_requirements_rejects_url_vcs_and_path(tmp_path: Path) -> None:
    for raw in (
        "pwn @ https://example.com/pwn-1.0.tar.gz",
        "pwn2 @ git+https://example.com/pwn2.git",
        "pwn3 @ file:///tmp/pwn3",
    ):
        modules = _module_dir(tmp_path, "evil", [raw])
        with pytest.raises(ValueError, match="not a plain index"):
            python_requirements_for_module(modules, "evil")


def test_missing_python_packages_checks_specifier() -> None:
    # `packaging` ships with the platform: satisfied, missing, and drifted.
    assert missing_python_packages([Requirement("packaging>=1")]) == []
    assert [r.name for r in missing_python_packages([Requirement("packaging<0")])] == [
        "packaging"
    ]
    assert [r.name for r in missing_python_packages([Requirement("definitely-not-installed-xyz>=1")])] == [
        "definitely-not-installed-xyz"
    ]


def test_missing_system_libraries_ignores_python_imports() -> None:
    # Python imports are installable: never a precondition here.
    assert missing_system_libraries() == {}
    assert missing_system_libraries(debian=(), system_libraries=()) == {}


def test_missing_system_libraries_shared_library() -> None:
    from erp_core.modules import sysdeps

    assert sysdeps.system_library_available("definitely-not-a-real-lib-xyz") is False
    assert (
        missing_system_libraries(system_libraries=("definitely-not-a-real-lib-xyz",))
        == {"system_libraries": ["definitely-not-a-real-lib-xyz"]}
    )


def test_debian_check_without_dpkg_skips(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert missing_system_libraries(debian=("libpango-1.0-0",)) == {}


def test_validate_runtime_install_refuses_system_only() -> None:
    with pytest.raises(ValueError, match="rebuild the backend image"):
        validate_runtime_install(
            module="printing",
            debian=(),
            system_libraries=("definitely-not-a-real-lib-xyz",),
        )
    # Nothing missing: no error. Python imports are not preconditions.
    validate_runtime_install(module="printing", debian=(), system_libraries=())


def test_verify_python_imports() -> None:
    verify_python_imports("printing", ("sys",))
    verify_python_imports("printing", ())
    with pytest.raises(ValueError, match="import .* still fails"):
        verify_python_imports("printing", ("definitely_not_a_real_module_xyz",))


def test_installer_env_scrubs_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://owner:secret@db/x")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sekret")
    monkeypatch.setenv("JUSTERP_MODULE_STORE", "/tmp/store")
    env = installer_env()
    assert "DATABASE_URL" not in env
    assert "SUPABASE_SERVICE_ROLE_KEY" not in env
    assert "PATH" in env
    assert env["JUSTERP_MODULE_STORE"] == "/tmp/store"
    # The planted credential survives nowhere in the child environment.
    assert not any("owner:secret" in value for value in env.values())


def _make_wheel(links_dir: Path, name: str = "probelib", version: str = "0.1") -> Path:
    """Hand-built pure-Python wheel (no network, no build backend)."""
    dist_info = f"{name}-{version}.dist-info"
    wheel = links_dir / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as bundle:
        bundle.writestr(f"{name}/__init__.py", "MARKER = 'probe-ok'\n")
        bundle.writestr(
            f"{dist_info}/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
        )
        bundle.writestr(
            f"{dist_info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\n"
            "Tag: py3-none-any\n",
        )
        bundle.writestr(f"{dist_info}/RECORD", "")
    return wheel


def _lock_for(wheel: Path, name: str = "probelib", version: str = "0.1") -> dict[str, LockPackage]:
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    return {
        name: LockPackage(name=name, version=version, hashes=(f"sha256:{digest}",), deps=())
    }


def test_install_python_requirements_hermetic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real ``uv pip install --target`` into an isolated store (no mocks)."""
    monkeypatch.delenv("JUSTERP_MODULE_STORE", raising=False)
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    links = tmp_path / "links"
    links.mkdir()
    wheel = _make_wheel(links)
    lock = _lock_for(wheel)
    installed = install_python_requirements(
        "probe",
        [Requirement("probelib>=0.1")],
        lock=lock,
        find_links=(str(links),),
        no_index=True,
    )
    assert installed == ["probelib"]
    lib = module_lib_dir("probe")
    assert (lib / "probelib-0.1.dist-info" / "METADATA").is_file()
    monkeypatch.syspath_prepend(str(lib))
    try:
        module = importlib.import_module("probelib")
        assert module.MARKER == "probe-ok"
    finally:
        sys.modules.pop("probelib", None)


def test_install_python_requirements_failure_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no index and no wheels, the real installer fails loudly."""
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    lock = {
        "probelib": LockPackage(name="probelib", version="0.1", hashes=("sha256:aaa",), deps=())
    }
    with pytest.raises(RuntimeError, match="probelib"):
        install_python_requirements(
            "probe",
            [Requirement("probelib>=0.1")],
            lock=lock,
            find_links=(str(tmp_path),),
            no_index=True,
        )


def test_install_python_requirements_missing_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str("/tmp/never-used-store-xyz"))
    monkeypatch.setattr("shutil.which", lambda _name: None)
    lock = {
        "probelib": LockPackage(name="probelib", version="0.1", hashes=("sha256:aaa",), deps=())
    }
    with pytest.raises(RuntimeError, match="'uv' binary"):
        install_python_requirements("probe", [Requirement("probelib>=0.1")], lock=lock)


def test_install_python_requirements_skips_satisfied(tmp_path: Path) -> None:
    """Already-installed distributions are never reinstalled."""
    installed = install_python_requirements(
        "probe", [Requirement("packaging>=1")], lock={}, find_links=(), no_index=True
    )
    assert installed == []
    assert not module_lib_dir("probe").exists()


def test_install_python_requirements_drift_conflicts(tmp_path: Path) -> None:
    """An installed version outside the lock fails with a rebuild hint."""
    import importlib.metadata

    installed = importlib.metadata.version("packaging")
    assert installed != "0.0.1"
    lock = {"packaging": LockPackage(name="packaging", version="0.0.1", hashes=(), deps=())}
    # The requirement pins the locked version, but the environment has
    # something else: installing into the store could never take effect
    # (the venv wins), so fail with a rebuild hint instead of shadowing.
    with pytest.raises(RuntimeError, match="rebuild the backend image"):
        install_python_requirements("probe", [Requirement("packaging==0.0.1")], lock=lock)


def test_module_lib_dir_validates_name() -> None:
    with pytest.raises(ValueError, match="invalid module name"):
        module_lib_dir("../evil")
    with pytest.raises(ValueError, match="invalid module name"):
        module_lib_dir("")


def test_remove_module_store_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    assert remove_module_store_dir("ghost") is False
    assert remove_module_store_dir("../evil") is False
    lib = module_lib_dir("probe")
    lib.mkdir(parents=True)
    (lib / "x.py").write_text("x = 1\n", encoding="utf-8")
    assert remove_module_store_dir("probe") is True
    assert not (tmp_path / "store" / "probe").exists()


def test_ensure_module_store_on_sys_path_adds_libs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "store"
    (store / "printing" / "lib").mkdir(parents=True)
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(store))
    added: list[str] = []
    try:
        added = ensure_module_store_on_sys_path()
        assert added == [str(store / "printing" / "lib")]
        assert sys.path[-1] == str(store / "printing" / "lib")
        # Idempotent: a second call adds nothing.
        assert ensure_module_store_on_sys_path() == []
    finally:
        for entry in added:
            if entry in sys.path:
                sys.path.remove(entry)
    assert module_store_dir() == store


def test_ensure_module_store_skips_untrusted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import stat as stat_module

    store = tmp_path / "store"
    lib = store / "printing" / "lib"
    lib.mkdir(parents=True)
    lib.chmod(0o777)
    assert bool(lib.stat().st_mode & stat_module.S_IWOTH)
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(store))
    with caplog.at_level("WARNING"):
        assert ensure_module_store_on_sys_path() == []
    assert "skipping untrusted" in caplog.text.lower() or "not trusted" in caplog.text.lower()
    assert str(lib) not in sys.path
