"""Runtime module installs: validation, store provisioning and installs.

``validate_runtime_install`` refuses only what runtime cannot do (system
libraries); ``verify_python_imports`` runs after the pip step. Installs go
through the real ``uv`` binary into a hermetic target (hand-built wheel,
``--no-index`` plus ``--find-links``) — nothing here is mocked away.
"""

from __future__ import annotations

import hashlib
import importlib
import os
import sys
import zipfile
from pathlib import Path

import pytest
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
from packaging.requirements import Requirement

# The store trust checks read POSIX owners and mode bits; the fake installers are
# shell scripts. Windows hosts never trust a store, so these only run on POSIX.
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX owners, modes and sh")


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
    assert [r.name for r in missing_python_packages([Requirement("packaging<0")])] == ["packaging"]
    assert [
        r.name for r in missing_python_packages([Requirement("definitely-not-installed-xyz>=1")])
    ] == ["definitely-not-installed-xyz"]


def test_missing_system_libraries_reports_only_system_prerequisites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Python imports are installable at runtime, so they are never reported
    # here, even when the import would fail. PATH is emptied so no dpkg is
    # found and the test behaves the same with or without a system dpkg.
    monkeypatch.setenv("PATH", str(tmp_path))
    assert missing_system_libraries() == {}
    assert missing_system_libraries(debian=(), system_libraries=()) == {}
    assert missing_system_libraries(
        debian=("libpango-1.0-0",),
        system_libraries=("definitely-not-a-real-lib-xyz",),
    ) == {"system_libraries": ["definitely-not-a-real-lib-xyz"]}


def test_missing_system_libraries_shared_library() -> None:
    from erp_core.modules import sysdeps

    assert sysdeps.system_library_available("definitely-not-a-real-lib-xyz") is False
    assert missing_system_libraries(system_libraries=("definitely-not-a-real-lib-xyz",)) == {
        "system_libraries": ["definitely-not-a-real-lib-xyz"]
    }


def test_debian_check_without_dpkg_skips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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


def test_verify_python_imports(tmp_path: Path) -> None:
    verify_python_imports("printing", ("sys",))
    verify_python_imports("printing", ())
    with pytest.raises(ValueError, match=r"import .* still fails"):
        verify_python_imports("printing", ("definitely_not_a_real_module_xyz",))
    # The subprocess prepends the given lib dirs: a module importable only
    # from there resolves (this is the post-install store directory).
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "only_in_store.py").write_text("VALUE = 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="still fails"):
        verify_python_imports("printing", ("only_in_store",))
    verify_python_imports("printing", ("only_in_store",), lib_dirs=(str(lib),))


def test_verify_python_imports_survives_aborting_binding(tmp_path: Path) -> None:
    """A binding that kills the interpreter (not raises) cannot kill the caller: subprocess.

    The binding ends the process with ``os._exit`` (a native abort on a missing
    system library has the same effect on the caller) instead of ``os.abort()``:
    SIGABRT makes macOS ReportCrash show a "Python quit unexpectedly" dialog on
    every test run.
    """
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "aborting_binding.py").write_text("import os\nos._exit(134)\n", encoding="utf-8")
    with pytest.raises(ValueError, match="still fails"):
        verify_python_imports("printing", ("aborting_binding",), lib_dirs=(str(lib),))


def test_installer_env_is_allow_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only locale, proxy/SSL, index config and PATH-like keys reach the child."""
    monkeypatch.setenv("DATABASE_URL", "postgresql://owner:secret@db/x")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sekret")
    monkeypatch.setenv("MY_DSN", "postgres://x")
    monkeypatch.setenv("REDIS_URL", "redis://x")
    monkeypatch.setenv("RESEND_API_KEY", "re_123")
    monkeypatch.setenv("SMTP_PASS", "smtp-secret")
    monkeypatch.setenv("SENTRY_DSN", "https://x@sentry/y")
    monkeypatch.setenv("JUSTERP_MODULE_STORE", "/tmp/store")
    monkeypatch.setenv("UV_INDEX_URL", "https://index.example.com/simple")
    monkeypatch.setenv("SOME_RANDOM_UNRELATED_VAR", "1")
    env = installer_env()
    for leaked in (
        "DATABASE_URL",
        "SUPABASE_SERVICE_ROLE_KEY",
        "MY_DSN",
        "REDIS_URL",
        "RESEND_API_KEY",
        "SMTP_PASS",
        "SENTRY_DSN",
        "JUSTERP_MODULE_STORE",
        "SOME_RANDOM_UNRELATED_VAR",
    ):
        assert leaked not in env
    assert "PATH" in env
    # Private index configuration is the operator's explicit choice and stays.
    assert env["UV_INDEX_URL"] == "https://index.example.com/simple"
    assert not any("owner:secret" in value for value in env.values())


def _make_wheel(
    links_dir: Path,
    name: str = "probelib",
    version: str = "0.1",
    metadata_version: str | None = None,
) -> Path:
    """Hand-built pure-Python wheel (no network, no build backend).

    ``metadata_version`` defaults to ``version``; pass a different one to
    craft a wheel whose filename and METADATA disagree (tamper simulation).
    """
    reported = metadata_version if metadata_version is not None else version
    dist_info = f"{name}-{reported}.dist-info"
    wheel = links_dir / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as bundle:
        bundle.writestr(f"{name}/__init__.py", "MARKER = 'probe-ok'\n")
        bundle.writestr(
            f"{dist_info}/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {reported}\n",
        )
        bundle.writestr(
            f"{dist_info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        bundle.writestr(f"{dist_info}/RECORD", "")
    return wheel


def _lock_for(wheel: Path, name: str = "probelib", version: str = "0.1") -> dict[str, LockPackage]:
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    return {name: LockPackage(name=name, version=version, hashes=(f"sha256:{digest}",), deps=())}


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
    # No request file leaks into the installed lib directory.
    assert not (lib / "requirements.txt").exists()
    # The installer puts its own target on sys.path, so a post-install
    # import check sees what was just installed.
    assert str(lib) in sys.path
    try:
        module = importlib.import_module("probelib")
        assert module.MARKER == "probe-ok"
        verify_python_imports("probe", ("probelib",), lib_dirs=(str(lib),))
    finally:
        sys.modules.pop("probelib", None)
        if str(lib) in sys.path:
            sys.path.remove(str(lib))


def test_install_python_requirements_failure_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no index and no wheels, the real installer fails loudly."""
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    lock = {
        "probelib": LockPackage(
            name="probelib", version="0.1", hashes=("sha256:" + "a" * 64,), deps=()
        )
    }
    with pytest.raises(RuntimeError, match="probelib"):
        install_python_requirements(
            "probe",
            [Requirement("probelib>=0.1")],
            lock=lock,
            find_links=(str(tmp_path),),
            no_index=True,
        )


@posix_only
def test_install_passes_safety_flags_to_uv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A recording fake uv proves the child gets every safety flag, minus secrets."""
    import json as _json

    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    monkeypatch.setenv("DATABASE_URL", "postgresql://owner:secret@db/x")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "sekret")
    links = tmp_path / "links"
    links.mkdir()
    wheel = _make_wheel(links)
    lock = _lock_for(wheel)
    script = tmp_path / "fake-uv.sh"
    argv_log = tmp_path / "argv.json"
    env_log = tmp_path / "env.txt"
    script.write_text(
        "#!/bin/sh\n"
        f"python3 -c \"import json,sys; json.dump(sys.argv[1:], open('{argv_log}', 'w'))\" \"$@\"\n"
        f"env > {env_log}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    with pytest.raises(RuntimeError, match="was not verified"):
        # Exits 0 without installing: verification must refuse the job.
        install_python_requirements(
            "probe", [Requirement("probelib>=0.1")], lock=lock, uv_bin=str(script)
        )
    recorded = _json.loads(argv_log.read_text(encoding="utf-8"))
    for flag in ("--only-binary=:all:", "--no-deps", "--require-hashes", "--target"):
        assert flag in recorded, recorded
    child_env = env_log.read_text(encoding="utf-8")
    assert "DATABASE_URL" not in child_env
    assert "SUPABASE_SERVICE_ROLE_KEY" not in child_env
    assert "owner:secret" not in child_env


def test_install_python_requirements_tamper_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A wheel whose bytes do not match the locked hash is refused."""
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    links = tmp_path / "links"
    links.mkdir()
    wheel = _make_wheel(links)
    lock = _lock_for(wheel)
    wrong = dict(lock)
    wrong["probelib"] = LockPackage(
        name="probelib", version="0.1", hashes=("sha256:" + "0" * 64,), deps=()
    )
    with pytest.raises(RuntimeError, match="probelib"):
        install_python_requirements(
            "probe",
            [Requirement("probelib>=0.1")],
            lock=wrong,
            find_links=(str(links),),
            no_index=True,
        )


def test_verify_target_checks_dist_info(tmp_path: Path) -> None:
    """The post-install verifier reads METADATA, not filenames."""
    from erp_core.modules.runtime import _verify_target

    target = tmp_path / "lib"
    target.mkdir()
    dist_info = target / "probelib-0.1.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: probelib\nVersion: 0.1\n", encoding="utf-8"
    )
    lock = {"probelib": LockPackage(name="probelib", version="0.1", hashes=(), deps=())}
    _verify_target(target, lock, module="probe")
    bad_lock = {"probelib": LockPackage(name="probelib", version="0.2", hashes=(), deps=())}
    with pytest.raises(RuntimeError, match="was not verified"):
        _verify_target(target, bad_lock, module="probe")
    (dist_info / "METADATA").unlink()
    with pytest.raises(RuntimeError, match="was not verified"):
        _verify_target(target, lock, module="probe")


def test_install_rejects_unrecorded_extra(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An extra the lock does not record fails loudly, naming module and extra."""
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    lock = {
        "probelib": LockPackage(
            name="probelib", version="0.1", hashes=("sha256:" + "a" * 64,), deps=()
        )
    }
    with pytest.raises(RuntimeError, match=r"probelib.*no recorded extra 'nope'"):
        install_python_requirements("probe", [Requirement("probelib[nope]>=0.1")], lock=lock)


def test_install_sdist_only_package_hints_rebuild(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A locked package with no wheel fails with the rebuild hint (real uv text)."""
    import tarfile

    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    links = tmp_path / "links"
    links.mkdir()
    # A real sdist: --only-binary=:all: refuses it with "no usable wheels".
    source = tmp_path / "src" / "sdstprobe-1.0"
    (source / "sdstprobe").mkdir(parents=True)
    (source / "sdstprobe" / "__init__.py").write_text("MARKER = 'sdist'\n", encoding="utf-8")
    (source / "PKG-INFO").write_text(
        "Metadata-Version: 2.1\nName: sdstprobe\nVersion: 1.0\n", encoding="utf-8"
    )
    sdist = links / "sdstprobe-1.0.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        archive.add(source, arcname="sdstprobe-1.0")
    import hashlib as _hashlib

    lock = {
        "sdstprobe": LockPackage(
            name="sdstprobe",
            version="1.0",
            hashes=(f"sha256:{_hashlib.sha256(sdist.read_bytes()).hexdigest()}",),
            deps=(),
        )
    }
    from packaging.requirements import Requirement

    with pytest.raises(RuntimeError, match="rebuild the backend image"):
        install_python_requirements(
            "probe",
            [Requirement("sdstprobe==1.0")],
            lock=lock,
            find_links=(str(links),),
            no_index=True,
        )


def test_install_python_requirements_missing_uv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JUSTERP_MODULE_STORE", "/tmp/never-used-store-xyz")
    monkeypatch.setattr("shutil.which", lambda _name: None)
    lock = {
        "probelib": LockPackage(
            name="probelib", version="0.1", hashes=("sha256:" + "a" * 64,), deps=()
        )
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
    assert str(module_lib_dir("probe")) not in sys.path


def test_module_lib_dir_validates_name() -> None:
    with pytest.raises(ValueError, match="invalid module name"):
        module_lib_dir("../evil")
    with pytest.raises(ValueError, match="invalid module name"):
        module_lib_dir("")


def test_remove_module_store_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    assert remove_module_store_dir("ghost") is False
    assert remove_module_store_dir("../evil") is False
    lib = module_lib_dir("probe")
    lib.mkdir(parents=True)
    (lib / "x.py").write_text("x = 1\n", encoding="utf-8")
    assert remove_module_store_dir("probe") is True
    assert not (tmp_path / "store" / "probe").exists()


def _make_wheel_with_dep(
    links_dir: Path, name: str, version: str, requires: str, code: str
) -> Path:
    """Hand-built wheel whose METADATA declares a dependency."""
    import zipfile

    dist_info = f"{name}-{version}.dist-info"
    wheel = links_dir / f"{name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as bundle:
        bundle.writestr(f"{name}/__init__.py", code)
        bundle.writestr(
            f"{dist_info}/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\nRequires-Dist: {requires}\n",
        )
        bundle.writestr(
            f"{dist_info}/WHEEL",
            "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        bundle.writestr(f"{dist_info}/RECORD", "")
    return wheel


def test_installed_modules_are_self_contained(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B keeps working after A is uninstalled: no shared store dependencies.

    B requires zb which requires ya; A requires ya directly. Both installs
    land their own copy of ya, so removing A's directory cannot break B.
    """
    import hashlib as _hashlib
    import sys as _sys

    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    links = tmp_path / "links"
    links.mkdir()
    ya = _make_wheel(links, name="ya", version="1.0")
    zb = _make_wheel_with_dep(
        links,
        name="zb",
        version="1.0",
        requires="ya>=1",
        code="import ya\nMARKER = 'zb-ok:' + ya.MARKER\n",
    )
    lock = {
        "ya": LockPackage(
            name="ya",
            version="1.0",
            hashes=(f"sha256:{_hashlib.sha256(ya.read_bytes()).hexdigest()}",),
            deps=(),
        ),
        "zb": LockPackage(
            name="zb",
            version="1.0",
            hashes=(f"sha256:{_hashlib.sha256(zb.read_bytes()).hexdigest()}",),
            deps=(("ya", (), None),),
        ),
    }
    from packaging.requirements import Requirement

    assert install_python_requirements(
        "moda", [Requirement("ya>=1")], lock=lock, find_links=(str(links),), no_index=True
    ) == ["ya"]
    assert sorted(
        install_python_requirements(
            "modb", [Requirement("zb")], lock=lock, find_links=(str(links),), no_index=True
        )
    ) == ["ya", "zb"]
    lib_b = module_lib_dir("modb")
    assert (lib_b / "ya-1.0.dist-info").is_dir(), "B must carry its own copy of ya"
    assert remove_module_store_dir("moda") is True
    monkeypatch.syspath_prepend(str(lib_b))
    try:
        for cached in [name for name in list(_sys.modules) if name in ("zb", "ya")]:
            _sys.modules.pop(cached, None)
        importlib.invalidate_caches()
        loaded_zb = importlib.import_module("zb")
        assert loaded_zb.MARKER == "zb-ok:probe-ok"
    finally:
        for cached in [name for name in list(_sys.modules) if name in ("zb", "ya")]:
            _sys.modules.pop(cached, None)
        if str(lib_b) in _sys.path:
            _sys.path.remove(str(lib_b))
        importlib.invalidate_caches()


def test_direct_shared_library_is_installed_per_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two modules depending on the SAME library directly each get their own copy.

    The real case is ``import_export`` and ``reporting`` both importing
    ``openpyxl``. Module A installs ``probeya`` first; the installer appends
    A's lib to ``sys.path`` in this same process, so a store-blind
    "is it installed?" check would skip B's copy. B must still get its own.
    """
    import hashlib as _hashlib

    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(tmp_path / "store"))
    links = tmp_path / "links"
    links.mkdir()
    wheel = _make_wheel(links, name="probeya", version="1.0")
    lock = {
        "probeya": LockPackage(
            name="probeya",
            version="1.0",
            hashes=(f"sha256:{_hashlib.sha256(wheel.read_bytes()).hexdigest()}",),
            deps=(),
        )
    }
    from packaging.requirements import Requirement

    assert install_python_requirements(
        "moda", [Requirement("probeya>=1")], lock=lock, find_links=(str(links),), no_index=True
    ) == ["probeya"]
    # The install appended A's lib to sys.path (same process, before any restart).
    assert str(module_lib_dir("moda")) in sys.path

    # A direct requirement of the same distribution must still be "missing"
    # for B: another module's store directory never counts as installed.
    assert [req.name for req in missing_python_packages([Requirement("probeya>=1")])] == ["probeya"]
    assert install_python_requirements(
        "modb", [Requirement("probeya>=1")], lock=lock, find_links=(str(links),), no_index=True
    ) == ["probeya"]
    lib_b = module_lib_dir("modb")
    assert (lib_b / "probeya-1.0.dist-info").is_dir(), "B must carry its own probeya"

    if str(lib_b) in sys.path:
        sys.path.remove(str(lib_b))
    assert remove_module_store_dir("moda") is True
    monkeypatch.syspath_prepend(str(lib_b))
    try:
        sys.modules.pop("probeya", None)
        importlib.invalidate_caches()
        assert importlib.import_module("probeya").MARKER == "probe-ok"
    finally:
        sys.modules.pop("probeya", None)
        if str(lib_b) in sys.path:
            sys.path.remove(str(lib_b))
        importlib.invalidate_caches()


@posix_only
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


def test_ensure_module_store_rejects_untrusted_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A world-writable store root is skipped entirely (never trusted)."""
    import stat as stat_module

    store = tmp_path / "store"
    lib = store / "printing" / "lib"
    lib.mkdir(parents=True)
    store.chmod(0o777)
    assert bool(store.stat().st_mode & stat_module.S_IWOTH)
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(store))
    with caplog.at_level("WARNING"):
        assert ensure_module_store_on_sys_path() == []
    assert "not trusted" in caplog.text
    assert str(lib) not in sys.path


@posix_only
def test_debian_package_installed_branches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A fake dpkg-query covers the installed/missing parse (no dpkg needed)."""
    from erp_core.modules import runtime as runtime_module

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "dpkg-query"
    script.write_text(
        "#!/bin/sh\n"
        'if [ "$3" = "present-pkg" ]; then echo "install ok installed"; exit 0; fi\n'
        'echo "no packages found matching $3"; exit 1\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    assert runtime_module._debian_package_installed("present-pkg") is True
    assert runtime_module._debian_package_installed("absent-pkg") is False


def test_python_import_available_catches_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An import raising OSError (missing system lib) reports unavailable."""
    from erp_core.modules import sysdeps

    assert sysdeps.python_import_available("sys") is True
    assert sysdeps.python_import_available("definitely_not_a_real_module_xyz") is False
    broken = tmp_path / "broken_native.py"
    broken.write_text("raise OSError('libfoo.so: cannot open shared object')\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    try:
        assert sysdeps.python_import_available("broken_native") is False
    finally:
        sys.modules.pop("broken_native", None)


@posix_only
def test_ensure_module_store_skips_foreign_owned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A store owned by another uid is never trusted (uid check, not just mode)."""
    store = tmp_path / "store"
    lib = store / "printing" / "lib"
    lib.mkdir(parents=True)
    lib.chmod(0o755)
    store.chmod(0o755)
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(store))
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(store).st_uid + 1)
    with caplog.at_level("WARNING"):
        assert ensure_module_store_on_sys_path() == []
    assert "not trusted" in caplog.text
    assert str(lib) not in sys.path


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
