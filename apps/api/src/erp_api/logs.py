"""The API's log output (issue #403): the shared setup, beside uvicorn's own lines.

Uvicorn configures its own loggers and does not pass their records on, so its
server and request lines keep their format and nothing is logged twice.
"""

from __future__ import annotations

import logging
from typing import Final

from erp_core.logs import configure_logging

__all__ = ["configure_api_logging", "log_unhandled"]

#: Set on an exception that :func:`log_unhandled` has logged.
_LOGGED: Final = "_logged_by_the_api"


def configure_api_logging() -> None:
    """Set up logging for the process that serves the API."""
    configure_logging()
    logging.getLogger("uvicorn.access").addFilter(_without_query)
    logging.getLogger("uvicorn.error").addFilter(_without_query)
    logging.getLogger("uvicorn.error").addFilter(_not_logged_yet)


def log_unhandled(log: logging.Logger, exc: Exception) -> None:
    """Log an unhandled exception; uvicorn, which gets it next, stays silent."""
    log.error("unhandled exception", exc_info=exc)
    exc.__dict__[_LOGGED] = True


def _without_query(record: logging.LogRecord) -> bool:
    """Cut the query string off a request line: it holds filters and search terms."""
    match record.args:
        case (client, method, str(path), version, status):
            record.args = (client, method, path.partition("?")[0], version, status)
        case (client, str(path), *status) if '"WebSocket %s"' in str(record.msg):
            record.args = (client, path.partition("?")[0], *status)
    return True


def _not_logged_yet(record: logging.LogRecord) -> bool:
    error = record.exc_info[1] if record.exc_info else None
    return error is None or _LOGGED not in error.__dict__
