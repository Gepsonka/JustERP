"""Worker entrypoint (async jobs, outbox, pgmq)."""

from __future__ import annotations

import asyncio


async def run() -> None:
    # TODO: poll events.outbox / pgmq, run handlers
    await asyncio.sleep(0)


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
