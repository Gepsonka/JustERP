"""The worker's log output (issue #399).

:func:`configure_logging` belongs to the process entry point
(:func:`erp_worker.main.main`): importing the worker or running it inside
another program leaves that program's logging alone.
"""

from __future__ import annotations

import logging
from typing import Final, Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__ = ["LOG_FORMAT", "LogSettings", "configure_logging"]

#: Level first, like the API's server lines. The container runtime adds the time.
LOG_FORMAT: Final = "%(levelname)s: %(name)s: %(message)s"

#: Libraries held to warnings and errors at any level: their INFO or DEBUG lines
#: carry request URLs (which may hold tokens) or signed headers, or are many for
#: every PDF rendered (weasyprint, fontTools).
_QUIET: Final = (
    "boto3",
    "botocore",
    "fontTools",
    "httpcore",
    "httpx",
    "s3transfer",
    "urllib3",
    "weasyprint",
)


class LogSettings(BaseSettings):
    """Logging settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(env_prefix="WORKER_")

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    @field_validator("log_level", mode="before")
    @classmethod
    def _any_case(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value


def configure_logging() -> None:
    """Log to stderr at ``WORKER_LOG_LEVEL``, unless logging is set up already."""
    level = logging.getLevelNamesMapping()[LogSettings().log_level]
    logging.basicConfig(level=level, format=LOG_FORMAT)
    for name in _QUIET:
        logging.getLogger(name).setLevel(max(level, logging.WARNING))
