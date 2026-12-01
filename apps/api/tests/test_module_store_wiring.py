"""Module-store wiring: the store joins ``sys.path`` before entry points load.

``discover_modules()`` puts every trusted ``<store>/*/lib`` on ``sys.path``
before scanning the ``erp.modules`` entry-point group, so a runtime install
is importable after the next rolling restart with no rebuild. The API
(``import erp_api.main`` triggers discovery through ``create_app``) and the
worker (whose ``run()`` discovers first) share this choke point. Removing
the ``ensure`` call from discovery makes these tests fail.
"""

from __future__ import annotations

import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

# Windows hosts never trust a module store (no POSIX owners or mode bits).
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="store trust is POSIX-only")


def _write_probed_module(lib: Path, name: str = "probeorder") -> None:
    """A fake installed module exposing an ``erp.modules`` entry point."""
    package = lib / f"{name}_pkg"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(
        "from erp_core.modules.registration import Module\n"
        "\n"
        f"class ProbeOrderModule(Module):\n"
        f'    name = "{name}"\n'
        "\n"
        "\n"
        "module = ProbeOrderModule()\n",
        encoding="utf-8",
    )
    dist_info = lib / f"{name}_pkg-0.1.dist-info"
    dist_info.mkdir(parents=True, exist_ok=True)
    (dist_info / "METADATA").write_text(
        f"Metadata-Version: 2.1\nName: {name}-pkg\nVersion: 0.1\n", encoding="utf-8"
    )
    (dist_info / "entry_points.txt").write_text(
        f"[erp.modules]\n{name} = {name}_pkg:module\n", encoding="utf-8"
    )


@posix_only
def test_discover_modules_sees_store_entry_points(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Entry points installed into the store resolve through discovery."""
    from erp_core.modules.discovery import discover_modules

    store = tmp_path / "store"
    lib = store / "probeorder" / "lib"
    _write_probed_module(lib)
    monkeypatch.setenv("JUSTERP_MODULE_STORE", str(store))
    importlib.invalidate_caches()
    try:
        found = discover_modules()
        assert "probeorder" in found
        assert str(lib) in sys.path
    finally:
        if str(lib) in sys.path:
            sys.path.remove(str(lib))
        for loaded in [name for name in sys.modules if name.startswith("probeorder")]:
            sys.modules.pop(loaded, None)
        importlib.invalidate_caches()


@posix_only
def test_api_import_puts_store_on_sys_path(tmp_path: Path) -> None:
    """Importing the API makes a store-installed module discoverable.

    Runs in a subprocess so ``sys.path`` and the entry-point scan start
    clean: ``import erp_api.main`` must put the store on ``sys.path``
    before any module code loads (the reported bug was that it did not).
    """
    store = tmp_path / "store"
    lib = store / "probeorder" / "lib"
    _write_probed_module(lib)
    code = (
        "import sys\n"
        "import erp_api.main\n"
        f"assert {str(lib)!r} in sys.path, 'store lib missing from sys.path'\n"
        "from erp_core.modules.discovery import discover_modules\n"
        "found = discover_modules()\n"
        "assert 'probeorder' in found, sorted(found)\n"
        "print('STORE_WIRING_OK')\n"
    )
    env = dict(os.environ)
    env["JUSTERP_MODULE_STORE"] = str(store)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout[-2000:]}\nstderr={proc.stderr[-2000:]}"
    assert "STORE_WIRING_OK" in proc.stdout
