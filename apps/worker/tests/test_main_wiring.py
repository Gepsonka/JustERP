"""Worker wiring: the module store joins ``sys.path`` before discovery.

``erp_worker.main.run()`` calls ``discover_modules()`` first, which is the
single choke point that appends every trusted ``<store>/*/lib`` to
``sys.path`` before scanning entry points. A runtime-installed module is
therefore importable after the next rolling restart with no rebuild — the
same guarantee the API gets from ``create_app()``.

Both tests run the worker entrypoint in a subprocess with a stubbed
``run_forever*`` so the loops never start (no database needed).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

# Windows hosts never trust a module store (no POSIX owners or mode bits).
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="store trust is POSIX-only")


def _write_store_module(store: Path, name: str = "workerprobe") -> Path:
    """A fake installed module exposing an ``erp.modules`` entry point."""
    lib = store / name / "lib"
    package = lib / f"{name}_pkg"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(
        "from erp_core.modules.registration import Module\n"
        "\n"
        "class WorkerProbeModule(Module):\n"
        f'    name = "{name}"\n'
        "\n"
        "\n"
        "module = WorkerProbeModule()\n",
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
    return lib


def _run_worker_probe(store: Path, body: str) -> subprocess.CompletedProcess[str]:
    """Run ``body`` in a fresh interpreter with the store configured."""
    env = dict(os.environ)
    env["JUSTERP_MODULE_STORE"] = str(store)
    return subprocess.run(
        [sys.executable, "-c", body],
        capture_output=True,
        text=True,
        timeout=300,
        env=env,
        check=False,
    )


@posix_only
def test_worker_discovery_sees_store_entry_points(tmp_path: Path) -> None:
    """``discover_modules()`` (the worker's first step) finds store entry points."""
    store = tmp_path / "store"
    lib = _write_store_module(store)
    body = (
        "import sys\n"
        "from erp_core.modules.discovery import discover_modules\n"
        "found = discover_modules()\n"
        f"assert {str(lib)!r} in sys.path, 'store lib missing from sys.path'\n"
        "assert 'workerprobe' in found, sorted(found)\n"
        "print('WORKER_DISCOVERY_OK')\n"
    )
    proc = _run_worker_probe(store, body)
    assert proc.returncode == 0, f"stdout={proc.stdout[-2000:]}\nstderr={proc.stderr[-2000:]}"
    assert "WORKER_DISCOVERY_OK" in proc.stdout


@posix_only
def test_worker_run_registers_store_module(tmp_path: Path) -> None:
    """``erp_worker.main.run()`` registers a module that lives in the store.

    The worker loops are stubbed out (no database): the test asserts the
    entry point was discovered and registered before anything else ran.
    """
    store = tmp_path / "store"
    _write_store_module(store, name="workerrunnerprobe")
    body = (
        "import asyncio\n"
        "import erp_worker.main as main\n"
        "registered = []\n"
        "\n"
        "async def fake_register(entries, **kwargs):\n"
        "    registered.extend(sorted(entries))\n"
        "    class Result:\n"
        "        event_handlers = {}\n"
        "        jobs_registry = None\n"
        "        schedules = None\n"
        "        features = services = None\n"
        "        manifests = {}\n"
        "    return Result()\n"
        "\n"
        "async def no_listener():\n"
        "    return None\n"
        "\n"
        "async def no_loop(*args, **kwargs):\n"
        "    await asyncio.sleep(0)\n"
        "\n"
        "main.register_modules = fake_register\n"
        "main._run_meta_listener = no_listener\n"
        "main.run_forever = no_loop\n"
        "main.run_forever_runner = no_loop\n"
        "main.run_forever_scheduler = no_loop\n"
        "main.run_forever_index_builder = no_loop\n"
        "main.run_forever_cleanup = no_loop\n"
        "asyncio.run(main.run())\n"
        "assert 'workerrunnerprobe' in registered, registered\n"
        "print('WORKER_RUN_OK')\n"
    )
    proc = _run_worker_probe(store, body)
    assert proc.returncode == 0, f"stdout={proc.stdout[-2000:]}\nstderr={proc.stderr[-2000:]}"
    assert "WORKER_RUN_OK" in proc.stdout


def test_importing_the_worker_leaves_logging_alone(tmp_path: Path) -> None:
    result = _run_worker_probe(
        tmp_path, "import erp_worker.main, logging\nassert not logging.getLogger().handlers"
    )

    assert result.returncode == 0, result.stderr[-2000:]
