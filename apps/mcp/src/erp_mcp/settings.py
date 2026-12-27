"""The settings of the document tools, from the environment.

There are two ways to sign in, and a server uses one of them: a finished access
token, or a service account's id and secret, with which :mod:`erp_mcp.sign_in`
gets its tokens itself. No message here repeats a value, which may be a secret.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit
from uuid import UUID

from erp_mcp.connection import is_loopback
from erp_mcp.errors import ErpApiError

URL_VARIABLE: Final = "ERP_API_URL"
AUTH_URL_VARIABLE: Final = "ERP_AUTH_URL"
TOKEN_VARIABLE: Final = "ERP_API_TOKEN"  # noqa: S105 a variable name, not a token
TOKEN_FILE_VARIABLE: Final = "ERP_API_TOKEN_FILE"  # noqa: S105 a variable name
CLIENT_ID_VARIABLE: Final = "ERP_API_CLIENT_ID"
SECRET_VARIABLE: Final = "ERP_API_CLIENT_SECRET"  # noqa: S105 a variable name
SECRET_FILE_VARIABLE: Final = "ERP_API_CLIENT_SECRET_FILE"  # noqa: S105 a variable name
TIMEOUT_VARIABLE: Final = "ERP_API_TIMEOUT_SECONDS"
ALLOW_HTTP_VARIABLE: Final = "ERP_API_ALLOW_HTTP"

_ACCOUNT_VARIABLES: Final = (CLIENT_ID_VARIABLE, SECRET_VARIABLE, SECRET_FILE_VARIABLE)

DEFAULT_TIMEOUT_SECONDS: Final = 30.0
MAX_TIMEOUT_SECONDS: Final = 600.0

#: Three base64url parts. Anything else never becomes a header: the HTTP
#: library quotes illegal header values in its errors, token included.
JWT: Final = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")

#: One word of printable ASCII, and no longer than the sign-in service reads.
_SECRET: Final = re.compile(r"[!-~]{1,200}")


@dataclass(frozen=True, slots=True)
class AccountSecret:
    """What a service account signs in with, and where."""

    sign_in_url: str
    client_id: str
    client_secret: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ConnectionSettings:
    """Where the API is and what to call it with: an access token or an account."""

    base_url: str
    credentials: str | AccountSecret = field(repr=False)
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS


def check_start(environ: Mapping[str, str] | None = None) -> None:
    """Refuse a contradictory or unusable setup when the server starts.

    Files are read later, for every call, since they may appear or change. The
    developer tools need none of these settings, so having none is no error.
    """
    env = os.environ if environ is None else environ
    if _given(env, TOKEN_VARIABLE, TOKEN_FILE_VARIABLE, *_ACCOUNT_VARIABLES):
        _check_one_way(env)
        _addresses(env)
        _timeout(_value(env, TIMEOUT_VARIABLE))


def load_settings(environ: Mapping[str, str] | None = None) -> ConnectionSettings:
    """Read the settings; called per tool call, so a renewed token file is picked up."""
    env = os.environ if environ is None else environ
    base_url, sign_in_url = _addresses(env)
    _check_one_way(env)
    return ConnectionSettings(
        base_url=base_url,
        credentials=(
            _account(env, sign_in_url) if _given(env, CLIENT_ID_VARIABLE) else _token(env)
        ),
        timeout_seconds=_timeout(_value(env, TIMEOUT_VARIABLE)),
    )


def _value(env: Mapping[str, str], name: str) -> str:
    return env.get(name, "").strip()


def _given(env: Mapping[str, str], *names: str) -> list[str]:
    """Which of these variables are set; an empty one counts as not set."""
    return [name for name in names if _value(env, name)]


def _addresses(env: Mapping[str, str]) -> tuple[str, str]:
    """The API's address and the sign-in service's, which is the same unless it is set."""
    allow_http = _value(env, ALLOW_HTTP_VARIABLE).lower()
    if not _given(env, URL_VARIABLE):
        raise ErpApiError(f"{URL_VARIABLE} is not set: the document tools need the API's address.")
    base_url = _base_url(URL_VARIABLE, _value(env, URL_VARIABLE), allow_http=allow_http)
    if not _given(env, AUTH_URL_VARIABLE):
        return base_url, base_url
    sign_in = _base_url(AUTH_URL_VARIABLE, _value(env, AUTH_URL_VARIABLE), allow_http=allow_http)
    return base_url, sign_in


def _base_url(variable: str, raw: str, *, allow_http: str) -> str:
    try:
        parts = urlsplit(raw)
        # Reading the port checks it.
        valid = parts.scheme in {"http", "https"} and bool(parts.hostname) and parts.port != 0
    except ValueError:
        valid = False
    # The address may hold a password, so it is not repeated in the message.
    if not valid or "@" in parts.netloc or re.search(r"[?#\\\s]", raw):
        raise ErpApiError(
            f"{variable} must be a plain http(s) address such as https://erp.example.com,"
            " without a user name, password, query or fragment."
        )
    if allow_http not in {"", "true", "false"}:
        raise ErpApiError(f"{ALLOW_HTTP_VARIABLE} must be true or false.")
    if parts.scheme == "http" and allow_http != "true" and not is_loopback(raw):
        raise ErpApiError(
            f"{variable} uses http, which would send tokens and secrets unencrypted. Use https,"
            f" or set {ALLOW_HTTP_VARIABLE}=true if the network in between is trusted."
        )
    return raw.rstrip("/")


def _check_one_way(env: Mapping[str, str]) -> None:
    """Refuse two ways to sign in at once, and half of one."""
    tokens = _given(env, TOKEN_VARIABLE, TOKEN_FILE_VARIABLE)
    secrets = _given(env, SECRET_VARIABLE, SECRET_FILE_VARIABLE)
    account = _given(env, *_ACCOUNT_VARIABLES)
    if tokens and account:
        raise ErpApiError(
            f"Set either an access token ({tokens[0]}) or a service account ({account[0]}), not"
            " both: the server would not know as whom to work."
        )
    for given in (tokens, secrets):
        if len(given) > 1:
            raise ErpApiError(f"Set only one of {given[0]} and {given[1]}.")
    if secrets and not _given(env, CLIENT_ID_VARIABLE):
        raise ErpApiError(f"{secrets[0]} is set without {CLIENT_ID_VARIABLE}, the account's id.")
    if account and not secrets:
        raise ErpApiError(
            f"{CLIENT_ID_VARIABLE} is set without the account's secret: set {SECRET_FILE_VARIABLE}"
            f" or {SECRET_VARIABLE}."
        )
    if account:
        _client_id(env)
    if _given(env, SECRET_VARIABLE):
        _checked_secret(_value(env, SECRET_VARIABLE), SECRET_VARIABLE)
    if _given(env, TOKEN_VARIABLE):
        _well_formed(_value(env, TOKEN_VARIABLE), TOKEN_VARIABLE)


def _client_id(env: Mapping[str, str]) -> str:
    try:
        return str(UUID(_value(env, CLIENT_ID_VARIABLE)))
    except ValueError:
        # Not repeated: it may be the secret, in the wrong place.
        raise ErpApiError(
            f"{CLIENT_ID_VARIABLE} is not a client ID: it looks like"
            " 0b7c2f6e-1c1d-4f5e-9a51-3f0f6c0a7d42 and is shown together with the secret."
        ) from None


def _account(env: Mapping[str, str], sign_in_url: str) -> AccountSecret:
    file_name = _value(env, SECRET_FILE_VARIABLE)
    if file_name:
        source = f"the file named by {SECRET_FILE_VARIABLE}"
        secret = _checked_secret(_from_file(file_name, SECRET_FILE_VARIABLE, "secret"), source)
    else:
        secret = _value(env, SECRET_VARIABLE)
    return AccountSecret(sign_in_url, _client_id(env), secret)


def _checked_secret(secret: str, source: str) -> str:
    if _SECRET.fullmatch(secret) is None:
        raise ErpApiError(f"The secret in {source} is malformed: it is one word.")
    return secret


def _token(env: Mapping[str, str]) -> str:
    file_name = _value(env, TOKEN_FILE_VARIABLE)
    if file_name:
        token = _from_file(file_name, TOKEN_FILE_VARIABLE, "token")
        return _well_formed(token, f"the file named by {TOKEN_FILE_VARIABLE}")
    if not _given(env, TOKEN_VARIABLE):
        raise ErpApiError(
            f"No access token: set {CLIENT_ID_VARIABLE} and {SECRET_FILE_VARIABLE} of a service"
            f" account for the MCP server, or {TOKEN_FILE_VARIABLE} or {TOKEN_VARIABLE}."
        )
    return _value(env, TOKEN_VARIABLE)


def _from_file(file_name: str, variable: str, what: str) -> str:
    try:
        content = Path(file_name).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        raise ErpApiError(f"Cannot read the file named by {variable}. Tell the user.") from None
    if not content:
        raise ErpApiError(
            f"The file named by {variable} is empty. The {what} may be being renewed:"
            " try again in a moment, and tell the user if it stays empty. Nothing was sent."
        )
    return content


def _well_formed(token: str, source: str) -> str:
    if JWT.fullmatch(token) is None:
        raise ErpApiError(f"The access token in {source} is malformed.")
    return token


def _timeout(raw: str) -> float:
    if not raw:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        seconds = float(raw)
    except ValueError:
        seconds = 0.0
    if not 0 < seconds <= MAX_TIMEOUT_SECONDS:
        raise ErpApiError(
            f"{TIMEOUT_VARIABLE} must be a number of seconds, more than 0 and at most"
            f" {MAX_TIMEOUT_SECONDS:.0f}."
        )
    return seconds
