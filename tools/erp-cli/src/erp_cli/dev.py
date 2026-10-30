"""Developer runner: API + worker with reload, web app, one log stream (ARCH §9.10, §21).

``erp dev`` is the platform-contributor inner loop: it starts the API with
uvicorn reload, the worker, and the web app (``pnpm --filter @justerp/web
dev``) from the repo root, prefixes every line with the service name, and
stops everything on Ctrl+C. Each service can be skipped with
``--no-api`` / ``--no-worker`` / ``--no-web``.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import typer

from erp_cli.common import repo_root


async def _pump(stream: asyncio.StreamReader, prefix: str) -> None:
    while True:
        line = await stream.readline()
        if not line:
            return
        print(f"[{prefix}] {line.decode(errors='replace').rstrip()}", flush=True)


async def _run_services(services: list[tuple[str, list[str], Path]]) -> int:
    """Start services, stream prefixed logs, stop all when one exits or Ctrl+C hits."""
    procs: list[tuple[str, asyncio.subprocess.Process]] = []
    pumps: list[asyncio.Task[None]] = []
    env = {**os.environ, "PYTHONUNBUFFERED": "1"}
    for name, command, cwd in services:
        proc = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=cwd,
            env=env,
        )
        assert proc.stdout is not None
        pumps.append(asyncio.create_task(_pump(proc.stdout, name)))
        procs.append((name, proc))
    wait_by_task: dict[asyncio.Task[int], str] = {}
    try:
        for name, proc in procs:
            wait_by_task[asyncio.create_task(proc.wait())] = name
        done, pending = await asyncio.wait(set(wait_by_task), return_when=asyncio.FIRST_COMPLETED)
        code = 0
        first = "?"
        for task in done:
            code = int(task.result())
            first = wait_by_task[task]
        for task in pending:
            task.cancel()
        print(f"[erp] {first} exited with code {code}; stopping the rest", flush=True)
        return code
    finally:
        for _, proc in procs:
            if proc.returncode is None:
                proc.terminate()
        await asyncio.gather(*(proc.wait() for _, proc in procs))
        for pump in pumps:
            if not pump.done():
                pump.cancel()
        await asyncio.gather(*pumps, return_exceptions=True)


# Vite's default `localhost` binding listens on ::1 only, which leaves
# http://127.0.0.1:5173 unreachable. Binding the loopback IPv4 address keeps
# both working (browsers fall back from ::1 to 127.0.0.1 for `localhost`).
# 0.0.0.0 stays off the table: dev must never listen on a LAN interface.
WEB_HOST = "127.0.0.1"
WEB_PORT = 5173


def dev(
    api: bool = typer.Option(True, "--api/--no-api", help="Start the API with uvicorn reload"),
    worker: bool = typer.Option(True, "--worker/--no-worker", help="Start the worker"),
    web: bool = typer.Option(True, "--web/--no-web", help="Start the web app"),
    api_port: int = typer.Option(
        8000, "--api-port", envvar="API_PORT", help="API port (defaults to $API_PORT or 8000)"
    ),
) -> None:
    """Start API (reload) + worker + web app with prefixed logs; Ctrl+C stops all."""
    root = repo_root()
    services: list[tuple[str, list[str], Path]] = []
    if api:
        services.append(
            (
                "api",
                [
                    "uv",
                    "run",
                    "--package",
                    "erp-api",
                    "uvicorn",
                    "erp_api.main:app",
                    "--reload",
                    "--port",
                    str(api_port),
                ],
                root,
            )
        )
    if worker:
        services.append(
            (
                "worker",
                ["uv", "run", "--package", "erp-worker", "python", "-m", "erp_worker.main"],
                root,
            )
        )
    if web:
        # No `--` separator: pnpm forwards the flags straight into `vite`,
        # and vite treats everything after `--` as positional (the flags
        # would be silently ignored, binding ::1:5173 by default).
        services.append(
            (
                "web",
                [
                    "pnpm",
                    "--filter",
                    "@justerp/web",
                    "dev",
                    "--host",
                    WEB_HOST,
                    "--port",
                    str(WEB_PORT),
                ],
                root,
            )
        )
    if not services:
        raise typer.BadParameter("nothing to run: all of --no-api --no-worker --no-web given")
    print(
        f"[erp] web: http://{WEB_HOST}:{WEB_PORT} (also http://localhost:{WEB_PORT})",
        flush=True,
    )
    code = asyncio.run(_run_services(services))
    raise typer.Exit(code=code)
