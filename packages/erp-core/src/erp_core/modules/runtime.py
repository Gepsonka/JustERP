"""Runtime module installs: Python requirements and system-library validation (issue #253).

Build-time (``erp build``) installs a selected module's third-party Python
requirements (pinned from ``uv.lock``) and its Debian system libraries
(``system_dependencies: {debian: [...]}``) into the backend image. Runtime
(Platform API install jobs, ``ARCHITECTURE.md`` §9.15) cannot install system
libraries, so the job validates they are present and refuses with a precise
message otherwise; Python requirements are installed into a module-specific
directory on the module store that API/worker processes add to ``sys.path``
at the next rolling reload.

Limits (documented in ``apps/docs``): system libraries need a rebuild;
Python installs are per-module (no shared upgrade) and require a rolling
restart to take effect (entry points are discovered from ``sys.path``).
"""

from __future__ import annotations

import ctypes.util
import importlib.metadata
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

__all__ = [
    "ensure_module_store_on_sys_path",
    "install_python_requirements",
    "missing_python_packages",
    "missing_system_libraries",
    "module_lib_dir",
    "module_store_dir",
    "python_requirements_for_module",
    "validate_runtime_install",
]


def module_store_dir() -> Path:
    """Directory holding runtime-installed module Python libs (issue #253).

    ``JUSTERP_MODULE_STORE`` names the directory; the default is a
    ``justerp-module-store`` directory in the platform temp dir (mirrors
    ``erp_core.frontend.bundle_store_dir``). Each module gets
    ``<store>/<module>/lib`` on ``sys.path`` after a rolling reload.
    """
    override = os.environ.get("JUSTERP_MODULE_STORE")
    if override:
        return Path(override).expanduser()
    return Path(tempfile.gettempdir()) / "justerp-module-store"


def module_lib_dir(module: str) -> Path:
    """Per-module ``lib`` directory inside the module store (issue #253)."""
    return module_store_dir() / module / "lib"


def ensure_module_store_on_sys_path() -> list[str]:
    """Add every ``<store>/*/lib`` to ``sys.path`` (rolling reload picks it up).

    Returns the added directories (as strings). Idempotent: existing entries
    are skipped. API/worker processes call this at startup so a runtime
    install (which pip-installs into ``module_lib_dir``) is importable after
    the next rolling restart — no rebuild needed for pure-Python requirements.
    """
    store = module_store_dir()
    if not store.is_dir():
        return []
    added: list[str] = []
    for lib in sorted(store.glob("*/lib")):
        if not lib.is_dir():
            continue
        entry = str(lib)
        if entry not in sys.path:
            sys.path.insert(0, entry)
            added.append(entry)
    return added


def python_requirements_for_module(modules_dir: Path, module: str) -> list[str]:
    """Third-party ``project.dependencies`` for a runtime-installed module.

    Reads ``<modules_dir>/<module>/pyproject.toml`` (or
    ``backend/pyproject.toml``); returns [] when the module ships no Python
    package. Workspace siblings (``erp-core`` and friends, provided by the
    platform) are excluded — they are never installed at runtime.
    """
    import tomllib

    base = modules_dir / module
    for candidate in (base / "backend" / "pyproject.toml", base / "pyproject.toml"):
        if not candidate.is_file():
            continue
        try:
            data = tomllib.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            return []
        project = data.get("project")
        if not isinstance(project, dict):
            return []
        raw = project.get("dependencies", [])
        if not isinstance(raw, list):
            return []
        reqs = [str(item) for item in raw if isinstance(item, str) and str(item).strip()]
        # Workspace siblings are provided by the platform (issue #253).
        workspace = {
            "erp-core",
            "erp-api",
            "erp-worker",
            "erp-mcp",
            "erp-remote-sdk",
            "erp-bench",
            "erp-cli",
            "justerp",
        }
        filtered: list[str] = []
        for req in reqs:
            name = (
                req.strip()
                .split(";")[0]
                .strip()
                .split()[0]
                .split("[")[0]
                .strip()
                .lower()
                .replace("_", "-")
            )
            if name in workspace or name.startswith("justerp-module-") or name == "justerp":
                continue
            # erp-* workspace packages are platform-provided.
            if name.startswith("erp-"):
                continue
            filtered.append(req)
        return filtered
    return []


def missing_python_packages(requirements: list[str]) -> list[str]:
    """Requirements whose distribution is not installed (needs ``pip install``).

    Checks ``importlib.metadata.version`` (distribution installed), not imports:
    ``python-barcode`` provides ``barcode``, so import-name guessing would miss.
    Returns the requirement strings that are missing.
    """
    from packaging.requirements import Requirement

    missing: list[str] = []
    for raw in requirements:
        try:
            req = Requirement(raw)
        except Exception:
            continue
        try:
            importlib.metadata.version(req.name)
        except importlib.metadata.PackageNotFoundError:
            missing.append(raw)
    return missing


def _debian_package_installed(package: str) -> bool | None:
    """Whether a Debian package is installed, or ``None`` when dpkg is absent.

    Uses ``dpkg-query -W`` (present on Debian/Ubuntu images, absent on macOS
    dev machines and non-apt runtimes — callers then rely on the
    ``python_import``/``system_library`` probes instead of refusing).
    """
    dpkg = shutil.which("dpkg-query")
    if dpkg is None:
        return None
    try:
        out = subprocess.run(
            [dpkg, "-W", "-f=${Status}", package],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.returncode == 0 and "install ok installed" in (out.stdout or "")


def missing_system_libraries(
    *,
    debian: tuple[str, ...] = (),
    python_imports: tuple[str, ...] = (),
    system_libraries: tuple[str, ...] = (),
) -> dict[str, list[str]]:
    """Missing system-level prerequisites for a runtime install (issue #253).

    Returns ``{"debian": [...], "python_imports": [...], "system_libraries": [...]}``
    with only the missing entries (empty lists omitted). Debian checks use
    ``dpkg-query`` when available; ``python_import`` uses ``find_spec``
    (e.g. ``weasyprint`` fails without Pango); ``system_library`` uses
    ``ctypes.util.find_library`` (e.g. ``pango-1.0``).
    """
    missing_debian: list[str] = []
    for package in debian:
        installed = _debian_package_installed(package)
        if installed is False:
            missing_debian.append(package)
        # ``None`` (no dpkg): cannot verify — the python_import probe below
        # is the actionable signal on non-apt hosts.
    missing_imports: list[str] = []
    for name in python_imports:
        try:
            found = importlib.util.find_spec(name) is not None
        except Exception:
            found = False
        if not found:
            missing_imports.append(name)
    missing_libs: list[str] = []
    for name in system_libraries:
        try:
            found_lib = ctypes.util.find_library(name) is not None
        except Exception:
            found_lib = False
        if not found_lib:
            missing_libs.append(name)
    result: dict[str, list[str]] = {}
    if missing_debian:
        result["debian"] = missing_debian
    if missing_imports:
        result["python_imports"] = missing_imports
    if missing_libs:
        result["system_libraries"] = missing_libs
    return result


def validate_runtime_install(
    *,
    module: str,
    debian: tuple[str, ...] = (),
    python_imports: tuple[str, ...] = (),
    system_libraries: tuple[str, ...] = (),
) -> None:
    """Refuse a runtime install when system libraries are missing (issue #253).

    Raises :class:`ValueError` with a precise, actionable message naming the
    missing Debian packages / imports / libraries and explaining that system
    libraries need a rebuild (``erp build`` with the module included).
    Python-only gaps are installable and do not raise here — the job installs
    them into ``module_lib_dir``; this validates only what runtime cannot do.
    """
    # Deferred import: erp_core.platform.modules owns the job error type, and
    # importing it here would cycle at module load.
    missing = missing_system_libraries(
        debian=debian, python_imports=python_imports, system_libraries=system_libraries
    )
    if not missing:
        return
    parts: list[str] = []
    if "debian" in missing:
        parts.append(f"Debian packages: {', '.join(missing['debian'])}")
    if "python_imports" in missing:
        parts.append(
            f"Python packages needing system libraries: {', '.join(missing['python_imports'])}"
        )
    if "system_libraries" in missing:
        parts.append(f"shared libraries: {', '.join(missing['system_libraries'])}")
    detail = "; ".join(parts)
    raise ValueError(
        f"module {module!r} needs system libraries that are not installed ({detail}). "
        "System libraries cannot be installed at runtime: rebuild the backend image "
        f"with the module included (`erp build` installs {detail} for selected "
        "modules only) and roll out the new image."
    )


def install_python_requirements(module: str, requirements: list[str]) -> list[str]:
    """Pip-install missing Python requirements into ``module_lib_dir`` (issue #253).

    Returns the installed requirement strings (empty when nothing was missing).
    Each module gets its own ``<store>/<module>/lib`` so runtime installs never
    change the shared platform environment; API/worker processes add the store
    to ``sys.path`` at the next rolling reload (see
    :func:`ensure_module_store_on_sys_path`). Raises :class:`RuntimeError` with
    the pip output when installation fails.
    """
    pending = missing_python_packages(requirements)
    if not pending:
        return []
    target = module_lib_dir(module)
    target.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-m", "pip", "install", "--target", str(target), *pending]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"cannot install Python requirements for {module!r}: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "pip failed")[:2000]
        raise RuntimeError(
            f"cannot install Python requirements for {module!r} ({', '.join(pending)}): {detail}"
        )
    return pending
