# ruff: noqa: S608 - table names come from the list below, values are bound.
"""A tenant with documents, and service accounts that really sign in (issue #412).

Accounts are made through the management API and get their token claims from the
engine's internal endpoint, so a test goes the whole way except for the signature:
the stand-in for the sign-in service maps a random token to the claims.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import UUID

import asyncpg
import httpx
from erp_api.auth_admin import AuthAdminClient, set_admin_client
from erp_api.internal import create_internal_app
from erp_api.main import create_app
from erp_core import deps
from erp_core.auth import JwtVerifier, TokenVerificationError
from erp_core.deps import configure_verifier
from erp_core.kernel.account_admin import hash_secret
from erp_core.testing import create_identity_user
from erp_core.testing.identity import identity_connection
from fastapi import FastAPI
from pilot_fixture import ADMIN_DSN, PILOT_ROLE_GRANTS, api_request, app_for, pilot_tenant

ACCOUNTS = "/api/v1/access/service-accounts"
INTERNAL_SECRET = "account-world-internal"
ORDER, CUSTOMER, ITEM = "sales.SalesOrder", "crm.Customer", "inventory.Item"
#: What drafting a sales order takes: the order, and reading what it links to.
DRAFTING: tuple[dict[str, Any], ...] = (
    {"entity": ORDER, "actions": ["create"]},
    {"entity": CUSTOMER, "actions": ["read"]},
    {"entity": ITEM, "actions": ["read"]},
)


class _SignIn:
    """The sign-in service's two jobs here: identity users and verified tokens."""

    def __init__(self) -> None:
        self.claims: dict[str, dict[str, Any]] = {}
        self.identities: set[UUID] = set()
        self.refuses = False

    async def verify_token(self, token: str) -> dict[str, Any]:
        try:
            return self.claims[token]
        except KeyError:
            raise TokenVerificationError("unknown test token") from None

    async def create_user(
        self, email: str, *, password: str | None = None, email_verified: bool = False
    ) -> str:
        assert password is None
        assert not email_verified
        user_id = uuid.uuid4()
        await create_identity_user(None, user_id, email)  # type: ignore[arg-type]
        self.identities.add(user_id)
        return str(user_id)

    async def delete_user(self, user_id: str) -> None:
        async with identity_connection() as connection:
            await connection.execute(
                'DELETE FROM identity."user" WHERE id = $1::uuid', str(user_id)
            )
        self.identities.discard(UUID(user_id))


@dataclass
class Account:
    """A service account and the token of its first secret."""

    world: AccountWorld
    id: str
    user_id: str
    secret: str
    secret_id: str
    token: str

    async def call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """One request with the account's token."""
        return await self.world.call(self.token, method, path, **kwargs)

    async def order(self, **values: Any) -> httpx.Response:
        """Draft a sales order."""
        return await self.call(
            "POST", f"/api/v1/resource/{ORDER}", json=self.world.order_values(**values)
        )


@dataclass
class AccountWorld:
    """The tenant, its people and the app."""

    admin: asyncpg.Connection
    shop: dict[str, Any]
    sign_in: _SignIn
    app: FastAPI = field(default_factory=create_app)

    @property
    def tenant_id(self) -> UUID:
        """The tenant every account belongs to."""
        return cast("UUID", self.shop["tenant_id"])

    def user_id(self, role: str = "Tenant Admin") -> UUID:
        """The person holding a pilot role."""
        return cast("UUID", self.shop["users"][role]["user_id"])

    def person(self, role: str = "Tenant Admin", *extra_roles: str) -> FastAPI:
        """The app as one person."""
        roles = (*PILOT_ROLE_GRANTS[role], *extra_roles)
        return app_for(self.shop["users"][role], roles)

    async def call(self, token: str, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """One request with a bearer token."""
        headers = {"Authorization": f"Bearer {token}", **kwargs.pop("headers", {})}
        return await api_request(self.app, method, path, headers=headers, **kwargs)

    def order_values(self, **values: Any) -> dict[str, Any]:
        """A valid sales order."""
        masters = self.shop["masters"]
        return {
            "customer": masters["customer"]["id"],
            "order_date": "2026-03-02",
            "currency_code": "USD",
            "lines": [{"item": masters["item_a"]["id"], "qty": "2", "rate": "42.50"}],
            **values,
        }

    async def create(
        self,
        scopes: Sequence[Mapping[str, Any]] = DRAFTING,
        *,
        by: FastAPI | None = None,
        **values: Any,
    ) -> httpx.Response:
        """Create an account through the API."""
        body = {"name": f"Shop {uuid.uuid4().hex[:8]}", "scopes": list(scopes), **values}
        return await api_request(by or self.person(), "POST", ACCOUNTS, json=body)

    async def account(
        self,
        scopes: Sequence[Mapping[str, Any]] = DRAFTING,
        *,
        by: FastAPI | None = None,
        **values: Any,
    ) -> Account:
        """An account that is signed in."""
        created = await self.create(scopes, by=by, **values)
        assert created.status_code == 201, created.text
        body = created.json()
        issued = await self.issue(body["id"], by=by)
        assert issued.status_code == 201, issued.text
        secret = issued.json()
        token = await self.token(body["id"], secret["client_secret"])
        assert token is not None
        return Account(
            self, body["id"], body["user_id"], secret["client_secret"], secret["id"], token
        )

    async def issue(
        self, account_id: str, *, by: FastAPI | None = None, **values: Any
    ) -> httpx.Response:
        """Issue a secret through the API."""
        path = f"{ACCOUNTS}/{account_id}/secrets"
        return await api_request(by or self.person(), "POST", path, json=values)

    async def token(self, account_id: str, secret: str) -> str | None:
        """Exchange a secret as the sign-in service does; ``None`` when it is refused."""
        answer = await api_request(
            create_internal_app(),
            "POST",
            "/internal/v1/service-account-claims",
            headers={"Authorization": f"Bearer {INTERNAL_SECRET}"},
            json={"account_id": account_id, "secret_hash": hash_secret(secret)},
        )
        if answer.status_code == 404:
            return None
        assert answer.status_code == 200, answer.text
        token = uuid.uuid4().hex
        self.sign_in.claims[token] = {"sub": answer.json()["sub"], **answer.json()["claims"]}
        return token

    async def patch(
        self, account_id: str, *, by: FastAPI | None = None, **values: Any
    ) -> httpx.Response:
        """Change an account at its current version."""
        version = await self.admin.fetchval(
            "SELECT version FROM core.service_account WHERE id = $1", UUID(account_id)
        )
        body = {"version": version, **values}
        return await api_request(
            by or self.person(), "PATCH", f"{ACCOUNTS}/{account_id}", json=body
        )

    @asynccontextmanager
    async def without_role(self, role: str, holder: str) -> AsyncIterator[None]:
        """Take a role from a person for the length of the block."""
        args = (self.tenant_id, self.user_id(holder), role)
        await self.admin.execute(
            "DELETE FROM core.user_role WHERE tenant_id = $1 AND user_id = $2 AND role_id ="
            " (SELECT id FROM core.role WHERE tenant_id = $1 AND name = $3)",
            *args,
        )
        try:
            yield
        finally:
            await self.admin.execute(
                "INSERT INTO core.user_role (tenant_id, user_id, role_id)"
                " SELECT $1, $2, id FROM core.role WHERE tenant_id = $1 AND name = $3",
                *args,
            )


@asynccontextmanager
async def account_world(monkeypatch: Any) -> AsyncIterator[AccountWorld]:
    """The world for one test file."""
    monkeypatch.setenv("AUTH_INTERNAL_SECRET", INTERNAL_SECRET)
    # A module of tests makes more requests than a person in a minute.
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "false")
    sign_in = _SignIn()
    previous = deps._verifier
    async with pilot_tenant("accounts", slug_prefix="t412", with_other=False) as shop:
        configure_verifier(cast("JwtVerifier", sign_in))
        set_admin_client(cast("AuthAdminClient", sign_in))
        admin = await asyncpg.connect(ADMIN_DSN)
        await admin.executemany(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            [(shop["tenant_id"], module) for module in ("import_export", "reporting")],
        )
        try:
            yield AccountWorld(admin, shop, sign_in)
        finally:
            configure_verifier(previous)
            set_admin_client(None)
            for table in (
                "core.service_account",
                "core.idempotency_key",
                "core.comment",
                "core.doc_share",
                "core.attachment",
                "core.user_permission",
                "import_export.transfer_job",
                "meta.customization",
            ):
                await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", shop["tenant_id"])
            for user_id in list(sign_in.identities):
                await sign_in.delete_user(str(user_id))
            await admin.close()
