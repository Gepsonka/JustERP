"""Let SIGTERM stop the worker while it is still importing (issue #399).

For PID 1, a container's only process, the kernel drops a signal that has no
handler, so ``docker stop`` during the imports would wait for SIGKILL. Nothing
is in hand yet: exiting at once is a clean stop.
:func:`erp_worker.main.run` later replaces this handler with the graceful one.

Importing the module installs the handler, so it stays the first import of
:mod:`erp_worker.main`. In any other process than PID 1 the default action
already ends the process, and nothing changes.
"""

from __future__ import annotations

import os
import signal
from types import FrameType


def _exit_at_once(_signum: int, _frame: FrameType | None) -> None:
    # Logging is not configured yet, and a plain write is safe in a handler.
    os.write(2, b"SIGTERM received while starting; exiting\n")
    os._exit(0)


if os.getpid() == 1:
    signal.signal(signal.SIGTERM, _exit_at_once)
