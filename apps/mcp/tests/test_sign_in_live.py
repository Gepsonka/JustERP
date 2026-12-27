"""The real MCP server signing in as a service account, against the real API (issue #504).

The account, its secret and its scopes are the engine's own, and the API checks
them for every call. Only the endpoint that signs the token stands in for the
sign-in service: it asks the engine for the claims as the service does.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from erp_core.deps import configure_verifier
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

# The accounts and the live server are the API suite's, the tokens the kernel suite's.
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "apps/api/tests"))
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "packages/erp-core/tests"))
from account_world import ACCOUNTS, ORDER, Account, AccountWorld, account_world
from jwt_helpers import EC_JWK, EC_PEM, StubJwks, make_claims, make_verifier, sign_token
from live_server import live_server
from pilot_fixture import api_request

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]


class Office:
    """A company with service accounts, and MCP servers that sign in as them."""

    def __init__(self, world: AccountWorld, log_dir: Path) -> None:
        self.world = world
        self.url = ""
        self.lifetime = 900
        #: Seconds the next token is older than its answer says.
        self.stale = 0
        self.issued: list[str] = []
        self.refused = 0
        self._log_dir = log_dir

    def router(self) -> APIRouter:
        """The sign-in service's endpoint, with its answers."""
        router = APIRouter()

        @router.post("/auth/service-account/token")
        async def sign_in(request: Request) -> JSONResponse:
            body = await request.json()
            known = await self.world.token(body["client_id"], body["client_secret"])
            if known is None:
                self.refused += 1
                return JSONResponse({"code": "invalid_client"}, status_code=401)
            now = int(time.time())
            claims = make_claims(
                **{
                    "roles": [],
                    **self.world.sign_in.claims[known],
                    "iat": now - self.stale,
                    "exp": now + self.lifetime - self.stale,
                }
            )
            self.stale = 0
            self.issued.append(sign_token(claims, EC_PEM, "ES256", str(EC_JWK["kid"])))
            answer = {"access_token": self.issued[-1], "expires_in": self.lifetime}
            return JSONResponse({**answer, "token_type": "Bearer"})

        return router

    @asynccontextmanager
    async def agent(self, account: Account) -> AsyncIterator[Agent]:
        """A client's session with a server of its own."""
        secret_file = self._log_dir / f"{uuid.uuid4().hex}.secret"
        secret_file.write_text(account.secret + "\n")
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "erp_mcp.server"],
            env={
                "ERP_API_URL": self.url,
                "ERP_API_CLIENT_ID": account.id,
                "ERP_API_CLIENT_SECRET_FILE": str(secret_file),
                "FASTMCP_LOG_LEVEL": "DEBUG",
            },
        )
        log = self._log_dir / f"{uuid.uuid4().hex}.log"
        shown: list[str] = []
        with log.open("w") as errlog:
            async with (
                stdio_client(server, errlog=errlog) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                yield Agent(session, self.world.tenant_id, secret_file, shown)
                shown.append(
                    subprocess.run(  # noqa: ASYNC221 short, and nothing else runs
                        ["/bin/ps", "-axww", "-o", "args="],
                        capture_output=True,
                        text=True,
                        check=True,
                    ).stdout
                )
        shown.append(log.read_text())
        assert "erp_mcp.server" in shown[-2]
        assert "CallToolRequest" in shown[-1]
        for hidden in (account.secret, secret_file.read_text().strip(), *self.issued):
            assert not any(hidden in text for text in shown)


class Agent:
    """One session, and everything the server answered in it."""

    def __init__(
        self, session: ClientSession, tenant_id: uuid.UUID, secret_file: Path, shown: list[str]
    ) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._shown = shown
        self.secret_file = secret_file

    async def ask(self, tool: str, **arguments: Any) -> tuple[bool, str]:
        """Whether the tool failed, and what it said."""
        arguments = {"tenant_id": str(self._tenant_id), "entity": ORDER, **arguments}
        result = await self._session.call_tool(tool, arguments)
        self._shown.append(result.model_dump_json())
        text = "\n".join(part.text for part in result.content if isinstance(part, TextContent))
        return bool(result.isError), text

    async def do(self, tool: str, **arguments: Any) -> dict[str, Any]:
        """A call that must succeed."""
        failed, text = await self.ask(tool, **arguments)
        assert not failed, text
        answer: dict[str, Any] = json.loads(text)
        return answer

    async def refused(self, tool: str, **arguments: Any) -> str:
        """The message of a call that must fail."""
        failed, text = await self.ask(tool, **arguments)
        assert failed, text
        return text

    async def orders(self, note: str) -> int:
        """How many orders carry this note."""
        matches = {"field": "notes", "op": "=", "value": note}
        return len((await self.do("doc_list", filters=matches, limit=50))["items"])


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def office(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[Office]:
    keys = StubJwks()
    keys.document = {"keys": [EC_JWK]}
    verifier, _ = make_verifier(keys)
    with pytest.MonkeyPatch.context() as patch:
        async with account_world(patch) as world:
            office = Office(world, tmp_path_factory.mktemp("mcp-accounts"))
            configure_verifier(verifier)
            async with live_server(router=office.router()) as office.url:
                yield office


def draft(office: Office, note: str) -> dict[str, Any]:
    """The arguments of a create."""
    values = office.world.order_values(notes=note)
    return {"values": values, "idempotency_key": str(uuid.uuid4())}


async def test_an_account_works_past_the_end_of_its_token(
    office: Office, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(office, "lifetime", 2)
    account = await office.world.account()
    before = len(office.issued)
    async with office.agent(account) as agent:
        rights = (await agent.do("doc_describe"))["your_rights"]
        assert "create" in rights
        assert "submit" not in rights
        end = time.monotonic() + 5
        written = 0
        while time.monotonic() < end:
            await agent.do("doc_create", **draft(office, "over the end"))
            written += 1
            await asyncio.sleep(0.2)
        assert await agent.orders("over the end") == written
    assert 3 <= len(office.issued) - before < written


async def test_a_write_with_an_ended_token_is_repeated_and_saved_once(office: Office) -> None:
    account = await office.world.account()
    before = len(office.issued)
    office.stale = 3_600
    async with office.agent(account) as agent:
        await agent.do("doc_create", **draft(office, "ended"))
        assert await agent.orders("ended") == 1
    assert len(office.issued) - before == 2


async def test_a_disabled_account_is_explained_without_a_loop(office: Office) -> None:
    account = await office.world.account()
    refused = office.refused
    async with office.agent(account) as agent:
        await agent.orders("any")
        assert (await office.world.patch(account.id, enabled=False)).status_code == 200
        for _ in range(5):
            said = await agent.refused("doc_create", **draft(office, "disabled"))
            assert "the account was disabled or deleted" in said
            assert "Service accounts" in said
    assert office.refused - refused == 1


async def test_a_new_secret_in_the_file_works_without_a_restart(office: Office) -> None:
    account = await office.world.account()
    async with office.agent(account) as agent:
        await agent.orders("any")
        path = f"{ACCOUNTS}/{account.id}/secrets/{account.secret_id}"
        revoked = await api_request(office.world.person(), "DELETE", path)
        assert revoked.status_code == 204
        assert "its secret was revoked" in await agent.refused("doc_list")
        issued = await office.world.issue(account.id)
        agent.secret_file.write_text(issued.json()["client_secret"])
        await agent.do("doc_create", **draft(office, "new secret"))


async def test_a_missing_scope_is_named_and_works_once_it_is_given(office: Office) -> None:
    account = await office.world.account()
    async with office.agent(account) as agent:
        order = (await agent.do("doc_create", **draft(office, "scopes")))["document"]
        target = {"id": order["id"], "version": order["version"]}
        said = await agent.refused("doc_submit", **target)
        assert "needs the scope sales.SalesOrder:submit" in said

        scopes = [
            {"entity": ORDER, "actions": ["create", "submit"]},
            {"entity": "crm.Customer", "actions": ["read"]},
            {"entity": "inventory.Item", "actions": ["read"]},
        ]
        changed = await office.world.patch(account.id, scopes=scopes)
        assert changed.status_code == 200, changed.text
        assert "submit" in (await agent.do("doc_describe"))["your_rights"]
        assert (await agent.do("doc_submit", **target))["document"]["docstatus"] == 1


async def test_an_account_cannot_name_another_company(office: Office) -> None:
    account = await office.world.account()
    async with office.agent(account) as agent:
        said = await agent.refused("doc_describe", tenant_id=str(uuid.uuid4()))
        assert "Wrong tenant" in said
