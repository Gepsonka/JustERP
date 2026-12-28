"""Signing in with a service account's secret: settings, renewal, refusals (issue #504)."""

from __future__ import annotations

import asyncio
import json
import logging
import traceback
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from erp_mcp import connection, documents, server
from erp_mcp.api import ErpApi
from erp_mcp.errors import ErpApiError
from erp_mcp.settings import AccountSecret, ConnectionSettings, check_start, load_settings
from erp_mcp.sign_in import HOLD_SECONDS, AccountSignIn, SignIns
from mcp_scripted import TENANT, ScriptedApi, make_token

SECRET = "jerp_sa_hunter2-of-the-tests"
CLIENT_ID = str(uuid4())
ENTITY = "sales.SalesOrder"
DOCUMENT_ID = uuid4()
LIFETIME = 900
ACCOUNT_ENV = {
    "ERP_API_URL": "https://erp.test",
    "ERP_API_CLIENT_ID": CLIENT_ID,
    "ERP_API_CLIENT_SECRET": SECRET,
}

Answer = Callable[[httpx.Request], httpx.Response]


class Clock:
    """Time that passes when a test says so."""

    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


class JustErp:
    """The sign-in service and the API behind one address, both scripted."""

    def __init__(self) -> None:
        self.asked: list[httpx.Request] = []
        self.called: list[httpx.Request] = []
        self.issued: list[str] = []
        #: Instead of a token; None gives one.
        self.sign_in_answer: Answer | None = None
        self.api_answer: Answer = lambda _: httpx.Response(200, json={"id": "1", "version": 1})
        #: Tokens the API does not take, or None for all of them.
        self.dead: set[str] | None = set()
        self.clock = Clock()
        self.account = AccountSecret("https://erp.test", CLIENT_ID, SECRET)
        self.sign_in = AccountSignIn(self.account, transport=self.transport, clock=self.clock)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.answer)

    async def answer(self, request: httpx.Request) -> httpx.Response:
        if request.url.path != "/auth/service-account/token":
            self.called.append(request)
            token = request.headers["Authorization"].removeprefix("Bearer ")
            if self.dead is None or token in self.dead:
                return httpx.Response(401, json={"type": "unauthorized", "title": "Invalid"})
            return self.api_answer(request)
        self.asked.append(request)
        await asyncio.sleep(0)  # Others get their turn, as over a network.
        if self.sign_in_answer is not None:
            return self.sign_in_answer(request)
        self.issued.append(make_token(principal_type="service", jti=len(self.issued)))
        return httpx.Response(200, json={"access_token": self.issued[-1], "expires_in": LIFETIME})

    @property
    def api(self) -> ErpApi:
        settings = ConnectionSettings("https://erp.test", self.account)
        return ErpApi(settings, self.sign_in, TENANT, transport=self.transport)

    async def read(self) -> dict[str, Any]:
        return await documents.get_document(self.api, ENTITY, DOCUMENT_ID)

    async def create(self) -> dict[str, Any]:
        return await documents.create_document(
            self.api, ENTITY, {"notes": "x"}, idempotency_key="order-1234"
        )


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(connection, "RETRY_WAITS", (0.0, 0.0))


@pytest.fixture
def erp() -> JustErp:
    return JustErp()


def refusing(request: httpx.Request) -> httpx.Response:
    # Worse than the real service, which never repeats what it was sent.
    return httpx.Response(401, json={"code": "invalid_client", "message": request.content.decode()})


def unreachable(_: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError(f"scripted, with {SECRET}")


# --- settings ----------------------------------------------------------------


def test_the_account_comes_from_the_environment() -> None:
    settings = load_settings(ACCOUNT_ENV)
    assert settings.credentials == AccountSecret("https://erp.test", CLIENT_ID, SECRET)
    assert SECRET not in repr(settings) + repr(settings.credentials)


def test_the_secret_can_come_from_a_file(tmp_path: Path) -> None:
    file = tmp_path / "secret"
    env = {**ACCOUNT_ENV, "ERP_API_CLIENT_SECRET": "", "ERP_API_CLIENT_SECRET_FILE": str(file)}
    check_start(env)  # The file may appear later.
    with pytest.raises(ErpApiError, match="Cannot read the file named by ERP_API_CLIENT_SECRET"):
        load_settings(env)
    for secret in (SECRET, "jerp_sa_another"):
        file.write_text(f"{secret}\n")
        credentials = load_settings(env).credentials
        assert isinstance(credentials, AccountSecret)
        assert credentials.client_secret == secret


def test_sign_in_may_have_an_address_of_its_own() -> None:
    settings = load_settings({**ACCOUNT_ENV, "ERP_AUTH_URL": "http://127.0.0.1:8001/"})
    assert isinstance(settings.credentials, AccountSecret)
    assert settings.credentials.sign_in_url == "http://127.0.0.1:8001"
    assert settings.base_url == "https://erp.test"


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"ERP_API_TOKEN": make_token()}, r"either an access token \(ERP_API_TOKEN\) or a service"),
        ({"ERP_API_TOKEN_FILE": "/nowhere"}, "either an access token"),
        ({"ERP_API_CLIENT_SECRET_FILE": "/nowhere"}, "Set only one of ERP_API_CLIENT_SECRET and"),
        ({"ERP_API_CLIENT_SECRET": ""}, "without the account's secret"),
        ({"ERP_API_CLIENT_ID": ""}, "without ERP_API_CLIENT_ID"),
        ({"ERP_API_CLIENT_ID": SECRET}, "is not a client ID"),
        ({"ERP_API_CLIENT_SECRET": f"{SECRET} {SECRET}"}, "malformed"),
        ({"ERP_API_CLIENT_SECRET": SECRET * 20}, "malformed"),
        ({"ERP_API_URL": ""}, "ERP_API_URL is not set"),
        ({"ERP_AUTH_URL": "http://erp.test"}, "ERP_AUTH_URL uses http"),
        ({"ERP_AUTH_URL": f"https://me:{SECRET}@erp.test"}, "ERP_AUTH_URL must be"),
        ({"ERP_API_TIMEOUT_SECONDS": "0"}, "ERP_API_TIMEOUT_SECONDS"),
    ],
)
def test_a_contradictory_setup_stops_the_server_at_the_start(
    changes: dict[str, str], message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = {**ACCOUNT_ENV, **changes}
    with pytest.raises(ErpApiError, match=message) as failure:
        load_settings(env)
    assert SECRET not in str(failure.value)

    for name, value in env.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(server.mcp, "run", lambda: pytest.fail("started"))
    with pytest.raises(SystemExit) as stopped:
        server.main()
    assert stopped.value.code == f"erp-mcp cannot start: {failure.value}"


def test_the_developer_tools_start_without_any_settings() -> None:
    check_start({})
    check_start({"ERP_API_URL": "http://127.0.0.1:8000"})


# --- a token and its renewal -------------------------------------------------


async def test_one_token_serves_many_calls(erp: JustErp) -> None:
    for _ in range(3):
        await erp.read()
    assert len(erp.asked) == 1
    sent = erp.asked[0]
    assert str(sent.url) == "https://erp.test/auth/service-account/token"
    assert json.loads(sent.content) == {"client_id": CLIENT_ID, "client_secret": SECRET}
    assert {call.headers["Authorization"] for call in erp.called} == {f"Bearer {erp.issued[0]}"}


async def test_the_token_is_renewed_before_it_ends(erp: JustErp) -> None:
    await erp.read()
    erp.clock.now += LIFETIME * 0.74
    await erp.read()
    assert len(erp.issued) == 1
    erp.clock.now += LIFETIME * 0.17
    await erp.read()
    assert len(erp.issued) == 2
    assert erp.called[-1].headers["Authorization"] == f"Bearer {erp.issued[1]}"


async def test_servers_started_together_renew_at_different_times() -> None:
    fleet = [JustErp() for _ in range(40)]
    for one in fleet:
        await one.read()
        one.clock.now += LIFETIME * 0.825
        await one.read()
    renewed = sum(len(one.issued) == 2 for one in fleet)
    assert 0 < renewed < len(fleet)


async def test_calls_at_once_share_one_renewal(erp: JustErp) -> None:
    await asyncio.gather(*(erp.read() for _ in range(10)))
    assert len(erp.asked) == 1
    erp.clock.now += LIFETIME
    await asyncio.gather(*(erp.read() for _ in range(10)))
    assert len(erp.asked) == 2


async def test_a_cancelled_call_does_not_take_the_token_from_the_others(erp: JustErp) -> None:
    first = asyncio.create_task(erp.read())
    second = asyncio.create_task(erp.read())
    await asyncio.sleep(0)
    first.cancel()
    assert (await second)["document"]["id"] == "1"
    assert len(erp.asked) == 1


# --- a token the API refuses -------------------------------------------------


async def test_a_refused_token_is_renewed_and_the_same_call_repeated(erp: JustErp) -> None:
    await erp.read()
    erp.dead = {erp.issued[0]}
    await erp.create()
    refused, repeated = erp.called[-2:]
    assert repeated.headers["Authorization"] == f"Bearer {erp.issued[1]}"
    assert repeated.headers["Idempotency-Key"] == refused.headers["Idempotency-Key"]
    assert (repeated.method, repeated.url, repeated.content) == (
        refused.method,
        refused.url,
        refused.content,
    )


async def test_calls_refused_at_once_share_one_renewal(erp: JustErp) -> None:
    await erp.read()
    erp.dead = {erp.issued[0]}
    await asyncio.gather(*(erp.read() for _ in range(10)))
    assert len(erp.asked) == 2


async def test_a_late_refusal_does_not_throw_the_new_token_away(erp: JustErp) -> None:
    old = await erp.sign_in.current()
    newer = await erp.sign_in.instead_of(old)
    assert newer != old
    assert await erp.sign_in.instead_of(old) == newer
    assert len(erp.asked) == 2


async def test_a_new_token_that_is_refused_too_ends_the_attempts(erp: JustErp) -> None:
    erp.dead = None
    with pytest.raises(ErpApiError, match=r"refuses its new token.*belong to the same JustERP"):
        await erp.create()
    assert (len(erp.asked), len(erp.called)) == (2, 2)
    for _ in range(5):
        with pytest.raises(ErpApiError, match=r"refuses its new token.*does not ask again for 60"):
            await erp.create()
    assert (len(erp.asked), len(erp.called)) == (2, 2)
    erp.dead = set()
    erp.clock.now += HOLD_SECONDS
    await erp.create()


# --- an account that may not sign in -----------------------------------------


async def test_a_disabled_account_is_explained_and_not_asked_for_in_a_loop(erp: JustErp) -> None:
    await erp.read()
    erp.dead = {erp.issued[0]}
    erp.sign_in_answer = refusing
    for _ in range(20):
        with pytest.raises(ErpApiError) as failure:
            await erp.create()
        for part in ("disabled", "revoked", "suspended", "tell the user", "Nothing was changed"):
            assert part in str(failure.value)
    assert len(erp.asked) == 2

    # Enabled again: the next attempt after the pause works, without a restart.
    erp.sign_in_answer = None
    erp.clock.now += HOLD_SECONDS - 1
    with pytest.raises(ErpApiError, match="for 1 seconds"):
        await erp.create()
    erp.clock.now += 1
    await erp.create()
    assert len(erp.asked) == 3


async def test_another_secret_is_tried_at_once() -> None:
    sign_ins = SignIns()
    settings = load_settings(ACCOUNT_ENV)
    first = sign_ins.tokens(settings)
    assert sign_ins.tokens(load_settings(ACCOUNT_ENV)) is first
    other = load_settings({**ACCOUNT_ENV, "ERP_API_CLIENT_SECRET": "jerp_sa_new"})
    assert sign_ins.tokens(other) is not first


async def test_the_account_works_in_its_own_company_only(erp: JustErp) -> None:
    settings = ConnectionSettings("https://erp.test", erp.account)
    api = ErpApi(settings, erp.sign_in, uuid4(), transport=erp.transport)
    with pytest.raises(ErpApiError, match="Wrong tenant"):
        await documents.create_document(api, ENTITY, {}, idempotency_key="order-1234")
    assert erp.called == []


# --- a service that is away --------------------------------------------------


@pytest.mark.parametrize("answer", [unreachable, lambda _: httpx.Response(503)])
async def test_a_sign_in_service_that_is_away_is_asked_three_times(
    erp: JustErp, answer: Answer
) -> None:
    erp.sign_in_answer = answer
    with pytest.raises(ErpApiError, match=r"sign-in service .* Nothing was sent to the API"):
        await erp.create()
    assert (len(erp.asked), len(erp.called)) == (3, 0)
    erp.sign_in_answer = None
    await erp.create()


async def test_a_short_outage_of_sign_in_goes_unnoticed(erp: JustErp) -> None:
    def once(request: httpx.Request) -> httpx.Response:
        erp.sign_in_answer = None
        return unreachable(request)

    erp.sign_in_answer = once
    await erp.create()
    assert len(erp.asked) == 2


@pytest.mark.parametrize("answer", [unreachable, lambda _: httpx.Response(429)])
async def test_the_old_token_is_used_while_it_lasts(erp: JustErp, answer: Answer) -> None:
    await erp.read()
    erp.sign_in_answer = answer
    erp.clock.now += LIFETIME * 0.91
    await erp.read()
    asked = len(erp.asked)
    await erp.read()
    assert len(erp.asked) == asked  # Not again for every call.
    erp.clock.now += LIFETIME * 0.1
    with pytest.raises(ErpApiError):
        await erp.read()
    assert {call.headers["Authorization"] for call in erp.called} == {f"Bearer {erp.issued[0]}"}


@pytest.mark.parametrize(("header", "seconds"), [("7", 7), ("", 60), ("nan", 60), ("1e9", 3600)])
async def test_a_limit_on_sign_ins_is_respected(erp: JustErp, header: str, seconds: int) -> None:
    erp.sign_in_answer = lambda _: httpx.Response(429, headers={"X-Retry-After": header})
    for _ in range(3):
        with pytest.raises(ErpApiError, match=f"too many sign-ins.* for {seconds} seconds"):
            await erp.read()
    assert len(erp.asked) == 1
    erp.sign_in_answer = None
    erp.clock.now += seconds
    await erp.read()


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404, text="nothing here"),
        httpx.Response(307, headers={"location": "https://evil.test/"}),
        httpx.Response(200, text="<html>welcome</html>"),
        httpx.Response(200, json={"access_token": "x\r\nX-Evil: 1", "expires_in": 900}),
        httpx.Response(200, json={"access_token": make_token(), "expires_in": None}),
    ],
)
async def test_an_address_without_a_sign_in_service_is_named(
    erp: JustErp, answer: httpx.Response
) -> None:
    erp.sign_in_answer = lambda _: answer
    with pytest.raises(ErpApiError, match=r"not from a JustERP sign-in service.*ERP_AUTH_URL"):
        await erp.read()
    assert [request.url.host for request in erp.asked] == ["erp.test"]


async def test_a_call_that_never_arrived_is_sent_again(erp: JustErp) -> None:
    erp.api_answer = unreachable
    with pytest.raises(ErpApiError, match=r"cannot be reached .* Nothing was changed"):
        await erp.create()
    assert len(erp.called) == 3


async def test_only_reads_are_repeated_after_an_unclear_answer(erp: JustErp) -> None:
    erp.api_answer = lambda _: httpx.Response(503, json={"title": "restarting"})
    with pytest.raises(ErpApiError):
        await erp.read()
    assert len(erp.called) == 3
    with pytest.raises(ErpApiError, match="may or may not have been saved"):
        await erp.create()
    assert len(erp.called) == 4


# --- what a missing scope looks like -----------------------------------------


async def refusal(erp: JustErp, **problem: Any) -> str:
    body = {"type": "forbidden", "title": "Not allowed", **problem}
    erp.api_answer = lambda _: httpx.Response(403, json=body)
    with pytest.raises(ErpApiError) as failure:
        await erp.create()
    return str(failure.value)


async def test_a_refusal_names_the_missing_scope(erp: JustErp) -> None:
    said = await refusal(erp, details={"entity": ENTITY, "right": "create"})
    assert "needs the scope sales.SalesOrder:create" in said
    assert "role" not in said


@pytest.mark.parametrize("details", [None, "x", {"entity": ENTITY, "right": "access"}])
async def test_a_refusal_for_another_reason_promises_no_scope(erp: JustErp, details: Any) -> None:
    said = await refusal(erp, detail="A person must do this", details=details)
    assert "A person must do this" in said
    assert "another scope would not change it" in said


async def test_a_person_is_sent_to_their_role() -> None:
    api = ScriptedApi(
        lambda _: httpx.Response(403, json={"details": {"entity": ENTITY, "right": "create"}})
    )
    with pytest.raises(ErpApiError, match="through a role"):
        await documents.get_document(api.client(), ENTITY, DOCUMENT_ID)


async def test_nobody_looks_for_a_right_in_a_suspended_company(erp: JustErp) -> None:
    """The token still lives, and neither a role nor a scope would help."""
    suspended = {"type": "tenant_suspended", "title": "Company suspended"}
    person = ScriptedApi(lambda _: httpx.Response(403, json=suspended))
    with pytest.raises(ErpApiError) as failure:
        await documents.get_document(person.client(), ENTITY, DOCUMENT_ID)
    for said in (str(failure.value), await refusal(erp, **suspended)):
        assert "until it is reopened" in said
        assert "contact the people who run" in said
        assert "scope" not in said
        assert "through a role" not in said


# --- the secret stays inside -------------------------------------------------


@pytest.fixture
def everything_logged(caplog: pytest.LogCaptureFixture) -> Iterator[pytest.LogCaptureFixture]:
    with caplog.at_level(logging.DEBUG):
        yield caplog


@pytest.mark.parametrize(
    "answer",
    [
        None,
        refusing,
        unreachable,
        lambda request: httpx.Response(500, content=request.content),
        lambda request: httpx.Response(418, content=request.content),
        lambda request: httpx.Response(429, content=request.content),
        lambda request: httpx.Response(200, content=request.content),
    ],
)
async def test_the_secret_and_the_token_show_nowhere(
    erp: JustErp, answer: Answer | None, everything_logged: pytest.LogCaptureFixture
) -> None:
    erp.sign_in_answer = answer
    erp.api_answer = lambda request: httpx.Response(
        400, json={"title": request.headers["Authorization"]}
    )
    with pytest.raises(ErpApiError) as failure:
        await erp.create()
    shown = [
        str(failure.value),
        repr(failure.value),
        "".join(traceback.format_exception(failure.value)),
        repr(erp.sign_in),
        repr(vars(erp.sign_in)),
        everything_logged.text,
    ]
    for hidden in (SECRET, *erp.issued):
        assert not any(hidden in text for text in shown)
