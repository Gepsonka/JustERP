"""The real MCP server over stdio against the real API and database (issue #57).

The API runs under uvicorn and verifies real signed tokens; only the key that
signs them is the test's own instead of the auth sidecar's. The MCP server is
the installed program, started the way a client starts it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import socket
import sys
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives.asymmetric import ec
from erp_core.auth import JwtSettings, JwtVerifier
from erp_core.deps import configure_verifier
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import TextContent

# The pilot tenant and the live server belong to the API's test suite.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "api" / "tests"))
from live_server import live_server
from pilot_fixture import pilot_tenant

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]

ORDER = "sales.SalesOrder"
PURCHASE_ORDER = "purchasing.PurchaseOrder"

_KEY_ID = "mcp-test"
_AUDIENCE = "authenticated"
_ISSUER = "https://issuer.test/auth"


@dataclass
class Answer:
    """One tool result: its text, and the data when it succeeded."""

    failed: bool
    text: str
    data: dict[str, Any]


class Agent:
    """An MCP client session of one user in one tenant."""

    def __init__(self, session: ClientSession, tenant_id: uuid.UUID, token: str) -> None:
        self._session = session
        self._tenant_id = tenant_id
        self._token = token

    async def ask(self, tool: str, **arguments: Any) -> Answer:
        arguments = {"tenant_id": str(self._tenant_id), **arguments}
        result = await self._session.call_tool(tool, arguments)
        text = "\n".join(part.text for part in result.content if isinstance(part, TextContent))
        assert self._token not in text
        return Answer(bool(result.isError), text, {} if result.isError else json.loads(text))

    async def do(self, tool: str, **arguments: Any) -> dict[str, Any]:
        """Call a tool that must succeed."""
        answer = await self.ask(tool, **arguments)
        assert not answer.failed, answer.text
        return answer.data

    async def change(self, tool: str, entity: str, **arguments: Any) -> dict[str, Any]:
        """Change a document and return it once the change can be read.

        The API answers just before it commits, so an immediate next call
        could still see the old state.
        """
        document: dict[str, Any] = (await self.do(tool, entity=entity, **arguments))["document"]
        async with asyncio.timeout(10):
            while True:
                seen = await self.ask("doc_get", entity=entity, id=document["id"])
                if not seen.failed and seen.data["document"]["version"] >= document["version"]:
                    return document
                await asyncio.sleep(0.02)


class Shop:
    """The pilot tenant behind a running API, and agents for its users."""

    def __init__(self, url: str, pilot: dict[str, Any], key: Any, log_dir: Path) -> None:
        self.url = url
        self.masters = pilot["masters"]
        self.tenant_id: uuid.UUID = pilot["tenant_id"]
        self._users = pilot["users"]
        self._key = key
        self._log_dir = log_dir

    def token(self, role: str, *, lifetime: int = 300) -> str:
        now = int(time.time())
        claims = {
            "sub": str(self._users[role]["user_id"]),
            "tenant_id": str(self.tenant_id),
            "principal_type": "user",
            "iat": now - 600,
            "exp": now + lifetime,
            "aud": _AUDIENCE,
            "iss": _ISSUER,
        }
        return jwt.encode(claims, self._key, algorithm="ES256", headers={"kid": _KEY_ID})

    @asynccontextmanager
    async def agent(
        self, role: str, *, lifetime: int = 300, url: str | None = None
    ) -> AsyncIterator[Agent]:
        token = self.token(role, lifetime=lifetime)
        server = StdioServerParameters(
            command=sys.executable,
            args=["-m", "erp_mcp.server"],
            env={"ERP_API_URL": url or self.url, "ERP_API_TOKEN": token},
        )
        log = self._log_dir / f"{uuid.uuid4().hex}.log"
        with log.open("w") as errlog:
            async with (
                stdio_client(server, errlog=errlog) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                yield Agent(session, self.tenant_id, token)
        assert token not in log.read_text()

    def order(self, **changes: Any) -> dict[str, Any]:
        """Values of a valid sales order."""
        return {
            "customer": self.masters["customer"]["id"],
            "order_date": "2026-03-02",
            "lines": [{"item": self.masters["item_a"]["id"], "qty": "2"}],
            **changes,
        }


def _published_key(key: ec.EllipticCurvePrivateKey) -> dict[str, Any]:
    numbers = key.public_key().public_numbers()

    def encode(number: int) -> str:
        return base64.urlsafe_b64encode(number.to_bytes(32, "big")).rstrip(b"=").decode()

    point = {"x": encode(numbers.x), "y": encode(numbers.y)}
    return {"keys": [{"kty": "EC", "crv": "P-256", "kid": _KEY_ID, **point}]}


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def shop(tmp_path_factory: pytest.TempPathFactory) -> AsyncIterator[Shop]:
    key = ec.generate_private_key(ec.SECP256R1())

    async def published_keys() -> dict[str, Any]:
        return _published_key(key)

    settings = JwtSettings(jwks_url="https://unused.test", audience=_AUDIENCE, issuer=_ISSUER)
    configure_verifier(JwtVerifier(settings, loader=published_keys))
    try:
        async with pilot_tenant("mcp", with_other=False) as pilot, live_server() as url:
            yield Shop(url, pilot, key, tmp_path_factory.mktemp("mcp-logs"))
    finally:
        configure_verifier(None)


async def test_an_agent_creates_and_submits_a_sales_order(shop: Shop) -> None:
    """The acceptance criterion, using only what the tools themselves tell."""
    async with shop.agent("Sales User") as agent:
        types = (await agent.do("doc_describe"))["entities"]
        assert ORDER in {entry["entity"] for entry in types}

        described = await agent.do("doc_describe", entity=ORDER)
        fields = {item["name"]: item for item in described["fields"]}
        assert described["submittable"] is True
        assert {"create", "submit"} <= set(described["your_rights"])
        assert "cancel" not in described["your_rights"]
        assert fields["customer"]["required"] is True
        assert fields["customer"]["links_to"] == "crm.Customer"
        assert "To Deliver" in fields["status"]["choices"]
        rows = {item["name"]: item for item in fields["lines"]["row_fields"]}
        assert rows["item"]["links_to"] == "inventory.Item"
        assert rows["qty"]["required"] is True

        ids = {}
        for entity, master, name in (
            ("crm.Customer", "customer", "customer_name"),
            ("inventory.Item", "item_a", "item_code"),
        ):
            wanted = shop.masters[master]
            found = await agent.do("doc_list", entity=entity, search=wanted[name].lower())
            ids[master] = found["items"][0]["id"]
            assert ids[master] == wanted["id"]

        order = await agent.change(
            "doc_create",
            ORDER,
            idempotency_key=str(uuid.uuid4()),
            values=shop.order(
                customer=ids["customer"], lines=[{"item": ids["item_a"], "qty": "3"}]
            ),
        )
        assert order["docstatus"] == 0
        assert order["grand_total"] == "127.50"

        submitted = await agent.change(
            "doc_submit", ORDER, id=order["id"], version=order["version"]
        )
        assert submitted["docstatus"] == 1
        assert submitted["status"] == "To Deliver"

        stored = await agent.do("doc_get", entity=ORDER, id=order["id"])
        assert stored["document"]["docstatus"] == 1

        listed = await agent.do(
            "doc_list",
            entity=ORDER,
            filters={"field": "status", "op": "=", "value": "To Deliver"},
        )
        row = next(item for item in listed["items"] if item["id"] == order["id"])
        assert row["version"] == submitted["version"]


async def test_lists_page_with_the_cursor(shop: Shop) -> None:
    async with shop.agent("Tenant Admin") as agent:
        seen: list[str] = []
        cursor = None
        for _ in range(2):
            page = await agent.do(
                "doc_list", entity="inventory.Item", limit=1, order_by="-item_code", cursor=cursor
            )
            seen += [item["id"] for item in page["items"]]
            cursor = page["next_cursor"]
        assert seen == [shop.masters["item_b"]["id"], shop.masters["item_a"]["id"]]
        assert cursor is None


async def test_a_retried_create_makes_one_document(shop: Shop) -> None:
    async with shop.agent("Sales User") as agent:
        note = f"retry {uuid.uuid4()}"
        call = {"idempotency_key": str(uuid.uuid4()), "values": shop.order(notes=note)}
        first = await agent.change("doc_create", ORDER, **call)
        again = await agent.do("doc_create", entity=ORDER, **call)
        assert again["document"]["id"] == first["id"]
        assert "already_done" in again

        matches = {"field": "notes", "op": "=", "value": note}
        assert len((await agent.do("doc_list", entity=ORDER, filters=matches))["items"]) == 1

        call["values"] = shop.order(notes="something else")
        reused = await agent.ask("doc_create", entity=ORDER, **call)
        assert reused.failed
        assert "HTTP 422" in reused.text


async def test_a_version_conflict_says_how_to_go_on(shop: Shop) -> None:
    async with shop.agent("Sales User") as agent:
        order = await agent.change(
            "doc_create", ORDER, idempotency_key=str(uuid.uuid4()), values=shop.order()
        )
        target = {"id": order["id"], "version": order["version"]}
        changed = await agent.change("doc_update", ORDER, **target, values={"notes": "first"})
        assert changed["version"] > order["version"]

        stale_update = await agent.ask(
            "doc_update", entity=ORDER, **target, values={"notes": "second"}
        )
        stale_submit = await agent.ask("doc_submit", entity=ORDER, **target)
        for refused in (stale_update, stale_submit):
            assert refused.failed
            assert "HTTP 409" in refused.text
            assert f"now at version {changed['version']}" in refused.text
            assert "doc_get" in refused.text

        stored = await agent.do("doc_get", entity=ORDER, id=order["id"])
        assert stored["document"]["notes"] == "first"
        assert stored["document"]["docstatus"] == 0


async def test_validation_errors_name_the_fields(shop: Shop) -> None:
    async with shop.agent("Sales User") as agent:
        values = shop.order(order_date="tomorrow")
        del values["customer"]
        refused = await agent.ask(
            "doc_create", entity=ORDER, idempotency_key=str(uuid.uuid4()), values=values
        )
        assert refused.failed
        assert "validation_error (HTTP 400)" in refused.text
        assert "- customer: " in refused.text
        assert "- order_date: " in refused.text


async def test_missing_permissions_are_refused_like_for_a_person(shop: Shop) -> None:
    async with shop.agent("Purchase User") as agent:
        refused = await agent.ask(
            "doc_create", entity=ORDER, idempotency_key=str(uuid.uuid4()), values=shop.order()
        )
        assert refused.failed
        assert "forbidden (HTTP 403)" in refused.text
        assert "create" in refused.text


async def test_only_a_manager_cancels(shop: Shop) -> None:
    async with shop.agent("Sales User") as seller, shop.agent("Sales Manager") as manager:
        order = await seller.change(
            "doc_create", ORDER, idempotency_key=str(uuid.uuid4()), values=shop.order()
        )
        order = await seller.change("doc_submit", ORDER, id=order["id"], version=order["version"])
        target = {"id": order["id"], "version": order["version"]}
        refused = await seller.ask("doc_cancel", entity=ORDER, **target)
        assert "HTTP 403" in refused.text
        cancelled = await manager.change("doc_cancel", ORDER, **target)
        assert cancelled["docstatus"] == 2


async def test_workflow_actions(shop: Shop) -> None:
    async with (
        shop.agent("Purchase User") as buyer,
        shop.agent("Purchase Manager") as manager,
    ):
        workflow = (await buyer.do("doc_describe", entity=PURCHASE_ORDER))["workflow"]
        actions = {action["name"]: action for action in workflow["actions"]}
        assert actions["Submit for Approval"]["roles"] == ["Purchase User"]
        assert actions["Reject"]["require_comment"] is True

        order = await buyer.change(
            "doc_create",
            PURCHASE_ORDER,
            idempotency_key=str(uuid.uuid4()),
            values={
                "supplier": shop.masters["supplier"]["id"],
                "order_date": "2026-03-02",
                "lines": [{"item": shop.masters["item_b"]["id"], "qty": "1", "rate": "5"}],
            },
        )
        pending = await buyer.change(
            "doc_workflow_action",
            PURCHASE_ORDER,
            id=order["id"],
            version=order["version"],
            action="Submit for Approval",
        )
        assert pending["workflow_state"] == "Pending Approval"

        reject = {"id": order["id"], "version": pending["version"], "action": "Reject"}
        silent = await manager.ask("doc_workflow_action", entity=PURCHASE_ORDER, **reject)
        assert "- comment: " in silent.text
        rejected = await manager.change(
            "doc_workflow_action", PURCHASE_ORDER, **reject, comment="Too early"
        )
        assert rejected["workflow_state"] == "Rejected"


async def test_another_tenant_is_refused(shop: Shop) -> None:
    async with shop.agent("Sales User") as agent:
        refused = await agent.ask("doc_describe", tenant_id=str(uuid.uuid4()))
        assert refused.failed
        assert "Wrong tenant" in refused.text
        assert "Nothing was sent" in refused.text


async def test_an_expired_token_is_named_as_the_cause(shop: Shop) -> None:
    async with shop.agent("Sales User", lifetime=-60) as agent:
        refused = await agent.ask("doc_list", entity=ORDER)
        assert refused.failed
        assert "HTTP 401" in refused.text
        assert "it has expired" in refused.text


async def test_an_api_that_is_down(shop: Shop) -> None:
    with socket.socket() as unused:
        # Bound but not listening: connections are refused.
        unused.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{unused.getsockname()[1]}"
        async with shop.agent("Sales User", url=url) as agent:
            refused = await agent.ask(
                "doc_create", entity=ORDER, idempotency_key=str(uuid.uuid4()), values=shop.order()
            )
    assert refused.failed
    assert "cannot be reached" in refused.text
    assert "Nothing was changed" in refused.text
