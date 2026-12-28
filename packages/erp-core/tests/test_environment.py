"""A wrong value in the environment names its variable (issue #608)."""

from __future__ import annotations

import pytest
from erp_core.environment import SettingsError, read_settings
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class _Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="T608_")

    days: int = Field(default=90, ge=1)
    port: int = 25
    key: SecretStr | None = Field(default=None, min_length=30)


def test_every_wrong_variable_is_named_and_no_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("T608_DAYS", "abc")
    monkeypatch.setenv("T608_KEY", "s3cret")
    with pytest.raises(SettingsError) as refused:
        read_settings(_Settings)
    text = str(refused.value)
    assert "T608_DAYS: Input should be a valid integer" in text
    assert "T608_KEY: " in text
    assert "T608_PORT" not in text
    assert "abc" not in text
    assert "s3cret" not in text
    assert refused.value.__context__ is None


def test_right_values_are_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("T608_DAYS", "7")
    assert read_settings(_Settings).days == 7
