"""HTTP client of the JustERP API: the only way the document tools reach data.

Every call carries the caller's own access token, so the API applies the same
permissions, record rules, workflows and hooks as it does for a person. The
token (:mod:`erp_mcp.sign_in`) is checked against the ``tenant_id`` the agent
names before anything is sent. It is never logged or returned.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any, Final
from urllib.parse import quote
from uuid import UUID

import httpx

from erp_mcp import connection
from erp_mcp.errors import ErpApiError
from erp_mcp.settings import URL_VARIABLE, ConnectionSettings
from erp_mcp.sign_in import Tokens, claims

#: Most field problems listed in one error message.
MAX_FIELD_PROBLEMS: Final = 25

#: Longest piece of API text repeated in an error message.
MAX_MESSAGE_CHARS: Final = 500

_UNSENDABLE: Final = "The call contains text that is not valid Unicode. Nothing was sent."

#: Answers of a proxy or an API that is starting: worth another try for a read.
_AWAY: Final = frozenset(
    {HTTPStatus.BAD_GATEWAY, HTTPStatus.SERVICE_UNAVAILABLE, HTTPStatus.GATEWAY_TIMEOUT}
)


#: The rights the document tools need that a scope can give.
_SCOPE_ACTIONS: Final = frozenset({"read", "create", "write", "submit", "cancel"})


@dataclass(frozen=True, slots=True)
class ApiReply:
    """A successful answer; ``replayed`` marks one stored by an earlier identical call."""

    body: dict[str, Any]
    replayed: bool


@dataclass(frozen=True, slots=True)
class _Call:
    """One request, without the token it is sent with."""

    method: str
    path: str
    params: Mapping[str, str | int] | None
    content: str | None
    headers: Mapping[str, str]


def _require_tenant(token: str, tenant_id: UUID) -> None:
    """Refuse a ``tenant_id`` other than the token's own."""
    claim = claims(token).get("tenant_id")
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
            " work in; for another tenant the user has to set up a server of its own."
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


class ErpApi:
    """Calls the API for one tenant as one user or service account."""

    def __init__(
        self,
        settings: ConnectionSettings,
        tokens: Tokens,
        tenant_id: UUID,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._settings = settings
        self._tokens = tokens
        self._tenant_id = tenant_id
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
        headers = {"Accept": "application/json"}
        content = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            # Sorted keys: a retry must send the same bytes to be recognised.
            content = json.dumps(body, sort_keys=True)
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        call = _Call(method, path, params, content, headers)
        token = await self._tokens.current()
        response = await self._answer(call, token, if_unknown)
        if response.status_code == HTTPStatus.UNAUTHORIZED:
            # The API refuses a token before it does anything, so any call can be repeated.
            newer = await self._tokens.instead_of(token)
            if newer is not None:
                token = newer
                response = await self._answer(call, token, if_unknown)
        return self._reply(response, token, if_unknown)

    async def _answer(self, call: _Call, token: str, if_unknown: str | None) -> httpx.Response:
        """The API's answer, or what it means that there is none."""
        _require_tenant(token, self._tenant_id)
        try:
            return await self._patiently(call, token)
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

    async def _patiently(self, call: _Call, token: str) -> httpx.Response:
        """Send, and again after a short wait if the call never arrived or only reads."""
        for wait in connection.RETRY_WAITS:
            try:
                response = await self._once(call, token)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                pass
            else:
                if call.method != "GET" or response.status_code not in _AWAY:
                    return response
            await asyncio.sleep(wait)
        return await self._once(call, token)

    async def _once(self, call: _Call, token: str) -> httpx.Response:
        settings = self._settings
        async with connection.open_client(
            settings.base_url, settings.timeout_seconds, self._transport
        ) as client:
            return await client.request(
                call.method,
                settings.base_url + call.path,
                params=call.params,
                content=call.content,
                headers={**call.headers, "Authorization": f"Bearer {token}"},
            )

    def _reply(self, response: httpx.Response, token: str, if_unknown: str | None) -> ApiReply:
        # A misconfigured proxy or debug page may echo the request's headers.
        text = response.text.replace(token, "[access token]")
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
        advice = self._advice(response.status_code, problem, token, if_unknown)
        raise ErpApiError(self._problem_message(response.status_code, problem, advice))

    def _problem_message(self, status: int, problem: dict[str, Any], advice: str) -> str:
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
        lines.append(f"Next: {advice}")
        return "\n".join(lines)

    def _advice(
        self, status: int, problem: dict[str, Any], token: str, if_unknown: str | None
    ) -> str:
        if status == HTTPStatus.UNAUTHORIZED:
            return self._tokens.give_up(token)
        if status == HTTPStatus.FORBIDDEN:
            return _refusal_advice(
                problem, is_account=claims(token).get("principal_type") == "service"
            )
        if status in _ADVICE_ON:
            return _ADVICE_ON[status](problem)
        if status == HTTPStatus.TOO_MANY_REQUESTS:
            seconds = problem.get("retry_after")
            wait = f"{seconds} seconds" if isinstance(seconds, int) else "a minute"
            return f"wait {wait}, then repeat the call. Nothing was changed."
        if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
            return _after(if_unknown)
        return _ADVICE.get(status, "correct the call; repeating it unchanged fails again.")


_ADVICE: Final[Mapping[int, str]] = {
    HTTPStatus.BAD_REQUEST: (
        "correct the values named above (doc_describe lists the fields) and call again."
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


def _refusal_advice(problem: dict[str, Any], *, is_account: bool) -> str:
    if problem.get("type") == "tenant_suspended":
        return (
            "nobody can work in this company until it is reopened, and no permission changes that."
            " Nothing was changed. Do not repeat the call; tell the user to contact the people who"
            " run this JustERP."
        )
    if is_account:
        return _scope_advice(problem)
    return (
        "this user may not do this. Do not look for a way around it; tell the user which"
        " permission is missing. An administrator can grant it through a role."
    )


def _done_before_advice(problem: dict[str, Any]) -> str:
    """For a repeated request that went through and whose answer is no longer kept."""
    details = problem.get("details")
    records = details.get("records") if isinstance(details, dict) else None
    names = [
        _shorten(f"{record.get('entity')} {record.get('id')}")
        for record in (records if isinstance(records, list) else [])[:MAX_FIELD_PROBLEMS]
        if isinstance(record, dict)
    ]
    found = f" Read it with doc_get: {', '.join(names)}." if names else ""
    return f"nothing is left to do; do not repeat the call with a new key.{found}"


def _scope_advice(problem: dict[str, Any]) -> str:
    """What a service account lacks. Its rights are scopes, never roles."""
    details = problem.get("details")
    missing = details if isinstance(details, dict) else {}
    if missing.get("right") not in _SCOPE_ACTIONS:
        return (
            "the service account may not do this, and the message above says why; another scope"
            " would not change it. Do not look for a way around it; tell the user. It may be a"
            " step that only a person may take, or outside the account's limits."
        )
    scope = _shorten(f"{missing.get('entity')}:{missing['right']}")
    return (
        f"the service account needs the scope {scope}. Do not look for a way around it; tell the"
        " user. An administrator adds it under Access control > Service accounts. If the account"
        " has it already, a person who answers for the account has lost the right themselves; the"
        " page says so."
    )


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


#: What to do next depends on what the answer names.
_ADVICE_ON: Final[Mapping[int, Callable[[dict[str, Any]], str]]] = {
    HTTPStatus.CONFLICT: _conflict_advice,
    HTTPStatus.GONE: _done_before_advice,
}


def _shorten(text: str) -> str:
    """API text on one line: a line break in it could fake a line of this message."""
    text = " ".join(text.split())
    return text if len(text) <= MAX_MESSAGE_CHARS else text[:MAX_MESSAGE_CHARS] + "…"
