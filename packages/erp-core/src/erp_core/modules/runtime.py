"""Runtime module installs: Python requirements and system-library validation.

Build-time (``erp build``) installs a selected module's full locked closure
and its Debian system libraries into the backend image. Runtime (Platform
API install jobs) cannot install system libraries, so the job refuses with
a precise message when they are missing; pure-Python requirements are
installed into a module-specific directory on the module store that API and
worker processes add to ``sys.path`` during discovery (before any module
code loads), so the next rolling reload picks them up.

Safety rules for the child installer: only plain index requirements
(URL/VCS/path references are refused when read), ``--only-binary=:all:``
(no sdist build scripts run as the API user), ``--no-deps`` against the
locked closure (nothing resolves fresh from the index), ``--require-hashes``
from ``uv.lock``, a scrubbed environment (no ``DATABASE_URL``, tokens or
secrets), and ``sys.path.append`` (a module's transitive copy can never
shadow the platform's libraries).
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

from packaging.requirements import Requirement  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)
from packaging.utils import canonicalize_name  # pyright: ignore[reportMissingImports]  # provided by project venv (typed)

from erp_core.modules.pydeps import (
    LockPackage,
    read_module_requirements,
    render_requirements_txt,
    resolve_closure,
    workspace_python_names,
)
from erp_core.platform import is_valid_module_name

__all__ = [
    "ensure_module_store_on_sys_path",
    "install_python_requirements",
    "installer_env",
    "missing_python_packages",
    "missing_system_libraries",
    "module_lib_dir",
    "module_store_dir",
    "python_requirements_for_module",
    "remove_module_store_dir",
    "validate_runtime_install",
    "verify_python_imports",
]

logger = logging.getLogger(__name__)

#: Distribution prefixes the platform image always provides, applied on top
#: of the exact workspace member set (which is empty when no workspace root
#: is determinable, e.g. scratch dirs in tests). ``erp-*`` are platform
#: packages, ``justerp-module-*`` are fellow modules (wired via ``depends``,
#: never via pip), and ``justerp`` is the workspace root itself.
_PLATFORM_PREFIXES = ("erp-", "justerp-module-")


def module_store_dir() -> Path:
    """Directory holding runtime-installed module Python libs.

    ``JUSTERP_MODULE_STORE`` names the directory. API and worker must share
    it through a persistent volume (see the generated compose file and
    ``platform-api.md``): the API installs here, both processes read here,
    and a container replacement must not lose it. The default is a
    ``justerp-module-store`` directory in the platform temp dir, which is
    only suitable for single-process development.
    """
    override = os.environ.get("JUSTERP_MODULE_STORE")
    if override:
        return Path(override).expanduser()
    return Path(tempfile.gettempdir()) / "justerp-module-store"


def module_lib_dir(module: str) -> Path:
    """Per-module ``lib`` directory inside the module store.

    :raises ValueError: ``module`` is not a valid module name (checked
        before the name ever reaches the filesystem).
    """
    if not is_valid_module_name(module):
        raise ValueError(f"invalid module name: {module!r}")
    return module_store_dir() / module / "lib"


def _is_trusted_dir(path: Path) -> bool:
    """Whether ``path`` is safe to put on ``sys.path``.

    Never trust a world-writable ``/tmp`` (or any directory another user
    can write to): the store root and every module ``lib`` must be owned
    by this process's uid and closed to group/other writers.
    """
    try:
        stat = path.stat()
    except OSError:
        return False
    # Windows has no POSIX owner model (no os.geteuid, st_uid is always 0) and
    # reports every directory as writable by all, so the writer check below
    # never trusts a store there: Windows hosts skip the runtime libs.
    if hasattr(os, "geteuid") and stat.st_uid != os.geteuid():
        return False
    return not stat.st_mode & 0o022


def ensure_module_store_on_sys_path() -> list[str]:
    """Append every trusted ``<store>/*/lib`` to ``sys.path``.

    Appends (never inserts): a module's transitive copy of a library can
    never shadow the platform's own. Directories that are missing, not
    owned by this uid, or group/world-writable are skipped with a warning.
    Returns the added directories. Idempotent.
    """
    store = module_store_dir()
    if not store.is_dir():
        return []
    if not _is_trusted_dir(store):
        logger.warning(
            "module store %s is not trusted (owner/permissions): skipping runtime libs",
            store,
        )
        return []
    added: list[str] = []
    for lib in sorted(store.glob("*/lib")):
        if not lib.is_dir() or not _is_trusted_dir(lib):
            logger.warning("skipping untrusted module store entry %s", lib)
            continue
        entry = str(lib)
        if entry not in sys.path:
            sys.path.append(entry)
            added.append(entry)
    return added


def remove_module_store_dir(module: str) -> bool:
    """Drop a module's runtime-installed libraries (uninstall cleanup).

    Returns ``True`` when something was removed. Best-effort: missing
    directories are fine.
    """
    try:
        target = module_lib_dir(module)
    except ValueError:
        return False
    parent = target.parent
    if not parent.is_dir():
        return False
    shutil.rmtree(parent, ignore_errors=True)
    return True


def _platform_provided(name: str, workspace: set[str]) -> bool:
    """Whether distribution ``name`` ships with the platform image."""
    canonical = canonicalize_name(name)
    if canonical in workspace:
        return True
    return canonical == "justerp" or canonical.startswith(_PLATFORM_PREFIXES)


def python_requirements_for_module(modules_dir: Path, module: str) -> list[Requirement]:
    """Validated third-party ``project.dependencies`` for one module.

    Reads ``<modules_dir>/<module>/pyproject.toml`` (or
    ``backend/pyproject.toml``); returns [] when the module ships no Python
    package. Entries are parsed with :mod:`packaging` and URL/VCS/path
    references are refused; workspace siblings (``erp-core`` and friends,
    provided by the platform) are excluded. Raises :class:`ValueError`
    naming the file for anything invalid.
    """
    base = modules_dir / module
    if (
        not (base / "pyproject.toml").is_file()
        and not (base / "backend" / "pyproject.toml").is_file()
    ):
        return []
    try:
        reqs = read_module_requirements(base)
    except ValueError as exc:
        raise ValueError(f"Module '{module}': {exc}") from exc
    root = modules_dir.parent
    workspace: set[str] = set()
    if (root / "pyproject.toml").is_file():
        try:
            workspace = workspace_python_names(root)
        except Exception:
            workspace = set()
    return [req for req in reqs if not _platform_provided(req.name, workspace)]


def missing_python_packages(requirements: list[Requirement]) -> list[Requirement]:
    """Requirements the platform does not already provide.

    Uses the store-excluding lookup (see :func:`_installed_version`), so a
    library installed into ANOTHER module's store directory never counts:
    each module's directory stays self-contained, and uninstalling the
    other module cannot break this one. The version specifier is checked,
    not just presence.
    """
    missing: list[Requirement] = []
    for req in requirements:
        installed = _installed_version(req.name)
        if installed is None:
            missing.append(req)
            continue
        if req.specifier and not req.specifier.contains(installed, prereleases=True):
            missing.append(req)
    return missing


def _debian_package_installed(package: str) -> bool | None:
    """Whether a Debian package is installed, or ``None`` when dpkg is absent.

    Uses ``dpkg-query -W`` (present on Debian/Ubuntu images, absent on macOS
    dev machines and non-apt runtimes — callers then rely on the import and
    shared-library probes instead of refusing).
    """
    dpkg = shutil.which("dpkg-query")
    if dpkg is None:
        return None
    try:
        out = subprocess.run(  # noqa: S603 fixed argv built from trusted settings, no shell
            [dpkg, "-W", "-f=${Status}", package],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.returncode == 0 and "install ok installed" in (out.stdout or "")


def missing_system_libraries(
    *,
    debian: tuple[str, ...] = (),
    system_libraries: tuple[str, ...] = (),
) -> dict[str, list[str]]:
    """Missing system-level prerequisites for a runtime install.

    Returns ``{"debian": [...], "system_libraries": [...]}`` with only the
    missing entries (empty lists omitted). Debian checks use ``dpkg-query``
    when available; ``system_libraries`` uses ``ctypes.util.find_library``.
    Python imports are deliberately NOT checked here: they are installable,
    so they are a post-install verification (see :func:`verify_python_imports`),
    not a precondition — otherwise no runtime install with Python
    requirements could ever proceed.
    """
    from erp_core.modules.sysdeps import system_library_available

    missing_debian: list[str] = []
    for package in debian:
        if _debian_package_installed(package) is False:
            missing_debian.append(package)
        # ``None`` (no dpkg): cannot verify — the shared-library probe below
        # is the actionable signal on non-apt hosts.
    missing_libs = [name for name in system_libraries if not system_library_available(name)]
    result: dict[str, list[str]] = {}
    if missing_debian:
        result["debian"] = missing_debian
    if missing_libs:
        result["system_libraries"] = missing_libs
    return result


def validate_runtime_install(
    *,
    module: str,
    debian: tuple[str, ...] = (),
    system_libraries: tuple[str, ...] = (),
) -> None:
    """Refuse a runtime install when system libraries are missing.

    Raises :class:`ValueError` with a precise, actionable message naming the
    missing Debian packages / shared libraries and explaining that system
    libraries need a rebuild (``erp build`` with the module included).
    Python-only gaps are installable and do not raise here.
    """
    missing = missing_system_libraries(debian=debian, system_libraries=system_libraries)
    if not missing:
        return
    parts: list[str] = []
    if "debian" in missing:
        parts.append(f"Debian packages: {', '.join(missing['debian'])}")
    if "system_libraries" in missing:
        parts.append(f"shared libraries: {', '.join(missing['system_libraries'])}")
    detail = "; ".join(parts)
    raise ValueError(
        f"module {module!r} needs system libraries that are not installed ({detail}). "
        "System libraries cannot be installed at runtime: rebuild the backend image "
        f"with the module included (`erp build` installs {detail} for selected "
        "modules only) and roll out the new image."
    )


def verify_python_imports(
    module: str, names: tuple[str, ...], *, lib_dirs: tuple[str, ...] = ()
) -> None:
    """Fail when a declared Python import still does not import after install.

    Runs the import in a **subprocess** (``python -I`` with the module's
    store libraries prepended to ``sys.path``) under the scrubbed installer
    environment: a native binding that aborts on a missing system library
    kills that throwaway interpreter, not the API, and a slow import never
    blocks the event loop (callers run this off-loop). Raises
    :class:`ValueError` naming the import and the rebuild remedy.
    """
    env = installer_env()
    # ``python -I`` ignores PYTHONPATH, so the store libraries are passed as
    # argv and prepended to ``sys.path`` inside the throwaway interpreter.
    for name in names:
        if not isinstance(name, str) or not name:
            continue
        try:
            script = f"import sys\nsys.path[:0] = sys.argv[1:]\nimport {name}\n"
            proc = subprocess.run(  # noqa: S603 fixed argv built from trusted settings, no shell
                [sys.executable, "-I", "-c", script, *lib_dirs],
                capture_output=True,
                text=True,
                timeout=120,
                env=env,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            proc = None
        if proc is None or proc.returncode != 0:
            raise ValueError(
                f"module {module!r} installed its Python requirements but import "
                f"{name!r} still fails (it likely needs a system library): rebuild "
                "the backend image with the module included (`erp build` installs "
                "system libraries for selected modules only) and roll out the "
                "new image."
            )


_KEEP_EXACT = frozenset(
    {
        "PATH",
        "HOME",
        "TMPDIR",
        "TEMP",
        "TMP",
        "LANG",
        "LC_ALL",
        "LANGUAGE",
        "USER",
        "LOGNAME",
        "TZ",
        "NO_COLOR",
    }
)
_KEEP_PREFIXES = ("UV_", "PIP_", "LC_")
_KEEP_PROXY_SSL = frozenset(
    {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "NO_PROXY",
        "no_proxy",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "CURL_CA_BUNDLE",
        "REQUESTS_CA_BUNDLE",
    }
)


def installer_env() -> dict[str, str]:
    """Allow-listed environment for the child ``uv pip install`` process.

    Only locale, temporary directories, proxy/SSL configuration and
    ``UV_*``/``PIP_*`` index settings (including an operator-configured
    ``UV_INDEX_URL`` for private indexes) are passed through. Everything
    else — database URLs, tokens, passwords, signing keys, tenant
    configuration — is dropped. Combined with ``--only-binary=:all:``
    (no sdist build scripts ever execute), installer code can neither
    see nor exfiltrate platform secrets.
    """
    env: dict[str, str] = {}
    for key, value in os.environ.items():
        if key in _KEEP_EXACT or key in _KEEP_PROXY_SSL or key.startswith(_KEEP_PREFIXES):
            env[key] = value
    return env


def _installed_version(dist: str) -> str | None:
    """Installed version of ``dist``, or ``None`` when absent.

    Only distributions visible outside the module store count: a library
    installed by another module must never satisfy this module's closure,
    or uninstalling that module would silently break this one. Each
    module directory stays self-contained.
    """
    store = os.path.abspath(str(module_store_dir()))
    for entry in sys.path:
        if not entry or not os.path.isdir(entry):
            continue
        if os.path.abspath(entry) == store or os.path.abspath(entry).startswith(store + os.sep):
            continue
        found = _dist_version_in(entry, dist)
        if found is not None:
            return found
    return None


def _dist_version_in(path: str, dist: str) -> str | None:
    """Version of ``dist`` installed directly in ``path``, if any."""
    wanted = canonicalize_name(dist)
    try:
        entries = sorted(os.listdir(path))
    except OSError:
        return None
    for entry in entries:
        if not entry.endswith(".dist-info"):
            continue
        try:
            text = Path(path, entry, "METADATA").read_text(encoding="utf-8")
        except OSError:
            continue
        name = version = ""
        for line in text.splitlines():
            if line.startswith("Name: "):
                name = line[len("Name: ") :].strip()
            elif line.startswith("Version: "):
                version = line[len("Version: ") :].strip()
            if name and version:
                break
        if name and version and canonicalize_name(name) == wanted:
            return version
    return None


def _resolve_install_plan(
    module: str,
    pending: list[Requirement],
    lock: Mapping[str, LockPackage],
) -> dict[str, LockPackage]:
    """Locked closure for the missing requirements, minus what the platform provides.

    Distributions already installed at the locked version (outside the
    module store) are skipped; a different installed version is an
    environment drift that fails loudly instead of shadowing the platform.
    """
    try:
        closure = resolve_closure(
            [
                (
                    str(canonicalize_name(req.name)),
                    tuple(sorted({str(canonicalize_name(e)) for e in req.extras})),
                )
                for req in pending
            ],
            lock,
            where=f"Module '{module}'",
            specifiers={str(canonicalize_name(req.name)): req.specifier for req in pending},
            marker_envs=None,
        )
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc
    to_install: dict[str, LockPackage] = {}
    for canonical, entry in closure.items():
        installed = _installed_version(entry.name)
        if installed is None:
            to_install[canonical] = entry
        elif installed != entry.version:
            raise RuntimeError(
                f"module {module!r} needs {canonical}=={entry.version} but the "
                f"environment provides {installed}: rebuild the backend image "
                "(or re-sync the dev virtualenv) so it matches the platform lock"
            )
    return to_install


def _run_uv_install(
    module: str,
    target: Path,
    to_install: Mapping[str, LockPackage],
    *,
    python: str | None,
    uv: str,
    find_links: tuple[str, ...],
    no_index: bool,
) -> None:
    """Run ``uv pip install --target`` with pinned hashes and a scrubbed env."""
    # delete=False: the child process re-opens the file by name after we close it.
    with tempfile.NamedTemporaryFile(
        mode="w", suffix="-requirements.txt", delete=False
    ) as request_file:
        request_file.write(render_requirements_txt(to_install))
    request_name = request_file.name
    try:
        cmd = [
            uv,
            "pip",
            "install",
            "--python",
            python or sys.executable,
            "--target",
            str(target),
            "--only-binary=:all:",
            "--no-deps",
            "--require-hashes",
            "-r",
            request_name,
        ]
        for link in find_links:
            cmd.extend(["--find-links", link])
        if no_index:
            cmd.append("--no-index")
        try:
            proc = subprocess.run(  # noqa: S603 fixed argv built from trusted settings, no shell
                cmd,
                capture_output=True,
                text=True,
                timeout=600,
                env=installer_env(),
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"cannot install Python requirements for {module!r}: {exc}") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "uv pip install failed")[:2000]
            hint = ""
            lowered = detail.lower()
            # uv's real wording when a locked package has no wheel: "X has no
            # usable wheels" / "building from source is disabled".
            if (
                "no usable wheels" in lowered
                or "building from source is disabled" in lowered
                or "only-binary" in lowered
                or "no binary" in lowered
            ):
                hint = (
                    " (a locked package has no wheel for this platform: rebuild "
                    "the backend image so the dependency ships in it)"
                )
            raise RuntimeError(f"cannot install Python requirements for {module!r}: {detail}{hint}")
    finally:
        with contextlib.suppress(OSError):
            os.unlink(request_name)


def install_python_requirements(
    module: str,
    requirements: list[Requirement],
    *,
    lock: Mapping[str, LockPackage],
    python: str | None = None,
    uv_bin: str | None = None,
    find_links: tuple[str, ...] = (),
    no_index: bool = False,
) -> list[str]:
    """Install missing Python requirements into ``module_lib_dir``.

    Resolves the full locked closure of ``requirements`` (minus
    distributions already installed at the locked version, which the
    platform provides), then installs the remainder with ``uv pip install
    --target <lib> --python <venv> --only-binary=:all: --no-deps
    --require-hashes`` and a scrubbed environment. Verifies every
    installed distribution's ``dist-info`` afterwards.

    :param lock: Registry packages from the platform ``uv.lock``
        (see :func:`erp_core.modules.pydeps.parse_uv_lock`).
    :raises RuntimeError: uv is unavailable, the environment drifted from
        the lock, resolution fails, or verification fails.
    :returns: Canonical names of the installed distributions.
    """
    target = module_lib_dir(module)
    if not requirements:
        return []
    # Satisfied requirements never touch the lock or the network: the
    # platform already provides them. Only missing or specifier-violating
    # distributions resolve against the lock below.
    pending = missing_python_packages(requirements)
    if not pending:
        return []
    to_install = _resolve_install_plan(module, pending, lock)
    if not to_install:
        return []
    uv = uv_bin or shutil.which("uv")
    if uv is None:
        raise RuntimeError(
            f"cannot install Python requirements for {module!r}: the 'uv' binary "
            "is not available in this environment"
        )
    # The directory is created by us for our own use: mode 0755 regardless
    # of umask, so the store trust check accepts it afterwards.
    target.mkdir(parents=True, exist_ok=True, mode=0o755)
    with contextlib.suppress(OSError):
        os.chmod(target, 0o755)  # noqa: S103 the written entrypoint must be executable
    _run_uv_install(
        module,
        target,
        to_install,
        python=python,
        uv=uv,
        find_links=find_links,
        no_index=no_index,
    )
    _verify_target(target, to_install, module=module)
    # Make the fresh libraries importable in this process too, so the
    # post-install ``python_import`` check runs against what was installed.
    entry = str(target)
    if entry not in sys.path:
        sys.path.append(entry)
    return sorted(to_install)


def _verify_target(target: Path, installed: Mapping[str, LockPackage], *, module: str) -> None:
    """Check every installed distribution's ``dist-info`` in ``target``."""
    for canonical, entry in installed.items():
        if _dist_version_in(str(target), canonical) != entry.version:
            raise RuntimeError(
                f"module {module!r}: {canonical}=={entry.version} was not verified "
                f"in {target} after install"
            )
