"""The log configuration of the API and the worker (issues #399, #403).

Each case runs in a fresh interpreter: logging is process-wide state.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap

import pytest

#: One line from each kind of logger the configuration treats differently.
_SAY = """
for name, level in [
    ("erp_worker.probe", "debug"),
    ("erp_worker.probe", "info"),
    ("erp_worker.probe", "warning"),
    ("httpx", "info"),
    ("weasyprint.progress", "info"),
    ("fontTools.subset", "info"),
    ("botocore.probe", "debug"),
    ("sse_starlette.sse", "debug"),
    ("httpx", "warning"),
]:
    getattr(logging.getLogger(name), level)("%s from %s", level, name)
"""


def _stderr(body: str, *, level: str | None = None) -> str:
    env = {key: value for key, value in os.environ.items() if key != "LOG_LEVEL"}
    if level is not None:
        env["LOG_LEVEL"] = level
    code = "import logging\n" + textwrap.dedent(body) + _SAY
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stderr


_CONFIGURE = "from erp_core.logs import configure_logging\nconfigure_logging()\n"


def test_info_lines_show_by_default_and_listed_libraries_stay_quiet() -> None:
    assert _stderr(_CONFIGURE).splitlines() == [
        "INFO: erp_worker.probe: info from erp_worker.probe",
        "WARNING: erp_worker.probe: warning from erp_worker.probe",
        "WARNING: httpx: warning from httpx",
    ]


def test_debug_does_not_open_up_the_quiet_libraries() -> None:
    log = _stderr(_CONFIGURE, level="debug")

    assert "DEBUG: erp_worker.probe: debug from erp_worker.probe" in log
    assert "info from httpx" not in log
    assert "debug from botocore.probe" not in log
    assert "debug from sse_starlette.sse" not in log


def test_the_level_can_be_raised() -> None:
    assert _stderr(_CONFIGURE, level="ERROR") == ""


@pytest.mark.parametrize("level", ["", " ", " info "])
def test_an_empty_level_is_the_default(level: str) -> None:
    assert "INFO: erp_worker.probe: info from erp_worker.probe" in _stderr(_CONFIGURE, level=level)


def test_an_unknown_level_stops_the_process() -> None:
    with pytest.raises(AssertionError, match="log_level"):
        _stderr(_CONFIGURE, level="chatty")


def test_a_program_that_set_up_logging_keeps_its_own() -> None:
    log = _stderr('logging.basicConfig(format="mine %(message)s")\n' + _CONFIGURE)

    assert "mine warning from erp_worker.probe" in log
    assert "INFO:" not in log


_LEAK = """
import asyncpg
error = asyncpg.NotNullViolationError("null value in column")
error.detail = "Failing row contains (Jane Roe)."
other = logging.StreamHandler()
other.setFormatter(logging.Formatter("other %(message)s"))
logging.getLogger("elsewhere").addHandler(other)  # as uvicorn has its own
try:
    try:
        raise error
    except asyncpg.PostgresError as exc:
        raise RuntimeError(f"import failed: {exc}") from exc
except RuntimeError as exc:
    logging.getLogger("elsewhere").warning("refused: %s", exc)
    logging.getLogger("elsewhere").exception("traceback:")
    logging.getLogger("elsewhere").error(exc)
    logging.getLogger("elsewhere").error("named: %(error)s", {"error": exc})
"""


def test_no_handler_shows_row_values_of_a_database_error() -> None:
    log = _stderr(_CONFIGURE + _LEAK)

    assert log.count("refused: import failed: null value in column") == 2
    assert log.count("named: import failed: null value in column") == 2
    assert log.count("ERROR: elsewhere: import failed: null value in column") == 1
    assert log.count("asyncpg.exceptions.NotNullViolationError: null value in column") == 2
    assert "Jane" not in log
