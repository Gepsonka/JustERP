"""HTTP client of the JustERP API: the only way the document tools reach data.

Every call carries the caller's own access token, so the API applies the same
permissions, record rules, workflows and hooks as it does for a person. The
token comes from the environment and is checked against the ``tenant_id`` the
agent names before anything is sent. It is never logged or returned.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http import HTTPStatus
from ipaddress import ip_address
from pathlib import Path
from typing import Any, Final
from urllib.parse import quote, urlsplit
from uuid import UUID

import httpx

URL_VARIABLE: Final = "ERP_API_URL"
TOKEN_VARIABLE: Final = "ERP_API_TOKEN"  # noqa: S105 a variable name, not a token
TOKEN_FILE_VARIABLE: Final = "ERP_API_TOKEN_FILE"  # noqa: S105 a variable name
TIMEOUT_VARIABLE: Final = "ERP_API_TIMEOUT_SECONDS"
ALLOW_HTTP_VARIABLE: Final = "ERP_API_ALLOW_HTTP"

DEFAULT_TIMEOUT_SECONDS: Final = 30.0
MAX_TIMEOUT_SECONDS: Final = 600.0
CONNECT_TIMEOUT_SECONDS: Final = 5.0

#: Most field problems listed in one error message.
MAX_FIELD_PROBLEMS: Final = 25

#: Longest piece of API text repeated in an error message.
MAX_MESSAGE_CHARS: Final = 500

#: Three base64url parts. Anything else never becomes a header: the HTTP
#: library quotes illegal header values in its errors, token included.
_JWT: Final = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


class ErpApiError(Exception):
    """A document tool failed; the message tells the agent what to do next."""


@dataclass(frozen=True, slots=True)
class ConnectionSettings:
    """Where the API is and the access token to call it with."""

    base_url: str
    token: str = field(repr=False)
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS


@dataclass(frozen=True, slots=True)
class ApiReply:
    """A successful answer; ``replayed`` marks one stored by an earlier identical call."""

    body: dict[str, Any]
    replayed: bool


def load_settings(environ: Mapping[str, str] | None = None) -> ConnectionSettings:
    """Read the settings; called per tool call, so a renewed token file is picked up."""
    env = os.environ if environ is None else environ
    return ConnectionSettings(
        base_url=_base_url(
            env.get(URL_VARIABLE, "").strip(),
            allow_http=env.get(ALLOW_HTTP_VARIABLE, "").strip().lower(),
        ),
        token=_token(env),
        timeout_seconds=_timeout(env.get(TIMEOUT_VARIABLE, "").strip()),
    )


def _base_url(raw: str, *, allow_http: str) -> str:
    if not raw:
        raise ErpApiError(f"{URL_VARIABLE} is not set: the document tools need the API's address.")
    try:
        parts = urlsplit(raw)
        # Reading the port checks it.
        valid = parts.scheme in {"http", "https"} and bool(parts.hostname) and parts.port != 0
    except ValueError:
        valid = False
    # The address may hold a password, so it is not repeated in the message.
    if not valid or "@" in parts.netloc or re.search(r"[?#\\\s]", raw):
        raise ErpApiError(
            f"{URL_VARIABLE} must be a plain http(s) address such as https://erp.example.com,"
            " without a user name, password, query or fragment."
        )
    if allow_http not in {"", "true", "false"}:
        raise ErpApiError(f"{ALLOW_HTTP_VARIABLE} must be true or false.")
    if parts.scheme == "http" and allow_http != "true" and not _is_loopback(raw):
        raise ErpApiError(
            f"{URL_VARIABLE} uses http, which would send the access token unencrypted. Use https,"
            f" or set {ALLOW_HTTP_VARIABLE}=true if the network in between is trusted."
        )
    return raw.rstrip("/")


def _is_loopback(url: str) -> bool:
    """Whether ``url`` stays on this machine."""
    host = urlsplit(url).hostname or ""
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _token(env: Mapping[str, str]) -> str:
    token = env.get(TOKEN_VARIABLE, "").strip()
    file_name = env.get(TOKEN_FILE_VARIABLE, "").strip()
    if token and file_name:
        raise ErpApiError(f"Set only one of {TOKEN_VARIABLE} and {TOKEN_FILE_VARIABLE}.")
    if file_name:
        return _well_formed(_token_from_file(file_name), f"the file named by {TOKEN_FILE_VARIABLE}")
    if not token:
        raise ErpApiError(
            f"No access token: set {TOKEN_VARIABLE} or {TOKEN_FILE_VARIABLE} for the MCP server."
        )
    return _well_formed(token, TOKEN_VARIABLE)


def _token_from_file(file_name: str) -> str:
    try:
        token = Path(file_name).read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        raise ErpApiError(f"Cannot read the file named by {TOKEN_FILE_VARIABLE}.") from None
    if not token:
        raise ErpApiError(
            f"The file named by {TOKEN_FILE_VARIABLE} is empty. The token may be being renewed:"
            " try again in a moment, and tell the user if it stays empty. Nothing was sent."
        )
    return token


def _well_formed(token: str, source: str) -> str:
    if _JWT.fullmatch(token) is None:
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


def _claims(token: str) -> dict[str, Any]:
    """The token's claims, unverified: the API checks the signature, not this server."""
    payload = token.split(".")[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (binascii.Error, ValueError):
        claims = None
    if not isinstance(claims, dict):
        raise ErpApiError("The access token is malformed: it carries no readable claims.")
    return claims


def _require_tenant(token: str, tenant_id: UUID) -> None:
    """Refuse a ``tenant_id`` other than the token's own."""
    claim = _claims(token).get("tenant_id")
    try:
        token_tenant = UUID(str(claim))
    except ValueError:
        raise ErpApiError(
            "The access token is not bound to a tenant, so it cannot be used for documents."
            " Nothing was sent."
        ) from None
    if token_tenant != tenant_id:
        raise ErpApiError(
            f"Wrong tenant: the access token belongs to tenant {token_tenant}, not {tenant_id}."
            " Nothing was sent. Use the token's tenant only if that is the one you were asked to"
            " work in; for another tenant the user has to configure a token for it."
        )


def api_path(*segments: str) -> str:
    """An ``/api/v1`` path with every segment escaped.

    Slashes are refused although they would be escaped: a proxy that decodes
    them could turn one path into another.
    """
    if any(segment in {"", ".", ".."} or re.search(r"[/\\]", segment) for segment in segments):
        raise ErpApiError("A name or id is empty or invalid. Nothing was sent.")
    try:
        return "/api/v1/" + "/".join(quote(segment, safe="") for segment in segments)
    except UnicodeError:
        raise ErpApiError(_UNSENDABLE) from None


_UNSENDABLE: Final = "The call contains text that is not valid Unicode. Nothing was sent."


class ErpApi:
    """Calls the API for one tenant with one token."""

    def __init__(
        self,
        settings: ConnectionSettings,
        tenant_id: UUID,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        _require_tenant(settings.token, tenant_id)
        self._settings = settings
        self._transport = transport

    async def get(self, path: str, params: Mapping[str, str | int] | None = None) -> dict[str, Any]:
        """Read ``path``."""
        reply = await self._send("GET", path, params=params)
        return reply.body

    async def write(
        self,
        method: str,
        path: str,
        body: Mapping[str, Any],
        *,
        if_unknown: str,
        idempotency_key: str | None = None,
    ) -> ApiReply:
        """Change data; ``if_unknown`` is the advice for when no clear answer came back."""
        return await self._send(
            method, path, body=body, if_unknown=if_unknown, idempotency_key=idempotency_key
        )

    async def _send(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        body: Mapping[str, Any] | None = None,
        if_unknown: str | None = None,
        idempotency_key: str | None = None,
    ) -> ApiReply:
        headers = {
            "Authorization": f"Bearer {self._settings.token}",
            "Accept": "application/json",
        }
        content = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            # Sorted keys: a retry must send the same bytes to be recognised.
            content = json.dumps(body, sort_keys=True)
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        timeout = httpx.Timeout(
            self._settings.timeout_seconds,
            connect=min(CONNECT_TIMEOUT_SECONDS, self._settings.timeout_seconds),
        )
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=timeout,
                # A redirect could lead to another host: never follow one.
                follow_redirects=False,
                # Proxy variables must not send a token for this machine elsewhere.
                trust_env=not _is_loopback(self._settings.base_url),
            ) as client:
                response = await client.request(
                    method,
                    self._settings.base_url + path,
                    params=params,
                    content=content,
                    headers=headers,
                )
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ErpApiError(
                f"The JustERP API cannot be reached ({type(exc).__name__}). Nothing was changed."
                " Try again later; if it keeps failing, tell the user the API is down."
            ) from None
        except UnicodeError:
            raise ErpApiError(_UNSENDABLE) from None
        except httpx.InvalidURL:
            raise ErpApiError(
                f"The call or {URL_VARIABLE} makes an invalid address. Nothing was sent."
            ) from None
        except httpx.HTTPError as exc:
            raise ErpApiError(
                f"The JustERP API gave no answer ({type(exc).__name__}). {_after(if_unknown)}"
            ) from None
        return self._reply(response, if_unknown)

    def _reply(self, response: httpx.Response, if_unknown: str | None) -> ApiReply:
        # A misconfigured proxy or debug page may echo the request's headers.
        text = response.text.replace(self._settings.token, "[access token]")
        try:
            body = json.loads(text)
        except ValueError:
            body = None
        if response.is_success and isinstance(body, dict):
            return ApiReply(body=body, replayed="Idempotent-Replay" in response.headers)
        if response.is_redirect:
            raise ErpApiError(
                f"The API answered with a redirect (HTTP {response.status_code}), which is not"
                f" followed so that the token stays with one host. {URL_VARIABLE} must be the"
                " API's final address; ask the user to correct it."
            )
        if response.is_success:
            raise ErpApiError(
                f"The answer is not from a JustERP API; ask the user to check {URL_VARIABLE}."
                f" {_after(if_unknown)}"
            )
        problem = body if isinstance(body, dict) else {}
        raise ErpApiError(self._problem_message(response.status_code, problem, if_unknown))

    def _problem_message(self, status: int, problem: dict[str, Any], if_unknown: str | None) -> str:
        """Problem details (RFC 9457) as text: what failed, which fields, what next."""
        title = _shorten(str(problem.get("title") or "no details given"))
        kind = _shorten(str(problem.get("type") or "error"))
        lines = [f"{kind} (HTTP {status}): {title}"]
        if problem.get("detail"):
            lines.append(_shorten(str(problem["detail"])))
        raw_errors = problem.get("errors")
        errors = raw_errors if isinstance(raw_errors, list) else []
        for item in errors[:MAX_FIELD_PROBLEMS]:
            if isinstance(item, dict):
                message = _shorten(str(item.get("message")))
                lines.append(f"- {_shorten(str(item.get('field')))}: {message}")
        if len(errors) > MAX_FIELD_PROBLEMS:
            lines.append(f"- and {len(errors) - MAX_FIELD_PROBLEMS} more")
        lines.append(f"Next: {self._advice(status, problem, if_unknown)}")
        return "\n".join(lines)

    def _advice(self, status: int, problem: dict[str, Any], if_unknown: str | None) -> str:
        if status == HTTPStatus.UNAUTHORIZED:
            return self._token_advice()
        if status == HTTPStatus.CONFLICT:
            return _conflict_advice(problem)
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            seconds = problem.get("retry_after")
            wait = f"{seconds} seconds" if isinstance(seconds, int) else "a minute"
            return f"wait {wait}, then repeat the call. Nothing was changed."
        if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            return _after(if_unknown)
        return _ADVICE.get(status, "correct the call; repeating it unchanged fails again.")

    def _token_advice(self) -> str:
        expires = _claims(self._settings.token).get("exp")
        why = "it is invalid, or the user no longer has access to this tenant"
        if isinstance(expires, int | float) and expires <= datetime.now(UTC).timestamp():
            why = "it has expired"
        return (
            f"the API refused the access token: {why}. You cannot fix this yourself; ask the user"
            f" to renew the token in {TOKEN_VARIABLE} or {TOKEN_FILE_VARIABLE}. Nothing was"
            " changed."
        )


_ADVICE: Final[Mapping[int, str]] = {
    HTTPStatus.BAD_REQUEST: (
        "correct the values named above (doc_describe lists the fields) and call again."
    ),
    HTTPStatus.FORBIDDEN: (
        "this user may not do this. Do not look for a way around it; tell the user which"
        " permission is missing. An administrator can grant it through a role."
    ),
    HTTPStatus.NOT_FOUND: (
        "check the entity and the id. The document may also exist but be hidden from this user."
    ),
    HTTPStatus.UNPROCESSABLE_ENTITY: (
        "correct the call. If the idempotency key was already used, it belongs to another"
        " document: use a new key only if you really mean to create a different one."
    ),
}


def _after(if_unknown: str | None) -> str:
    if if_unknown is None:
        return "Try again later; if it keeps failing, tell the user."
    return f"The change may or may not have been saved. {if_unknown}"


def _conflict_advice(problem: dict[str, Any]) -> str:
    details = problem.get("details")
    current = details.get("current_version") if isinstance(details, dict) else None
    if current is None:
        return (
            "nothing was changed. Read the message above: resolve a clash with an existing"
            " document, or if the same request is still being processed, repeat it shortly."
        )
    return (
        "nothing was changed. The document changed after the version you sent, perhaps by an"
        f" earlier call of your own; it is now at version {current}. Read it"
        " again with doc_get, check that your change still makes sense, and only then repeat"
        " it with the new version."
    )


def _shorten(text: str) -> str:
    """API text on one line: a line break in it could fake a line of this message."""
    text = " ".join(text.split())
    return text if len(text) <= MAX_MESSAGE_CHARS else text[:MAX_MESSAGE_CHARS] + "…"
