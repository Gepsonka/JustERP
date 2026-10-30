"""Worker entrypoint (async jobs, outbox, pgmq)."""

from __future__ import annotations

import asyncio

from erp_worker.dispatcher import run_forever


async def run() -> None:
    await run_forever()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
