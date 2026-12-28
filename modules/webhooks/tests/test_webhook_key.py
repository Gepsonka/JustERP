"""The server's key for signing secrets: missing, broken or changed (issue #605)."""

from __future__ import annotations

import base64
import logging
from collections.abc import Callable

import pytest
from cryptography.fernet import Fernet
from erp_core.modules.discovery import discover_modules
from erp_core.modules.registration import register_modules
from erp_core.registries import module_entries
from erp_webhooks import secrets
from erp_webhooks.config import WebhookSettings, get_webhook_settings

Settings = Callable[..., WebhookSettings]


@pytest.fixture
def settings(monkeypatch: pytest.MonkeyPatch) -> Settings:
    def with_key(key: str | None) -> WebhookSettings:
        if key is None:
            monkeypatch.delenv(secrets.KEY_VARIABLE, raising=False)
        else:
            monkeypatch.setenv(secrets.KEY_VARIABLE, key)
        return WebhookSettings()

    return with_key


@pytest.mark.parametrize(
    ("key", "state", "reason"),
    [
        (None, "missing", "JUSTERP_WEBHOOK_SECRET_KEY is not set"),
        ("", "missing", "JUSTERP_WEBHOOK_SECRET_KEY is not set"),
        ("too-short", "invalid", "JUSTERP_WEBHOOK_SECRET_KEY is not a valid key"),
        ("kulcs-é", "invalid", "JUSTERP_WEBHOOK_SECRET_KEY is not a valid key"),
    ],
)
def test_an_unusable_key_is_named_but_never_shown(
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
    key: str | None,
    state: str,
    reason: str,
) -> None:
    held = settings(key)
    assert secrets.key_state(held) == state
    with pytest.raises(secrets.WebhookKeyError, match=reason) as refused:
        secrets.encrypt_secret("whsec", held)
    assert refused.value.code == f"webhooks.error.key_{state}"
    assert refused.value.details["reason"] == reason
    with caplog.at_level(logging.INFO):
        secrets.log_unusable_key(held)
    assert reason in caplog.text
    if key:
        assert key not in caplog.text + str(refused.value)


async def test_a_process_says_so_when_it_starts(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.delenv(secrets.KEY_VARIABLE, raising=False)
    caplog.set_level(logging.INFO)
    get_webhook_settings.cache_clear()
    try:
        await register_modules(module_entries(discover_modules()))
    finally:
        get_webhook_settings.cache_clear()
    assert caplog.text.count("JUSTERP_WEBHOOK_SECRET_KEY is not set") == 1


def test_a_key_made_with_openssl_works(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    """The documented command: base64 with ``-`` and ``_``."""
    caplog.set_level(logging.INFO)
    held = settings(base64.b64encode(b"\xff\xef" * 16).decode().translate({43: "-", 47: "_"}))
    assert secrets.key_state(held) == "set"
    assert secrets.decrypt_secret(secrets.encrypt_secret("whsec", held), held) == "whsec"
    secrets.log_unusable_key(held)
    assert "JUSTERP_WEBHOOK_SECRET_KEY" not in caplog.text


def test_a_secret_of_another_key_asks_for_a_new_one(settings: Settings) -> None:
    stored = secrets.encrypt_secret("whsec", settings(Fernet.generate_key().decode()))
    with pytest.raises(secrets.UnreadableSecretError, match="Rotate the secret"):
        secrets.decrypt_secret(stored, settings(Fernet.generate_key().decode()))


@pytest.mark.parametrize("name", ["SECRET_KEY", "JUSTERP_WEBHOOK_RETENTION_DAYS"])
def test_other_names_mean_nothing(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setenv(name, "5")
    held = settings(None)
    assert (held.secret_key, held.delivery_log_retention_days) == (None, 90)


def test_the_retention_has_the_documented_name(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("JUSTERP_WEBHOOK_DELIVERY_LOG_RETENTION_DAYS", "5")
    assert settings(None).delivery_log_retention_days == 5
