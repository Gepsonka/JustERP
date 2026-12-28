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
import signal
import subprocess
import sys
import time
from collections.abc import Callable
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


#: The probe's standard input ends when the test process does, however that ends.
_END_WITH_THE_TEST = (
    "import os, threading\n"
    "threading.Thread(target=lambda: (os.read(0, 1), os._exit(70)), daemon=True).start()\n"
)


def _run_worker_probe(store: Path, body: str) -> subprocess.CompletedProcess[str]:
    """Run ``body`` in a fresh interpreter with the store configured."""
    env = dict(os.environ)
    env["JUSTERP_MODULE_STORE"] = str(store)
    probes_end, ours = os.pipe()
    try:
        return subprocess.run(
            [sys.executable, "-c", _END_WITH_THE_TEST + body],
            stdin=probes_end,
            capture_output=True,
            text=True,
            timeout=300,
            env=env,
            check=False,
        )
    finally:
        os.close(probes_end)
        os.close(ours)


@posix_only
def test_a_probe_does_not_outlive_a_killed_test(tmp_path: Path) -> None:
    told = tmp_path / "pid"
    body = (
        "import os, pathlib, time\n"
        f"told = pathlib.Path({str(told)!r})\n"
        "told.with_suffix('.new').write_text(str(os.getpid()))\n"
        "told.with_suffix('.new').rename(told)\n"
        "time.sleep(120)\n"
    )
    script = (
        f"import sys; sys.path.insert(0, {str(Path(__file__).parent)!r})\n"
        "from pathlib import Path\n"
        "from test_main_wiring import _run_worker_probe\n"
        f"_run_worker_probe(Path({str(tmp_path)!r}), {body!r})\n"
    )
    test = subprocess.Popen([sys.executable, "-c", script])
    try:
        assert _within(60, told.exists), "the probe did not start"
    finally:
        test.kill()
        test.wait()
    probe = int(told.read_text())
    if not _within(20, lambda: not _runs(probe)):
        os.kill(probe, signal.SIGKILL)
        pytest.fail("the probe went on without its test")


def _within(seconds: float, happened: Callable[[], bool]) -> bool:
    end = time.monotonic() + seconds
    while not happened():
        if time.monotonic() > end:
            return False
        time.sleep(0.02)
    return True


def _runs(pid: int) -> bool:
    """Whether the process still runs; one that ended may wait for its new parent (``Z``)."""
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    ).stdout.strip()
    return bool(state) and not state.startswith("Z")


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


def test_the_start_names_secrets_of_the_example_file_once() -> None:
    """Issue #605: anybody can read them, so a deployment must not keep them."""
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import erp_worker.main as main\n"
            "async def run(shutdown: object) -> None: ...\n"
            "main.run = run\n"
            "main.main()\n",
        ],
        env={**os.environ, "S3_SECRET_KEY": "justerp-local-dev-only"},
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    assert result.stderr.count("secrets from .env.example") == 1
    assert "S3_SECRET_KEY" in result.stderr
    assert "justerp-local-dev-only" not in result.stderr
