"""Where the document tools get their access token.

A finished token comes from the settings and is somebody else's to renew. A
service account signs in with its secret (ADR 0014), and :class:`AccountSignIn`
renews the token when a call needs one: there is no work in the background, so
an idle server asks for nothing.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from typing import Any, Final, Protocol

import httpx

from erp_mcp import connection
from erp_mcp.errors import ErpApiError
from erp_mcp.settings import (
    AUTH_URL_VARIABLE,
    CLIENT_ID_VARIABLE,
    JWT,
    SECRET_FILE_VARIABLE,
    SECRET_VARIABLE,
    TOKEN_FILE_VARIABLE,
    TOKEN_VARIABLE,
    URL_VARIABLE,
    AccountSecret,
    ConnectionSettings,
)

SIGN_IN_PATH: Final = "/auth/service-account/token"
SIGN_IN_TIMEOUT_SECONDS: Final = 10.0

#: The part of its life after which a token is renewed, chosen for each token:
#: servers that were started together don't all renew together.
RENEW_AFTER: Final = (0.75, 0.9)

#: Seconds without another attempt after a refusal. Refused attempts are limited
#: per address, and a server must not use them up for the others behind it.
HOLD_SECONDS: Final = 60.0

#: Seconds until the next attempt while the old token still works.
RETRY_RENEWAL_SECONDS: Final = 15.0

MAX_WAIT_SECONDS: Final = 3600.0


class Tokens(Protocol):
    """The access token of one user or account."""

    async def current(self) -> str:
        """The token to call the API with."""
        ...

    async def instead_of(self, refused: str) -> str | None:
        """Another token than the one the API refused, if there is a way to one."""
        ...

    def give_up(self, refused: str) -> str:
        """Why no token helps now, and what to do about it."""
        ...


def claims(token: str) -> dict[str, Any]:
    """The token's claims, unverified: the API checks the signature, not this server."""
    payload = token.split(".")[1]
    try:
        read = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (binascii.Error, ValueError):
        read = None
    if not isinstance(read, dict):
        raise ErpApiError("The access token is malformed: it carries no readable claims.")
    return read


@dataclass(frozen=True, slots=True)
class FinishedToken:
    """A token from the settings, which this server can't renew."""

    token: str = field(repr=False)

    async def current(self) -> str:
        """The token."""
        return self.token

    async def instead_of(self, refused: str) -> str | None:
        """None: the user has to bring a new one."""
        del refused
        return None

    def give_up(self, refused: str) -> str:
        """Whether it has expired, and who can renew it."""
        expires = claims(refused).get("exp")
        why = "it is invalid, or the user no longer has access to this tenant"
        if isinstance(expires, int | float) and expires <= datetime.now(UTC).timestamp():
            why = "it has expired"
        return (
            f"the API refused the access token: {why}. You cannot fix this yourself; ask the user"
            f" to renew the token in {TOKEN_VARIABLE} or {TOKEN_FILE_VARIABLE}. Nothing was"
            " changed."
        )


@dataclass(frozen=True, slots=True)
class _Issued:
    token: str = field(repr=False)
    renew_at: float
    ends_at: float


class _NotNowError(ErpApiError):
    """No new token at the moment; the old one is still good while it lasts."""

    def __init__(self, message: str, *, wait: float = 0) -> None:
        super().__init__(message)
        self.wait = wait


class _RefusedError(ErpApiError):
    """The account may not sign in, so its old token is worth nothing either."""


class AccountSignIn:
    """A service account's token, renewed before it ends.

    Any number of calls that need a new token at once share one request for it.
    """

    def __init__(
        self,
        account: AccountSecret,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.account = account
        self._transport = transport
        self._clock = clock
        self._issued: _Issued | None = None
        self._renewal: asyncio.Task[str] | None = None
        #: Until when nobody asks again, and why.
        self._hold: tuple[float, str] = (0.0, "")

    async def current(self) -> str:
        """The token in use, or a new one when that is about to end."""
        now = self._clock()
        issued = self._issued
        if issued is not None and now < issued.renew_at:
            return issued.token
        if self._renewal is None:
            until, reason = self._hold
            if now < until:
                raise ErpApiError(f"{reason} {_again_in(until - now)}")
            self._renewal = asyncio.create_task(self._renew())
            self._renewal.add_done_callback(self._renewed)
        # Shielded: a call that is cancelled must not take the token from the others.
        return await asyncio.shield(self._renewal)

    async def instead_of(self, refused: str) -> str | None:
        """A token issued after ``refused``, which another call may have got already."""
        if self._issued is not None and self._issued.token == refused:
            self._issued = None
        return await self.current()

    def give_up(self, refused: str) -> str:
        """Stop asking for a while: the API refuses even a token made just now."""
        reason = (
            "the account could sign in, but the API refuses its new token. You cannot fix this"
            f" yourself; tell the user to check that {URL_VARIABLE} and {AUTH_URL_VARIABLE} belong"
            " to the same JustERP and that the clocks of its servers agree. Nothing was changed."
        )
        if self._issued is not None and self._issued.token == refused:
            self._issued = None
            self._hold = (self._clock() + HOLD_SECONDS, _sentence(reason))
        return reason

    def _renewed(self, renewal: asyncio.Task[str]) -> None:
        self._renewal = None
        if not renewal.cancelled():
            renewal.exception()  # Seen, also when every call that waited was cancelled.

    async def _renew(self) -> str:
        old = self._issued
        asked_at = self._clock()
        try:
            token, lifetime = await self._ask()
        except _RefusedError as refusal:
            self._issued = None
            self._hold = (self._clock() + HOLD_SECONDS, str(refusal))
            raise ErpApiError(f"{refusal} {_again_in(HOLD_SECONDS)}") from None
        except _NotNowError as failure:
            now = self._clock()
            if old is not None and now < old.ends_at:
                pause = max(failure.wait, RETRY_RENEWAL_SECONDS)
                self._issued = _Issued(old.token, min(now + pause, old.ends_at), old.ends_at)
                return old.token
            if failure.wait:
                self._hold = (now + failure.wait, str(failure))
                raise ErpApiError(f"{failure} {_again_in(failure.wait)}") from None
            raise
        # Counted from the question: the token was made after it.
        part = random.uniform(*RENEW_AFTER)  # noqa: S311 a spread, not a secret
        self._issued = _Issued(token, asked_at + lifetime * part, asked_at + lifetime)
        return token

    async def _ask(self) -> tuple[str, float]:
        """One token and its lifetime, asked for again while the service is away."""
        away = ""
        for wait in (0.0, *connection.RETRY_WAITS):
            await asyncio.sleep(wait)
            try:
                response = await self._post()
            except (httpx.HTTPError, httpx.InvalidURL) as failure:
                away = type(failure).__name__
                continue
            if response.status_code < HTTPStatus.INTERNAL_SERVER_ERROR:
                return _token_in(response)
            away = f"HTTP {response.status_code}"
        raise _NotNowError(
            f"The sign-in service of JustERP cannot be reached or is not working ({away})."
            " Nothing was sent to the API and nothing was changed. Try again later; if it keeps"
            " failing, tell the user that sign-in is down."
        )

    async def _post(self) -> httpx.Response:
        address = self.account.sign_in_url
        async with connection.open_client(
            address, SIGN_IN_TIMEOUT_SECONDS, self._transport
        ) as client:
            return await client.post(
                address + SIGN_IN_PATH,
                json={
                    "client_id": self.account.client_id,
                    "client_secret": self.account.client_secret,
                },
                headers={"Accept": "application/json"},
            )


def _token_in(response: httpx.Response) -> tuple[str, float]:
    """The token and lifetime in the service's answer. No message repeats its text."""
    status = response.status_code
    if status == HTTPStatus.UNAUTHORIZED:
        raise _RefusedError(
            "JustERP does not let the service account of this server sign in: the account was"
            " disabled or deleted, its secret was revoked, has ended or is wrong, or the company"
            " is suspended. JustERP does not say which of these it is. Nothing was changed."
            " You cannot fix this yourself; tell the user. An administrator finds the account"
            " under Access control > Service accounts and can enable it again, which needs no"
            f" restart here, or issue a new secret: in the file of {SECRET_FILE_VARIABLE} it"
            f" counts at once, in {SECRET_VARIABLE} after a restart of the MCP server."
        )
    if status == HTTPStatus.TOO_MANY_REQUESTS:
        raise _NotNowError(
            "JustERP has had too many sign-ins from this account or address. Nothing was changed.",
            wait=_wait(response.headers.get("X-Retry-After", "")),
        )
    try:
        body = response.json()
    except ValueError:
        body = None
    token = body.get("access_token") if isinstance(body, dict) else None
    lifetime = body.get("expires_in") if isinstance(body, dict) else None
    if (
        response.is_success
        and isinstance(token, str)
        and JWT.fullmatch(token)
        and isinstance(lifetime, int)
        and lifetime > 0
    ):
        return token, float(lifetime)
    raise ErpApiError(
        f"The answer (HTTP {status}) is not from a JustERP sign-in service. Nothing was sent to"
        f" the API. Ask the user to check {URL_VARIABLE}, and {AUTH_URL_VARIABLE} if sign-in has"
        f" an address of its own. {CLIENT_ID_VARIABLE} and the secret are not the cause."
    )


def _wait(header: str) -> float:
    """The seconds the service asks for, within reason."""
    try:
        seconds = float(header)
    except ValueError:
        return HOLD_SECONDS
    return min(seconds, MAX_WAIT_SECONDS) if seconds > 0 else HOLD_SECONDS


def _again_in(seconds: float) -> str:
    return (
        f"The server does not ask again for {max(1, round(seconds))} seconds, so an earlier call"
        " gives this answer too. Do not repeat the call in a loop."
    )


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


class SignIns:
    """The sign-in for the present settings, kept from one tool call to the next."""

    def __init__(self) -> None:
        self._account: AccountSignIn | None = None

    def tokens(self, settings: ConnectionSettings) -> Tokens:
        """Where a call with these settings gets its token."""
        credentials = settings.credentials
        if isinstance(credentials, str):
            return FinishedToken(credentials)
        # Another secret in the file is another sign-in, without the old one's hold.
        if self._account is None or self._account.account != credentials:
            self._account = AccountSignIn(credentials)
        return self._account
