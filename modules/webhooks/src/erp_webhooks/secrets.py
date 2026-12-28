"""Secret storage for webhook subscriptions (issue #55, §23).

Secrets are generated server-side, encrypted with an engine-held Fernet
key (:mod:`erp_webhooks.config`) and stored in
``webhooks.webhook_secret`` — a table with no metadata entity, so the generic
read API can never return ciphertext. Plaintext exists only in the
create/rotate response (shown once) and in worker memory while signing.
"""

from __future__ import annotations

import logging
import secrets as stdlib_secrets
from typing import Final, Literal

from cryptography.fernet import Fernet, InvalidToken
from erp_core.errors import FeatureUnavailable, ValidationError

from erp_webhooks.config import WebhookSettings

__all__ = [
    "KEY_VARIABLE",
    "SECRET_BYTES",
    "KeyState",
    "UnreadableSecretError",
    "WebhookKeyError",
    "decrypt_secret",
    "encrypt_secret",
    "generate_secret",
    "key_state",
    "log_unusable_key",
]

logger = logging.getLogger(__name__)

#: Entropy of a generated subscription secret (256 bits, hex-encoded).
SECRET_BYTES: int = 32


#: What the server's key is worth: ``missing`` and ``invalid`` ones sign nothing.
KeyState = Literal["set", "missing", "invalid"]

KEY_VARIABLE: Final = "JUSTERP_WEBHOOK_SECRET_KEY"


class WebhookKeyError(FeatureUnavailable):
    """The server has no usable key, so it can neither store nor read a signing secret."""

    def __init__(self, state: KeyState) -> None:
        super().__init__(
            f"This server cannot sign webhooks: {KEY_VARIABLE} is {_FAULTS[state]}. "
            "Whoever runs the server has to set it.",
            feature="webhooks.signing",
            provider="webhooks",
            reason=f"{KEY_VARIABLE} is {_FAULTS[state]}",
        )
        self.code = f"webhooks.error.key_{state}"


class UnreadableSecretError(ValidationError):
    """The secret was stored with another key than the server has now."""

    def __init__(self) -> None:
        super().__init__(
            "The signing secret was stored with another server key and cannot be read any more. "
            "Rotate the secret and give the new one to the receiver.",
            code="webhooks.error.secret_unreadable",
        )


_FAULTS: Final[dict[KeyState, str]] = {"missing": "not set", "invalid": "not a valid key"}


def key_state(settings: WebhookSettings) -> KeyState:
    """Whether the server has a key that works."""
    try:
        _fernet(settings)
    except WebhookKeyError:
        return "missing" if settings.secret_key is None else "invalid"
    return "set"


def log_unusable_key(settings: WebhookSettings) -> None:
    """Say at the start of the worker that no webhook can be created or sent.

    ``INFO``, because it is no fault where nobody uses webhooks. The `erp`
    commands, which log warnings only, stay silent, and so does the API, which
    sets up its log later.
    """
    state = key_state(settings)
    if state != "set":
        logger.info("no webhook can be created or sent: %s is %s", KEY_VARIABLE, _FAULTS[state])


def _fernet(settings: WebhookSettings) -> Fernet:
    if settings.secret_key is None:
        raise WebhookKeyError("missing")
    try:
        return Fernet(settings.secret_key.get_secret_value().encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise WebhookKeyError("invalid") from exc


def generate_secret() -> str:
    """A fresh URL-safe subscription secret (shown once, never logged)."""
    return stdlib_secrets.token_urlsafe(SECRET_BYTES)


def encrypt_secret(plaintext: str, settings: WebhookSettings) -> str:
    """Encrypt ``plaintext`` with the engine-held key for storage."""
    if not plaintext:
        raise ValueError("plaintext secret must not be empty")
    token: bytes = _fernet(settings).encrypt(plaintext.encode("utf-8"))
    return token.decode("ascii")


def decrypt_secret(ciphertext: str, settings: WebhookSettings) -> str:
    """Decrypt a stored secret for signing.

    :raises WebhookKeyError: the server has no key.
    :raises UnreadableSecretError: it was stored with another one, or tampered with.
    """
    try:
        raw: bytes = _fernet(settings).decrypt(ciphertext.encode("ascii"))
        return raw.decode("utf-8")
    except InvalidToken as exc:
        raise UnreadableSecretError from exc
