"""A scripted API for the MCP server's tests, and unsigned tokens for it."""

from __future__ import annotations

import base64
import json
import time
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import httpx
from erp_mcp.api import ErpApi
from erp_mcp.settings import ConnectionSettings
from erp_mcp.sign_in import FinishedToken

TENANT = uuid4()


def make_token(**claims: Any) -> str:
    """An unsigned token: the MCP server reads claims, only the API verifies them."""
    payload = {"tenant_id": str(TENANT), "exp": int(time.time()) + 300, **claims}

    def encode(part: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(part).encode()).rstrip(b"=").decode()

    return f"{encode({'alg': 'ES256'})}.{encode(payload)}.c2lnbmF0dXJl"


class ScriptedApi:
    """Answers with ``answer`` and records what was sent."""

    def __init__(self, answer: Callable[[httpx.Request], httpx.Response]) -> None:
        self.requests: list[httpx.Request] = []
        self._answer = answer
        self.token = make_token()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._answer(request)

    def client(self, tenant_id: UUID = TENANT) -> ErpApi:
        settings = ConnectionSettings("https://erp.test", self.token)
        tokens = FinishedToken(self.token)
        return ErpApi(settings, tokens, tenant_id, transport=httpx.MockTransport(self))
