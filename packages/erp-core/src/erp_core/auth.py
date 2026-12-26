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

__all__ = [
    "ALLOWED_ALGORITHMS",
    "JWKS_CACHE_TTL_SECONDS",
    "JWKS_FETCH_TIMEOUT_SECONDS",
    "JwksKeyCache",
    "JwksLoader",
    "JwtSettings",
    "JwtVerifier",
    "TokenVerificationError",
]

logger = logging.getLogger(__name__)

#: Only asymmetric algorithms are accepted. ``none`` and HMAC (HS*) are
#: rejected before any key lookup, so a symmetric secret can never verify.
ALLOWED_ALGORITHMS: Final = frozenset({"RS256", "ES256"})

#: How long fetched JWKS keys are trusted before a background refresh.
JWKS_CACHE_TTL_SECONDS: Final = 600.0

#: Every request needs the keys, so a failing fetch is logged this often at most.
JWKS_WARNING_SECONDS: Final = 60.0

#: Timeout for a single JWKS document fetch.
JWKS_FETCH_TIMEOUT_SECONDS: Final = 5.0

#: Async callable returning the parsed JWKS document. Inject a stub in tests
#: so verification never touches the network.
type JwksLoader = Callable[[], Awaitable[Mapping[str, Any]]]


class TokenVerificationError(ValueError):
    """A bearer token is missing, malformed, or fails verification."""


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
            raise TokenVerificationError(f"unable to retrieve signing keys: {exc}") from exc
        if not isinstance(payload, dict):
            raise TokenVerificationError("signing key document is not a JSON object")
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
        raise TokenVerificationError("signing key document has no 'keys' list")
    return entries


class JwksKeyCache:
    """In-memory JWKS cache with rotation support.

    Keys are cached for ``ttl_seconds``; an unknown ``kid`` (key rotation)
    triggers exactly one refresh before the lookup fails.
    """

    def __init__(self, loader: JwksLoader, *, ttl_seconds: float = JWKS_CACHE_TTL_SECONDS) -> None:
        self._loader = loader
        self._ttl_seconds = ttl_seconds
        self._keys: dict[str, Mapping[str, Any]] = {}
        self._fetched_at: float = 0.0
        self._warned_at: float = -math.inf
        self._lock = asyncio.Lock()

    def _is_stale(self) -> bool:
        return (time.monotonic() - self._fetched_at) >= self._ttl_seconds

    async def _refresh_locked(self) -> None:
        try:
            entries = _key_entries(await self._loader())
        except TokenVerificationError as exc:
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

    def _warn(self, exc: TokenVerificationError) -> None:
        """Tell the operator: no token is to blame."""
        now = time.monotonic()
        if now - self._warned_at >= JWKS_WARNING_SECONDS:
            self._warned_at = now
            logger.warning("cannot get the signing keys, sign-in tokens may be refused: %s", exc)

    async def get_signing_key(self, kid: str) -> Any:
        """Return the verification key for ``kid``, refreshing once if needed."""
        async with self._lock:
            if self._is_stale() or kid not in self._keys:
                await self._refresh_locked()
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
        expiry, audience, or issuer checks.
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
