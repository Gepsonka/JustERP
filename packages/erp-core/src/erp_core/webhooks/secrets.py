"""Secret storage for webhook subscriptions (issue #55, §23).

Secrets are generated server-side, encrypted with an engine-held Fernet
key (:mod:`erp_core.webhooks.config`) and stored in
``core.webhook_secret`` — a table with no metadata entity, so the generic
read API can never return ciphertext. Plaintext exists only in the
create/rotate response (shown once) and in worker memory while signing.
"""

from __future__ import annotations

import secrets as stdlib_secrets

from cryptography.fernet import Fernet, InvalidToken

from erp_core.webhooks.config import WebhookSettings

__all__ = [
    "SECRET_BYTES",
    "decrypt_secret",
    "encrypt_secret",
    "generate_secret",
]

#: Entropy of a generated subscription secret (256 bits, hex-encoded).
SECRET_BYTES: int = 32


def _fernet(settings: WebhookSettings) -> Fernet:
    raw = settings.secret_key
    if raw is None:
        raise RuntimeError(
            "JUSTERP_WEBHOOK_SECRET_KEY is not set: refusing to handle "
            "subscription secrets without the engine-held key."
        )
    try:
        return Fernet(raw.get_secret_value().encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise RuntimeError(
            "JUSTERP_WEBHOOK_SECRET_KEY is not a valid Fernet key "
            "(generate one with `python -c 'from cryptography.fernet import "
            "Fernet; print(Fernet.generate_key().decode())'`)."
        ) from exc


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
    """Decrypt a stored secret for signing. Raises on tampering/wrong key."""
    try:
        raw: bytes = _fernet(settings).decrypt(ciphertext.encode("ascii"))
        return raw.decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("stored webhook secret cannot be decrypted") from exc
