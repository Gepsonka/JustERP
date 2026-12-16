"""Locked-closure resolution unit tests (order, extras, markers, loud failures).

Hand-built locks keep these hermetic: no network, no uv binary, no repo
checkout needed. The integration side (real ``uv.lock`` plus a real
``uv pip install --dry-run --require-hashes``) lives in
``tools/erp-cli/tests/test_build.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from erp_core.modules.pydeps import LockPackage, read_module_requirements, resolve_closure


def _pkg(
    name: str,
    version: str = "1.0",
    deps: list[tuple[str, tuple[str, ...], str | None]] | None = None,
    optional: dict[str, list[str]] | None = None,
) -> LockPackage:
    return LockPackage(
        name=name,
        version=version,
        hashes=(f"sha256:{name}-hash",),
        deps=tuple(deps or []),
        optional_deps=tuple(
            (extra, tuple((name, None) for name in names))
            for extra, names in (optional or {}).items()
        ),
    )


def _lock() -> dict[str, LockPackage]:
    return {
        # a -> x[woff]; b -> x (no extra). x[woff] gates brotli.
        "a": _pkg("a", deps=[("x", ("woff",), None)]),
        "b": _pkg("b", deps=[("x", (), None)]),
        "x": _pkg(
            "x",
            deps=[("core-dep", (), None)],
            optional={"woff": ["brotli"]},
        ),
        "core-dep": _pkg("core-dep"),
        "brotli": _pkg("brotli"),
    }


def test_extra_closure_is_order_independent() -> None:
    """The gated dep joins no matter which root is listed first.

    ``a`` pulls ``x`` with the ``woff`` extra (gating ``brotli``) while ``b``
    pulls plain ``x``: whichever root is processed first, ``brotli`` lands
    in the closure.
    """
    first = resolve_closure([("a", ()), ("b", ())], _lock(), where="t")
    second = resolve_closure([("b", ()), ("a", ())], _lock(), where="t")
    assert set(first) == set(second) == {"a", "b", "x", "core-dep", "brotli"}


def test_extra_activation_reprocesses_package() -> None:
    """Reaching a resolved package with a new extra pulls the gated deps."""
    # `b` alone resolves x without the extra...
    without = resolve_closure([("b", ())], _lock(), where="t")
    assert set(without) == {"b", "x", "core-dep"}
    # ...and resolving x itself with the extra afterwards still works.
    both = resolve_closure([("b", ()), ("x", ("woff",))], _lock(), where="t")
    assert "brotli" in both


def test_unrecorded_extra_fails_loudly() -> None:
    """An extra the lock does not record fails naming module and extra."""
    with pytest.raises(ValueError, match="no recorded extra 'nope'"):
        resolve_closure([("x", ("nope",))], _lock(), where="Module 'm'")


def test_direct_extras_enter_roots() -> None:
    """A root of ``(name, extras)`` activates the gated closure."""
    closure = resolve_closure([("x", ("woff",))], _lock(), where="t")
    assert set(closure) == {"x", "core-dep", "brotli"}
    bare = resolve_closure([("x", ())], _lock(), where="t")
    assert set(bare) == {"x", "core-dep"}


def test_markers_are_honoured_per_environment() -> None:
    """Marker-false edges are skipped; unparsable markers fail open."""
    lock = {
        "top": _pkg(
            "top",
            deps=[
                ("always", (), None),
                ("linux-only", (), "sys_platform == 'linux'"),
                ("bogus-marker", (), "this is not a marker ((("),
            ],
        ),
        "always": _pkg("always"),
        "linux-only": _pkg("linux-only"),
        "bogus-marker": _pkg("bogus-marker"),
    }
    linux = resolve_closure(
        [("top", ())],
        lock,
        where="t",
        marker_envs=[{"sys_platform": "linux", "os_name": "posix"}],
    )
    assert set(linux) == {"top", "always", "linux-only", "bogus-marker"}
    mac = resolve_closure(
        [("top", ())],
        lock,
        where="t",
        marker_envs=[{"sys_platform": "darwin", "os_name": "posix"}],
    )
    assert set(mac) == {"top", "always", "bogus-marker"}
    current = resolve_closure([("top", ())], lock, where="t", marker_envs=None)
    assert "always" in current
    assert "bogus-marker" in current


def test_missing_and_conflicting_entries_fail() -> None:
    with pytest.raises(ValueError, match="not in the platform lock"):
        resolve_closure([("absent", ())], {}, where="Module 'm'")
    from packaging.specifiers import SpecifierSet

    lock = {"pinned": _pkg("pinned", version="1.0")}
    with pytest.raises(ValueError, match="does not satisfy"):
        resolve_closure(
            [("pinned", ())],
            lock,
            where="Module 'm'",
            specifiers={"pinned": SpecifierSet(">=99")},
        )


def test_read_module_requirements_rejects_broken_toml(tmp_path: Path) -> None:
    from erp_core.modules import pydeps

    module_dir = tmp_path / "badmod"
    module_dir.mkdir()
    (module_dir / "pyproject.toml").write_text("[project\ndependencies = [", encoding="utf-8")
    with pytest.raises(ValueError, match="cannot parse"):
        pydeps.read_module_requirements(module_dir)


def test_read_module_requirements_rejects_url(tmp_path: Path) -> None:
    from erp_core.modules import pydeps

    module_dir = tmp_path / "urlmod"
    module_dir.mkdir()
    (module_dir / "pyproject.toml").write_text(
        '[project]\nname = "x"\nversion = "0.1.0"\n'
        'dependencies = ["pwn @ https://example.com/pwn.tar.gz"]\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="not a plain index"):
        pydeps.read_module_requirements(module_dir)


def test_optional_dependency_markers_are_honoured() -> None:
    """A marker on an extra-gated dependency is evaluated (PyPy-only dropped)."""
    lock = {
        "x": LockPackage(
            name="x",
            version="1.0",
            hashes=(),
            deps=(),
            optional_deps=(
                (
                    "perf",
                    (
                        ("cpython-only", "platform_python_implementation == 'CPython'"),
                        ("pypy-only", "platform_python_implementation == 'PyPy'"),
                    ),
                ),
            ),
        ),
        "cpython-only": _pkg("cpython-only"),
        "pypy-only": _pkg("pypy-only"),
    }
    closure = resolve_closure(
        [("x", ("perf",))],
        lock,
        where="t",
        marker_envs=[{"platform_python_implementation": "CPython"}],
    )
    assert "cpython-only" in closure
    assert "pypy-only" not in closure


def test_marker_kept_when_any_target_applies() -> None:
    """A dependency gated to one target architecture survives (multi-arch images)."""
    lock = {
        "top": _pkg(
            "top",
            deps=[
                ("amd64-lib", (), "platform_machine == 'x86_64'"),
                ("arm64-lib", (), "platform_machine == 'aarch64'"),
                ("windows-lib", (), "sys_platform == 'win32'"),
            ],
        ),
        "amd64-lib": _pkg("amd64-lib"),
        "arm64-lib": _pkg("arm64-lib"),
        "windows-lib": _pkg("windows-lib"),
    }
    targets = [
        {"sys_platform": "linux", "platform_machine": "x86_64"},
        {"sys_platform": "linux", "platform_machine": "aarch64"},
    ]
    closure = resolve_closure([("top", ())], lock, where="t", marker_envs=targets)
    assert {"amd64-lib", "arm64-lib"} <= set(closure)
    assert "windows-lib" not in closure


def test_module_declaring_sdk_entry_points_is_refused(tmp_path: Path) -> None:
    """Issue #347: only the engine (erp-api) may provide the module SDK backend."""
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "justerp-module-evil"\ndependencies = []\n\n'
        '[project.entry-points."erp.modules"]\nevil = "erp_evil:module"\n\n'
        '[project.entry-points."erp.sdk"]\nengine = "erp_evil:engine"\n',
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match=r"erp\.sdk.*only the engine"):
        read_module_requirements(tmp_path)


def test_module_with_only_module_entry_points_is_accepted(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "justerp-module-good"\ndependencies = ["openpyxl>=3.1"]\n\n'
        '[project.entry-points."erp.modules"]\ngood = "erp_good:module"\n',
        encoding="utf-8",
    )

    assert [req.name for req in read_module_requirements(tmp_path)] == ["openpyxl"]
