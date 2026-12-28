"""Reading a settings class so that a wrong value names its variable."""

from __future__ import annotations

from pydantic import ValidationError
from pydantic_settings import BaseSettings

__all__ = ["SettingsError", "read_settings"]


class SettingsError(ValueError):
    """Variables of the environment have values that the program can't use."""


def read_settings[T: BaseSettings](settings: type[T]) -> T:
    """``settings`` from the environment.

    :raises SettingsError: names each wrong variable and what it has to be, and
        never its value, which can be a secret.
    """
    try:
        return settings()
    except ValidationError as exc:
        prefix = settings.model_config.get("env_prefix", "")
        faults = [
            f"{prefix}{'_'.join(str(part) for part in fault['loc'])}".upper() + f": {fault['msg']}"
            for fault in exc.errors(include_input=False, include_url=False)
        ]
    # Without the original error, whose text has the values.
    raise SettingsError("; ".join(faults))
