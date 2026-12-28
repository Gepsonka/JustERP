"""A warning when a process runs with the secrets of ``.env.example`` (issue #605).

They are in the public repository, so on a server that others reach they protect
nothing. The example file marks its secrets with ``local-dev-only``; its database
password is ``postgres``. No list of variables is needed for that, and a module's
secret is found like any other.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Mapping
from typing import Final

__all__ = ["example_secrets", "warn_about_example_secrets"]

logger = logging.getLogger(__name__)

#: The mark, the same mark as it starts a key in base64, and the database password in a URL.
_EXAMPLE: Final = re.compile(r"local-dev-only|bG9jYWwtZGV2LW9u|://[^:/@]+:postgres@")


def example_secrets(environment: Mapping[str, str]) -> list[str]:
    """The names of the variables that still have a secret of ``.env.example``."""
    return sorted(name for name, value in environment.items() if _EXAMPLE.search(value))


def warn_about_example_secrets() -> None:
    """Name them in one line of the start log, never with their values."""
    if names := example_secrets(os.environ):
        logger.warning(
            "secrets from .env.example, which everybody can read, are in use: %s."
            " Set your own before others can reach this server.",
            ", ".join(names),
        )
