"""The log output of the API and the worker (issues #399, #403).

:func:`configure_logging` belongs to the start of a process: the worker's
``main()`` and the API's lifespan. Importing either, or running it inside a
program that has set up logging, leaves that program's logging alone.

A log line never shows row values of a database error (:mod:`erp_core.error_text`),
whoever writes it: the exceptions passed to a logging call, as the message, an
argument or ``exc_info``, are cleaned here. One inside a list or another object
is not.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Final, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings

from erp_core.error_text import error_message, error_traceback, has_row_values

__all__ = ["LOG_FORMAT", "LogSettings", "configure_logging"]

#: Level first, like the API's server lines. The container runtime adds the time.
LOG_FORMAT: Final = "%(levelname)s: %(name)s: %(message)s"

#: Libraries held to warnings and errors at any level: their INFO or DEBUG lines
#: carry request URLs (which may hold tokens), signed headers or the content of
#: uploads and event streams, or are many for every PDF rendered (weasyprint,
#: fontTools).
_QUIET: Final = (
    "PIL",
    "boto3",
    "botocore",
    "fontTools",
    "httpcore",
    "httpx",
    "python_multipart",
    "s3transfer",
    "sse_starlette",
    "urllib3",
    "weasyprint",
)


class LogSettings(BaseSettings):
    """Logging settings. Environment names match ``.env.example``."""

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    @field_validator("log_level", mode="before")
    @classmethod
    def _any_case_or_empty(cls, value: object) -> object:
        # Compose and Helm pass a variable that nobody set as an empty one.
        return (value.strip().upper() or "INFO") if isinstance(value, str) else value


def configure_logging() -> None:
    """Log to stderr at ``LOG_LEVEL``, unless logging is set up already."""
    if logging.getLogger().handlers:
        return
    level = logging.getLevelNamesMapping()[LogSettings().log_level]
    logging.setLogRecordFactory(_record_without_row_values)
    logging.basicConfig(level=level, format=LOG_FORMAT)
    for name in _QUIET:
        logging.getLogger(name).setLevel(max(level, logging.WARNING))


def _record_without_row_values(*args: Any, **kwargs: Any) -> logging.LogRecord:
    """A log record that shows no row values, whichever handler formats it."""
    record = logging.LogRecord(*args, **kwargs)
    error = record.exc_info[1] if record.exc_info else None
    if error is not None and has_row_values(error):
        record.exc_text = error_traceback(error)  # formatters use it when it is set
    record.msg = _without_row_values(record.msg)
    if isinstance(record.args, tuple):
        record.args = tuple(map(_without_row_values, record.args))
    elif isinstance(record.args, Mapping):  # logger.info("%(error)s", {"error": exc})
        record.args = {key: _without_row_values(arg) for key, arg in record.args.items()}
    return record


def _without_row_values(value: Any) -> Any:
    if isinstance(value, BaseException) and has_row_values(value):
        return error_message(value)
    return value
