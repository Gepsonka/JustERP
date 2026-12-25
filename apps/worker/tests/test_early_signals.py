"""SIGTERM while the worker is still importing, as PID 1 (issue #399)."""

from __future__ import annotations

import signal
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals only")

#: A stand-in for a container's only process: the kernel drops a signal such a
#: process does not handle, which SIG_IGN does here. The worker's imports then
#: stall on the first module of the engine.
_PID_1_STUCK_IMPORTING = """
import importlib.abc, os, signal, sys, time

os.getpid = lambda: 1
signal.signal(signal.SIGTERM, signal.SIG_IGN)


class Stall(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name == "erp_core":
            print("importing", flush=True)
            time.sleep(600)


sys.meta_path.insert(0, Stall())
import erp_worker.main
"""


def test_sigterm_during_the_imports_ends_a_pid_1_worker() -> None:
    process = subprocess.Popen(
        [sys.executable, "-c", _PID_1_STUCK_IMPORTING],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline() == "importing\n"
        process.send_signal(signal.SIGTERM)
        _, stderr = process.communicate(timeout=30)
    finally:
        process.kill()
        process.wait()

    assert process.returncode == 0, stderr
    assert "SIGTERM received while starting" in stderr


def test_any_other_process_keeps_the_default_action() -> None:
    code = (
        "import signal\nimport erp_worker.main\n"
        "assert signal.getsignal(signal.SIGTERM) is signal.SIG_DFL\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, timeout=120
    )
    assert result.returncode == 0, result.stderr[-2000:]
