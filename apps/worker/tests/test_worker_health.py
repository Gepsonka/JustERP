"""What a worker says about its health, and to whom (issue #487)."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from erp_worker.database import Database
from erp_worker.health import answering

DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
EXAMPLE = Path(__file__).resolve().parents[3] / ".env.example"
#: Only a hang takes this long, also on a busy machine.
PATIENCE = 90

#: The whole worker. The four queues are shared, so it asks the database but takes
#: no message of others, and it has no schedule and no tenant with events.
WORKER_PROGRAM = """
import functools, uuid
from erp_core import queue
from erp_core.jobs import ScheduleRegistry
from erp_worker import main

async def no_messages(connection, name, **asked):
    await connection.fetchval("SELECT 1")
    return []

async def no_job(connection, name, **asked):
    await connection.fetchval("SELECT 1")

queue.read, queue.claim_in_turn = no_messages, no_job
main.get_schedules = ScheduleRegistry
main.run_forever = functools.partial(main.run_forever, tenant_ids=[uuid.uuid4()])
main.main()
"""


def _ready(port: int) -> int:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/ready", timeout=4) as answer:
            return int(answer.status)
    except urllib.error.HTTPError as refused:
        return refused.code


async def test_every_change_of_ready_is_logged_once_with_its_reason(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An operator with an unhealthy worker finds out why in its log."""
    caplog.set_level(logging.INFO, logger="erp_worker.health")
    database = Database()

    async def said_after_asking_twice(port: int) -> list[tuple[str, str]]:
        caplog.clear()
        for _ in range(2):
            await asyncio.to_thread(_ready, port)
        return [(record.levelname, record.getMessage()) for record in caplog.records]

    async with answering(database, 0) as port:
        assert port
        assert await said_after_asking_twice(port) == [
            ("WARNING", "/ready answers 503: no loop has started yet")
        ]
        queue = database.link("queue long", asyncio.Event())
        scheduler = database.link("scheduler", asyncio.Event())
        queue.reached()
        scheduler.reached()
        assert await said_after_asking_twice(port) == [
            ("INFO", "/ready answers 200: every loop has the database")
        ]
        queue.lost(ConnectionRefusedError("refused by the test"))
        ((level, text),) = await said_after_asking_twice(port)
        assert level == "WARNING"
        assert "queue long: " in text
        assert "refused by the test" in text
        assert "scheduler" not in text


def test_a_loop_that_has_not_asked_yet_is_named() -> None:
    database = Database()
    database.link("scheduler", asyncio.Event())
    assert database.why_not_reached == "scheduler: has not asked the database yet"


@pytest.mark.db
async def test_a_worker_with_the_values_of_the_example_file_gets_ready() -> None:
    """The quick start's worker: every setting of the file but the database's address."""
    example = dict(
        re.findall(r"^([A-Z][A-Z0-9_]*)=(.*)$", EXAMPLE.read_text("utf-8"), re.MULTILINE)
    )
    assert "WORKER_POOL_MAX_SIZE" in example
    worker = await asyncio.create_subprocess_exec(
        *(sys.executable, "-c", WORKER_PROGRAM),
        env={
            **{name: value for name, value in os.environ.items() if not name.startswith("WORKER_")},
            **example,
            "DATABASE_URL": DSN,
            "WORKER_HEALTH_PORT": "0",
            "LOG_LEVEL": "INFO",
        },
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.PIPE,
    )
    assert worker.stderr is not None
    log = ""
    try:
        async with asyncio.timeout(PATIENCE):
            while (found := re.search(r"answering /health and /ready on port (\d+)", log)) is None:
                line = await worker.stderr.readline()
                assert line, log
                log += line.decode()
            while (answer := await asyncio.to_thread(_ready, int(found[1]))) != 200:
                assert answer == 503
                await asyncio.sleep(0.2)
            while "/ready answers 200" not in log:
                log += (await worker.stderr.readline()).decode()
            worker.terminate()
            rest = (await worker.communicate())[1]
    finally:
        if worker.returncode is None:
            worker.kill()
            await worker.wait()
    log += rest.decode()
    assert "Traceback" not in log
    assert "ERROR" not in log
