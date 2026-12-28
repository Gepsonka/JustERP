"""What the API logs as a real uvicorn process (issue #403)."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import httpx
import pytest
import pytest_asyncio

pytestmark = pytest.mark.db

#: Generous: a loaded CI runner starts an interpreter slowly.
STARTUP_SECONDS = 60

#: The API refuses every token without these. Nothing is fetched: the test's
#: token is malformed.
AUTH = {
    "JWT_JWKS_URL": "https://auth.invalid/jwks",
    "JWT_AUD": "justerp",
    "JWT_ISS": "https://auth.invalid",
}

WEBSOCKET = {
    "Connection": "Upgrade",
    "Upgrade": "websocket",
    "Sec-WebSocket-Version": "13",
    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
}

APP = """
from collections.abc import AsyncIterator

import asyncpg
from erp_api.main import app
from fastapi.responses import StreamingResponse


def _row_error() -> asyncpg.PostgresError:
    error = asyncpg.NotNullViolationError("null value in column")
    error.detail = "Failing row contains (Jane Roe)."
    return error


@app.get("/t403/boom")
async def boom() -> None:
    raise _row_error()


@app.get("/t403/broken-stream")
async def broken_stream() -> StreamingResponse:
    async def chunks() -> AsyncIterator[bytes]:
        yield b"started"
        raise _row_error()

    return StreamingResponse(chunks())
"""


class ApiProcess:
    """``uvicorn`` serving the API, and everything it has written."""

    def __init__(self, process: asyncio.subprocess.Process) -> None:
        self.process = process
        self.log = ""
        self.base_url = ""

    async def logged(self, pattern: str) -> re.Match[str]:
        """Wait until a line matching ``pattern`` was written."""
        assert self.process.stdout is not None
        async with asyncio.timeout(STARTUP_SECONDS):
            while (match := re.search(pattern, self.log)) is None:
                line = await self.process.stdout.readline()
                assert line, f"the API ended early:\n{self.log}"
                self.log += line.decode(errors="replace")
        return match

    async def stop(self) -> str:
        """End the process and return its whole log."""
        if self.process.returncode is None:
            self.process.terminate()
        rest, _ = await self.process.communicate()
        self.log += rest.decode(errors="replace")
        return self.log


StartApi = Callable[..., Awaitable[ApiProcess]]


@pytest_asyncio.fixture
async def start_api(tmp_path: Path) -> AsyncIterator[StartApi]:
    (tmp_path / "t403_app.py").write_text(APP, encoding="utf-8")
    started: list[ApiProcess] = []

    async def start(level: str, auth: dict[str, str] = AUTH) -> ApiProcess:
        # Without the internal listener: its port belongs to the stack's own API.
        unset = ("ENGINE_INTERNAL_", "JWT_")
        env = {k: v for k, v in os.environ.items() if not k.startswith(unset)}
        process = await asyncio.create_subprocess_exec(
            *(sys.executable, "-m", "uvicorn", "t403_app:app"),
            *("--app-dir", str(tmp_path), "--host", "127.0.0.1", "--port", "0"),
            env={**env, **auth, "LOG_LEVEL": level, "PYTHONUNBUFFERED": "1"},
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        api = ApiProcess(process)
        started.append(api)
        api.base_url = (await api.logged(r"Uvicorn running on (http://\S+)"))[1]
        return api

    try:
        yield start
    finally:
        for api in started:
            await api.stop()


async def test_every_line_shows_once_and_without_request_data(start_api: StartApi) -> None:
    api = await start_api("INFO")
    async with httpx.AsyncClient(base_url=api.base_url) as client:
        await client.get("/health", params={"search": "jane@example.com"})
        rejected = await client.get("/api/v1/me", headers={"Authorization": "Bearer jane.s3cret"})
        assert rejected.status_code == 401
        # No such route: uvicorn refuses it, with a request line of its own.
        socket = await client.get("/socket", params={"search": "jane"}, headers=WEBSOCKET)
        assert socket.status_code == 403
        assert (await client.get("/t403/boom")).status_code == 500
    # A new connection: uvicorn closes the one of a failed request.
    async with httpx.AsyncClient(base_url=api.base_url) as client:
        with pytest.raises(httpx.RemoteProtocolError):
            await client.get("/t403/broken-stream")
    await api.logged("INFO: erp_core.metadata.compiler: listening for")
    log = await api.stop()

    for line in (
        "INFO: erp_core.metadata.compiler: listening for",
        "INFO: erp_core.deps: rejected bearer token",
        "Application startup complete",
        '"GET /health HTTP/1.1" 200',
        '"GET /t403/broken-stream HTTP/1.1" 200',
        '"WebSocket /socket" 403',
    ):
        assert log.count(line) == 1, f"{line}:\n{log}"
    # Two failed requests, two tracebacks: uvicorn does not repeat them.
    assert log.count("ERROR: erp_api.main: unhandled exception") == 2
    assert log.count("NotNullViolationError: null value in column") == 2
    for secret in ("jane", "Jane", "s3cret"):
        assert secret not in log


async def test_the_level_is_the_workers_variable(start_api: StartApi) -> None:
    api = await start_api("WARNING")
    async with httpx.AsyncClient(base_url=api.base_url) as client:
        await client.get("/api/v1/me", headers={"Authorization": "Bearer jane.s3cret"})
    log = await api.stop()

    assert '"GET /api/v1/me HTTP/1.1" 401' in log
    assert "INFO: erp_" not in log


async def test_a_missing_setting_is_named_at_warning(start_api: StartApi) -> None:
    api = await start_api("WARNING", auth={})
    async with httpx.AsyncClient(base_url=api.base_url) as client:
        response = await client.get("/api/v1/me", headers={"Authorization": "Bearer jane.s3cret"})
    log = await api.stop()

    assert response.status_code == 500
    assert log.count("ValueError: incomplete JWT configuration: set JWT_JWKS_URL") == 1


async def test_secrets_of_the_example_file_are_named_once(start_api: StartApi) -> None:
    api = await start_api("WARNING", auth={**AUTH, "S3_SECRET_KEY": "justerp-local-dev-only"})
    log = await api.stop()

    assert log.count("secrets from .env.example") == 1
    assert "S3_SECRET_KEY" in log
    assert "justerp-local-dev-only" not in log


def test_importing_the_api_leaves_logging_alone() -> None:
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import erp_api.main, logging\nassert not logging.getLogger().handlers",
        ],
        check=True,
        timeout=STARTUP_SECONDS,
    )
