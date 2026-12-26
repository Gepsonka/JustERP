"""JWT verification (JWKS, asymmetric keys only).

Verifies bearer tokens against the JWKS document published by the auth
sidecar (``apps/auth``), caches the signing keys in memory, and refetches
on key rotation.
No database access: the engine's transaction context is a separate concern.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final

import httpx
import jwt
from jwt.algorithms import ECAlgorithm, RSAAlgorithm
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from erp_core.errors import ServiceUnavailable

__all__ = [
    "ALLOWED_ALGORITHMS",
    "JWKS_CACHE_TTL_SECONDS",
    "JWKS_FETCH_TIMEOUT_SECONDS",
    "JWKS_MAX_AGE_SECONDS",
    "JWKS_RETRY_SECONDS",
    "JwksKeyCache",
    "JwksLoader",
    "JwtSettings",
    "JwtVerifier",
    "SigningKeysUnavailable",
    "TokenVerificationError",
]

logger = logging.getLogger(__name__)

#: Only asymmetric algorithms are accepted. ``none`` and HMAC (HS*) are
#: rejected before any key lookup, so a symmetric secret can never verify.
ALLOWED_ALGORITHMS: Final = frozenset({"RS256", "ES256"})

#: How long fetched JWKS keys are used before the sign-in service is asked again.
#: A key it has withdrawn is refused after this time, as long as it answers.
JWKS_CACHE_TTL_SECONDS: Final = 600.0

#: How long fetched keys stay in use when the sign-in service does not answer.
#: Its tokens last an hour, so an older key could only verify a token that has
#: expired anyway. It also bounds how long a withdrawn key can still work.
JWKS_MAX_AGE_SECONDS: Final = 3600.0

#: Pause after a failed fetch. Requests do not wait for another one before.
JWKS_RETRY_SECONDS: Final = 5

#: Every request needs the keys, so a failing fetch is logged this often at most.
JWKS_WARNING_SECONDS: Final = 60.0

#: Timeout for a single JWKS document fetch.
JWKS_FETCH_TIMEOUT_SECONDS: Final = 5.0

#: Async callable returning the parsed JWKS document. Inject a stub in tests
#: so verification never touches the network.
type JwksLoader = Callable[[], Awaitable[Mapping[str, Any]]]


class TokenVerificationError(ValueError):
    """A bearer token is missing, malformed, or fails verification."""


class SigningKeysUnavailable(ServiceUnavailable):
    """The sign-in service can not say which keys are valid: no token is to blame."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            "The sign-in service cannot be reached right now",
            code="sign_in_unavailable",
            retry_after=JWKS_RETRY_SECONDS,
        )
        self.reason = reason


class JwtSettings(BaseSettings):
    """JWT verification settings. Environment names match ``.env.example``."""

    model_config = SettingsConfigDict(populate_by_name=True)

    # Defaults are empty so ``JwtSettings()`` typechecks; ``JwtVerifier``
    # rejects an incomplete configuration with a clear error instead of
    # failing later inside a JWKS fetch.
    jwks_url: str = Field(default="", validation_alias="JWT_JWKS_URL")
    audience: str = Field(default="", validation_alias="JWT_AUD")
    issuer: str = Field(default="", validation_alias="JWT_ISS")


def _default_loader(settings: JwtSettings) -> JwksLoader:
    """Fetch the JWKS document over HTTPS with a short timeout."""

    async def load() -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=JWKS_FETCH_TIMEOUT_SECONDS) as client:
                response = await client.get(settings.jwks_url)
                response.raise_for_status()
                payload = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SigningKeysUnavailable(str(exc) or type(exc).__name__) from exc
        if not isinstance(payload, dict):
            raise SigningKeysUnavailable("signing key document is not a JSON object")
        return payload

    return load


def _signing_key_from_jwk(kid: str, jwk: Mapping[str, Any]) -> Any:
    """Convert one JWKS entry into a key usable by :func:`jwt.decode`."""
    kty = jwk.get("kty")
    try:
        if kty == "RSA":
            return RSAAlgorithm.from_jwk(json.dumps(dict(jwk)))
        if kty == "EC":
            return ECAlgorithm.from_jwk(json.dumps(dict(jwk)))
    except (jwt.InvalidTokenError, KeyError, ValueError, TypeError) as exc:
        raise TokenVerificationError(f"invalid signing key {kid!r}: {exc}") from exc
    raise TokenVerificationError(f"unsupported key type for {kid!r}: {kty!r}")


def _key_entries(document: Mapping[str, Any]) -> list[Any]:
    entries = document.get("keys")
    if not isinstance(entries, list):
        raise SigningKeysUnavailable("signing key document has no 'keys' list")
    return entries


class JwksKeyCache:
    """In-memory JWKS cache with rotation support.

    Keys are used for ``ttl_seconds``, and up to :data:`JWKS_MAX_AGE_SECONDS`
    while the sign-in service does not answer. An unknown ``kid`` (key
    rotation) triggers a refresh before the lookup fails.
    """

    def __init__(self, loader: JwksLoader, *, ttl_seconds: float = JWKS_CACHE_TTL_SECONDS) -> None:
        self._loader = loader
        self._ttl_seconds = ttl_seconds
        self._keys: dict[str, Mapping[str, Any]] = {}
        self._fetched_at: float = -math.inf
        self._failed_at: float = -math.inf
        self._warned_at: float = -math.inf
        # Fetches are numbered, so a request knows which one covers it.
        self._last_fetch = 0
        self._last_answered = 0
        self._lock = asyncio.Lock()

    def _knows(self, kid: str, *, max_age: float) -> bool:
        return kid in self._keys and time.monotonic() - self._fetched_at < max_age

    def _is_pausing(self) -> bool:
        return time.monotonic() - self._failed_at < JWKS_RETRY_SECONDS

    async def _refresh_locked(self) -> None:
        self._last_fetch += 1
        try:
            entries = _key_entries(await self._loader())
        except SigningKeysUnavailable as exc:
            self._failed_at = time.monotonic()
            self._warn(exc)
            raise
        fresh: dict[str, Mapping[str, Any]] = {}
        for entry in entries:
            if not isinstance(entry, Mapping):
                continue
            kid = entry.get("kid")
            if isinstance(kid, str) and kid and entry.get("kty") in ("RSA", "EC"):
                fresh[kid] = dict(entry)
        self._keys = fresh
        self._fetched_at = time.monotonic()
        self._last_answered = self._last_fetch

    def _warn(self, exc: SigningKeysUnavailable) -> None:
        """Tell the operator: no token is to blame."""
        now = time.monotonic()
        if now - self._warned_at >= JWKS_WARNING_SECONDS:
            self._warned_at = now
            logger.warning(
                "cannot get the signing keys, requests may be answered with 503: %s", exc.reason
            )

    async def _ask_service(self, kid: str) -> None:
        """Refresh the keys, together with the other requests that wait for it."""
        fetch_on_arrival = self._last_fetch
        async with self._lock:
            # A fetch that began since then answers this request too; one that
            # was under way may have missed a key that is newer.
            if self._last_answered > fetch_on_arrival:
                return
            if self._knows(kid, max_age=self._ttl_seconds):
                return
            if self._is_pausing():
                raise SigningKeysUnavailable("the last attempt has just failed")
            await self._refresh_locked()

    async def get_signing_key(self, kid: str) -> Any:
        """Return the verification key for ``kid``, asking the service if needed.

        Raises :class:`SigningKeysUnavailable` when only the service could
        tell and it does not answer.
        """
        if not self._knows(kid, max_age=self._ttl_seconds):
            known = self._knows(kid, max_age=JWKS_MAX_AGE_SECONDS)
            # One request asks for a known key; the others go on with it.
            if not (known and (self._lock.locked() or self._is_pausing())):
                try:
                    await self._ask_service(kid)
                except SigningKeysUnavailable:
                    if not known:
                        raise
        jwk = self._keys.get(kid)
        if jwk is None:
            raise TokenVerificationError("unknown signing key")
        return _signing_key_from_jwk(kid, jwk)


class JwtVerifier:
    """Verifies bearer tokens against a JWKS document."""

    def __init__(
        self,
        settings: JwtSettings,
        *,
        loader: JwksLoader | None = None,
        cache_ttl_seconds: float = JWKS_CACHE_TTL_SECONDS,
    ) -> None:
        if not settings.jwks_url or not settings.audience or not settings.issuer:
            raise ValueError("incomplete JWT configuration: set JWT_JWKS_URL, JWT_AUD and JWT_ISS")
        self._settings = settings
        self._keys = JwksKeyCache(
            loader if loader is not None else _default_loader(settings),
            ttl_seconds=cache_ttl_seconds,
        )

    @property
    def settings(self) -> JwtSettings:
        """The JWT verification settings in use."""
        return self._settings

    async def verify_token(self, token: str) -> dict[str, Any]:
        """Verify ``token`` and return its claims.

        Raises :class:`TokenVerificationError` when the token is malformed,
        uses a rejected algorithm, has an unknown key, or fails signature,
        expiry, audience, or issuer checks, and
        :class:`SigningKeysUnavailable` when the keys can not be fetched.
        """
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError as exc:
            raise TokenVerificationError(f"malformed token: {exc}") from exc
        alg = header.get("alg")
        if alg not in ALLOWED_ALGORITHMS:
            raise TokenVerificationError("unsupported signing algorithm")
        kid = header.get("kid")
        if not isinstance(kid, str) or not kid:
            raise TokenVerificationError("token header is missing a key id")
        signing_key = await self._keys.get_signing_key(kid)
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                key=signing_key,
                algorithms=sorted(ALLOWED_ALGORITHMS),
                audience=self._settings.audience,
                issuer=self._settings.issuer,
                options={"require": ["exp"]},
            )
        except jwt.InvalidTokenError as exc:
            raise TokenVerificationError(f"token verification failed: {exc}") from exc
        return claims
