"""User management, invitations and self-service profile (issue #215).

Runs against the branch's private stack (per-test tenants; everything
seeded is deleted afterwards). The JWT layer is stubbed via
``dependency_overrides`` (as in ``test_session.py``); the auth sidecar's
admin API is faked through ``set_admin_client`` so no network or real
credentials are involved. One test exercises the real JWT verifier with a
stub JWKS to prove a deactivated member's token is rejected at
verification time.
"""

from __future__ import annotations

import asyncio
import base64
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import jwt
import pytest
import pytest_asyncio
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from erp_api.auth_admin import (
    AuthConfig,
    AuthUserExistsError,
    AuthUserInfo,
    set_admin_client,
)
from erp_api.main import create_app
from erp_api.users import VerifiedClaims, get_verified_claims
from erp_core import errors as core_errors
from erp_core.auth import JwtSettings, JwtVerifier
from erp_core.data import Table, TenantConnection, WriteEvent, insert, write_hooks
from erp_core.data.write_hooks import WriteWhen
from erp_core.db import close_pool
from erp_core.deps import RequestContext, configure_verifier, get_request_context
from erp_core.tables import (
    ROLE_PROFILE,
    ROLE_PROFILE_ROLE,
    TENANT_MEMBER,
    USER_ROLE,
    USER_ROLE_PROFILE,
)
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.identity import identity_connection
from fastapi import FastAPI

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

pytestmark = pytest.mark.db


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeAdminClient:
    """In-memory auth sidecar admin API (no network, no credentials)."""

    def __init__(self) -> None:
        self.users: dict[str, dict[str, Any]] = {}
        self.invite_calls: list[str] = []
        self.sent_recovery: list[str] = []
        self.revoked: list[str] = []
        self.revoked_invitations: list[str] = []
        # Safe by default (sign-up disabled); tests flip this to unsafe.
        self.auth_config_value: AuthConfig | BaseException = AuthConfig(
            signup_enabled=False, email_verification_required=True
        )

    async def auth_config(self) -> AuthConfig:
        if isinstance(self.auth_config_value, BaseException):
            raise self.auth_config_value
        return self.auth_config_value

    def register(self, email: str, user_id: UUID | str) -> None:
        """Record an existing account WITH a password (the sidecar answers 409)."""
        self.users[email] = {"id": str(user_id), "email": email, "password": True}

    async def invite_user(self, email: str) -> str | None:
        # Like the sidecar: a registered account (with a password) is refused;
        # a new or passwordless user gets a fresh link (same id when known).
        known = self.users.get(email)
        if known is not None and known.get("password"):
            raise AuthUserExistsError(email)
        if known is None:
            known = {"id": str(uuid.uuid4()), "email": email, "password": False}
            self.users[email] = known
        self.invite_calls.append(email)
        return str(known["id"])

    async def create_user(
        self, email: str, *, password: str | None = None, email_verified: bool = False
    ) -> str:
        if email in self.users:
            raise AuthUserExistsError(email)
        user_id = str(uuid.uuid4())
        self.users[email] = {"id": user_id, "email": email, "password": password is not None}
        return user_id

    async def get_user(self, user_id: str) -> AuthUserInfo:
        for user in self.users.values():
            if user["id"] == user_id:
                return AuthUserInfo(id=user_id, email=user["email"])
        raise core_errors.NotFound(f"Unknown user {user_id} in this tenant")

    async def delete_user(self, user_id: str) -> None:
        self.users = {mail: user for mail, user in self.users.items() if user["id"] != user_id}

    async def update_user(
        self, user_id: str, *, email: str | None = None, password: str | None = None
    ) -> AuthUserInfo:
        info = await self.get_user(user_id)
        if email is not None:
            self.users = {
                (email if user["id"] == user_id else mail): user
                for mail, user in self.users.items()
            }
            self.users[email]["email"] = email
        return AuthUserInfo(id=user_id, email=email or info.email, email_verified=True)

    async def send_recovery_email(self, user_id: str) -> None:
        self.sent_recovery.append(user_id)

    async def revoke_invitation(self, user_id: str) -> None:
        self.revoked_invitations.append(user_id)

    async def revoke_sessions(self, user_id: str) -> int:
        self.revoked.append(user_id)
        return 1


@pytest_asyncio.fixture(autouse=True)
async def _engine_pool() -> AsyncIterator[None]:
    yield
    await close_pool()


@pytest.fixture
def admin_client() -> Any:
    fake = FakeAdminClient()
    set_admin_client(fake)
    try:
        yield fake
    finally:
        set_admin_client(None)


@pytest.fixture
def _real_verifier_off() -> Any:
    try:
        yield
    finally:
        configure_verifier(None)


class _TokenMinter:
    """Real JWT verifier over a stub JWKS, plus a token minter.

    Produces exactly the attack shape: a validly signed token whose email
    claim the holder never proved (open sign-up hands such tokens out).
    """

    def __init__(self) -> None:
        private = ec.generate_private_key(ec.SECP256R1())
        self._pem = private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode("ascii")

        def _b64url(raw: bytes) -> str:
            return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

        numbers = private.public_key().public_numbers()
        size = (private.key_size + 7) // 8
        jwk = {
            "kty": "EC",
            "kid": "test-ec-1",
            "crv": "P-256",
            "x": _b64url(numbers.x.to_bytes(size, "big")),
            "y": _b64url(numbers.y.to_bytes(size, "big")),
        }

        async def _loader() -> dict[str, Any]:
            return {"keys": [jwk]}

        settings = JwtSettings(
            jwks_url="https://issuer.test/jwks.json",
            audience="authenticated",
            issuer="https://issuer.test/auth/v1",
        )
        configure_verifier(JwtVerifier(settings, loader=_loader))
        self._now = int(time.time())

    def __call__(self, sub: str, email: str, tenant_id: str | None = None) -> str:
        payload: dict[str, Any] = {
            "sub": sub,
            "roles": ["Sales User"],
            "email": email,
            "iat": self._now,
            "exp": self._now + 300,
            "aud": "authenticated",
            "iss": "https://issuer.test/auth/v1",
        }
        if tenant_id is not None:
            payload["tenant_id"] = tenant_id
        token: str = jwt.encode(payload, self._pem, algorithm="ES256", headers={"kid": "test-ec-1"})
        return token


# ---------------------------------------------------------------------------
# Seeds (owner connection, not tenant-scoped)
# ---------------------------------------------------------------------------


async def _make_tenant(admin: asyncpg.Connection, tag: str) -> dict[str, Any]:
    tenant_id = uuid.uuid4()
    admin_id = uuid.uuid4()
    member_id = uuid.uuid4()
    slug = f"u215-{tag}-{tenant_id.hex[:10]}"
    for user_id, mail in (
        (admin_id, f"u215-{tag}-admin-{admin_id.hex}@test.example"),
        (member_id, f"u215-{tag}-member-{member_id.hex}@test.example"),
    ):
        await create_identity_user(admin, user_id, mail)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"U215 {tag}",
        slug,
    )
    for user_id in (admin_id, member_id):
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
        )
    admin_role = await admin.fetchval(
        "INSERT INTO core.role (tenant_id, name) VALUES ($1, 'Tenant Admin') RETURNING id",
        tenant_id,
    )
    sales_role = await admin.fetchval(
        "INSERT INTO core.role (tenant_id, name) VALUES ($1, 'Sales User') RETURNING id",
        tenant_id,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        admin_id,
        admin_role,
    )
    await admin.execute(
        "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
        tenant_id,
        member_id,
        sales_role,
    )
    return {
        "tenant_id": tenant_id,
        "admin_id": admin_id,
        "member_id": member_id,
        "sales_role": UUID(str(sales_role)),
    }


@pytest_asyncio.fixture
async def setup() -> AsyncIterator[dict[str, Any]]:
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_a = await _make_tenant(admin, "a")
    tenant_b = await _make_tenant(admin, "b")
    data = {"a": tenant_a, "b": tenant_b}
    try:
        yield data
    finally:
        try:
            # Tenant rows first (users may hold memberships in both tenants,
            # so user and auth rows go last); owner bypasses every guardrail.
            for tenant in (tenant_a, tenant_b):
                tenant_id = tenant["tenant_id"]
                await admin.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
                await admin.execute("DELETE FROM core.invitation WHERE tenant_id = $1", tenant_id)
                await admin.execute("DELETE FROM core.user_role WHERE tenant_id = $1", tenant_id)
                await admin.execute(
                    "DELETE FROM core.user_role_profile WHERE tenant_id = $1", tenant_id
                )
                await admin.execute(
                    "DELETE FROM core.user_module_profile WHERE tenant_id = $1", tenant_id
                )
                await admin.execute(
                    "DELETE FROM core.tenant_member WHERE tenant_id = $1", tenant_id
                )
            for tenant in (tenant_a, tenant_b):
                await admin.execute(
                    "DELETE FROM core.role WHERE tenant_id = $1", tenant["tenant_id"]
                )
            extra_auth_ids = list(data.get("extra_auth_ids", []))
            for tenant in (tenant_a, tenant_b):
                for user_id in (tenant["admin_id"], tenant["member_id"], *extra_auth_ids):
                    await admin.execute('DELETE FROM core."user" WHERE id = $1', user_id)
                    await delete_identity_user(admin, user_id)
            for tenant in (tenant_a, tenant_b):
                await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant["tenant_id"])
        finally:
            await admin.close()


def _ctx_for(tenant_id: UUID, user_id: UUID, *, admin: bool = True) -> RequestContext:
    return RequestContext(
        user_id=str(user_id),
        tenant_id=str(tenant_id),
        roles=("Tenant Admin",) if admin else ("Sales User",),
    )


def _authed_app(ctx: RequestContext) -> FastAPI:
    app = create_app()

    def _override() -> RequestContext:
        return ctx

    app.dependency_overrides[get_request_context] = _override
    return app


def _claims_app(user_id: UUID, email: str) -> FastAPI:
    app = create_app()

    def _override() -> VerifiedClaims:
        return VerifiedClaims(user_id=str(user_id), email=email)

    app.dependency_overrides[get_verified_claims] = _override
    return app


def _client_for(ctx: RequestContext) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_authed_app(ctx)), base_url="http://test"
    )


def _claims_client(user_id: UUID, email: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_claims_app(user_id, email)), base_url="http://test"
    )


async def _register_auth_user(setup: dict[str, Any], auth_id: UUID, email: str) -> None:
    """Mirror production truth: an invited user exists in identity.user."""
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        async with identity_connection(conn) as identity:
            known = await identity.fetchval('SELECT 1 FROM identity."user" WHERE id = $1', auth_id)
        if known is None:
            await create_identity_user(conn, auth_id, email)
    finally:
        await conn.close()
    setup.setdefault("extra_auth_ids", []).append(auth_id)


# ---------------------------------------------------------------------------
# Invitations
# ---------------------------------------------------------------------------


async def test_invite_creates_pending_invitation(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant = setup["a"]
    sales_role = str(tenant["sales_role"])
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        response = await client.post(
            "/api/v1/users/invite",
            json={"email": "New-Colleague@Test.example ", "role_ids": [sales_role]},
        )

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["email"] == "new-colleague@test.example"
        assert body["status"] == "pending"
        assert body["role_ids"] == [sales_role]
        assert body["role_names"] == ["Sales User"]
        assert body["email_sent"] is True
        assert "token" not in body
        assert admin_client.invite_calls == ["new-colleague@test.example"]

        listed = (await client.get("/api/v1/invitations")).json()
        assert listed["total"] == 1
        assert listed["invitations"][0]["id"] == body["id"]


async def test_invite_is_tenant_scoped(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant_a, tenant_b = setup["a"], setup["b"]
    async with (
        _client_for(_ctx_for(tenant_a["tenant_id"], tenant_a["admin_id"])) as client_a,
        _client_for(_ctx_for(tenant_b["tenant_id"], tenant_b["admin_id"])) as client_b,
    ):
        created = await client_a.post(
            "/api/v1/users/invite",
            json={"email": "scoped@test.example", "role_ids": [str(tenant_a["sales_role"])]},
        )
        assert created.status_code == 201

        assert (await client_b.get("/api/v1/invitations")).json() == {
            "invitations": [],
            "total": 0,
        }
        assert (
            await client_b.post(f"/api/v1/invitations/{created.json()['id']}/revoke")
        ).status_code == 404


async def test_invite_existing_user_just_records_membership(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant_a, tenant_b = setup["a"], setup["b"]
    async with _client_for(_ctx_for(tenant_a["tenant_id"], tenant_a["admin_id"])) as client_a:
        # The real address of tenant B's member: already an identity user, so
        # no email goes out and the invitation only records the second membership.
        member_mail = f"u215-b-member-{tenant_b['member_id'].hex}@test.example"
        admin_client.register(member_mail, tenant_b["member_id"])
        response = await client_a.post(
            "/api/v1/users/invite",
            json={"email": member_mail, "role_ids": [str(tenant_a["sales_role"])]},
        )

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["email_sent"] is False
        assert admin_client.invite_calls == []
        assert body["status"] == "pending"


async def test_invite_validation(setup: dict[str, Any], admin_client: FakeAdminClient) -> None:
    tenant = setup["a"]
    sales_role = str(tenant["sales_role"])
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        assert (
            await client.post("/api/v1/users/invite", json={"email": "not-an-email"})
        ).status_code == 400
        assert (
            await client.post("/api/v1/users/invite", json={"email": "ok@test.example"})
        ).status_code == 400
        assert (
            await client.post(
                "/api/v1/users/invite",
                json={"email": "ok@test.example", "role_ids": [str(uuid.uuid4())]},
            )
        ).status_code == 404
        assert (
            await client.post(
                "/api/v1/users/invite",
                json={"email": "ok@test.example", "role_ids": [sales_role], "user_type": "bot"},
            )
        ).status_code == 400
    async with _client_for(
        _ctx_for(tenant["tenant_id"], tenant["member_id"], admin=False)
    ) as outsider:
        assert (
            await outsider.post(
                "/api/v1/users/invite", json={"email": "ok@test.example", "role_ids": [sales_role]}
            )
        ).status_code == 403


async def test_invite_cap_per_hour(setup: dict[str, Any], admin_client: FakeAdminClient) -> None:
    tenant = setup["a"]
    sales_role = str(tenant["sales_role"])
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        for index in range(20):
            await admin.execute(
                "INSERT INTO core.invitation (tenant_id, email, role_ids)"
                " VALUES ($1, $2, $3::uuid[])",
                tenant["tenant_id"],
                f"cap-{index}@test.example",
                [tenant["sales_role"]],
            )
    finally:
        await admin.close()
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        capped = await client.post(
            "/api/v1/users/invite",
            json={"email": "cap-new@test.example", "role_ids": [sales_role]},
        )
        assert capped.status_code == 429
        assert capped.headers["content-type"] == "application/problem+json"


async def test_resend_and_revoke(setup: dict[str, Any], admin_client: FakeAdminClient) -> None:
    tenant = setup["a"]
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        created = (
            await client.post(
                "/api/v1/users/invite",
                json={"email": "resend@test.example", "role_ids": [str(tenant["sales_role"])]},
            )
        ).json()

        resent = await client.post(f"/api/v1/invitations/{created['id']}/resend")
        assert resent.status_code == 200
        assert resent.json()["status"] == "pending"

        revoked = await client.post(f"/api/v1/invitations/{created['id']}/revoke")
        assert revoked.status_code == 200
        assert revoked.json()["status"] == "revoked"

        assert (await client.post(f"/api/v1/invitations/{created['id']}/resend")).status_code == 400
        assert (await client.post(f"/api/v1/invitations/{created['id']}/revoke")).status_code == 400
        assert (await client.post(f"/api/v1/invitations/{uuid.uuid4()}/revoke")).status_code == 404


async def test_accept_joins_tenant_with_roles(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant = setup["a"]
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as admin:
        created = (
            await admin.post(
                "/api/v1/users/invite",
                json={"email": "joiner@test.example", "role_ids": [str(tenant["sales_role"])]},
            )
        ).json()
        invited_auth_id = next(
            user["id"] for mail, user in admin_client.users.items() if mail == "joiner@test.example"
        )
        await _register_auth_user(setup, UUID(invited_auth_id), "joiner@test.example")

        async with _claims_client(UUID(invited_auth_id), "joiner@test.example") as client:
            accepted = await client.post(
                "/api/v1/invitations/accept", json={"invitation_id": created["id"]}
            )

            assert accepted.status_code == 200, accepted.text
            assert accepted.json() == {"tenant_id": str(tenant["tenant_id"])}
            # The writes are audited with the invitee as the actor (issue #357).
            conn = await asyncpg.connect(ADMIN_DSN)
            try:
                actors = {
                    (str(row["entity"]), row["actor"])
                    for row in await conn.fetch(
                        "SELECT entity, actor FROM audit.change_log"
                        " WHERE tenant_id = $1 AND entity = ANY($2::text[])",
                        tenant["tenant_id"],
                        ["core.tenant_member", "core.invitation", "core.user_role"],
                    )
                    if row["actor"] == UUID(invited_auth_id)
                }
            finally:
                await conn.close()
            assert {entity for entity, _ in actors} == {
                "core.tenant_member",
                "core.invitation",
                "core.user_role",
            }

            # Replay is harmless; a wrong email is forbidden; unknown ids are 404.
            assert (
                await client.post(
                    "/api/v1/invitations/accept", json={"invitation_id": created["id"]}
                )
            ).status_code == 200

        async with _claims_client(UUID(invited_auth_id), "stranger@test.example") as stranger:
            assert (
                await stranger.post(
                    "/api/v1/invitations/accept", json={"invitation_id": created["id"]}
                )
            ).status_code == 403
        async with _claims_client(UUID(invited_auth_id), "joiner@test.example") as client:
            assert (
                await client.post(
                    "/api/v1/invitations/accept", json={"invitation_id": str(uuid.uuid4())}
                )
            ).status_code == 404

        members = (await admin.get("/api/v1/users")).json()
        joiner = next(user for user in members["users"] if user["email"] == "joiner@test.example")
        assert joiner["roles"] == ["Sales User"]
        assert joiner["is_active"] is True


async def test_accept_rejects_revoked_and_expired(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant = setup["a"]
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as admin:
        created = (
            await admin.post(
                "/api/v1/users/invite",
                json={"email": "unlucky@test.example", "role_ids": [str(tenant["sales_role"])]},
            )
        ).json()
        invited_auth_id = next(
            user["id"]
            for mail, user in admin_client.users.items()
            if mail == "unlucky@test.example"
        )
        await _register_auth_user(setup, UUID(invited_auth_id), "unlucky@test.example")
        async with _claims_client(UUID(invited_auth_id), "unlucky@test.example") as client:
            assert (
                await admin.post(f"/api/v1/invitations/{created['id']}/revoke")
            ).status_code == 200
            assert (
                await client.post(
                    "/api/v1/invitations/accept", json={"invitation_id": created["id"]}
                )
            ).status_code == 400

        expired = (
            await admin.post(
                "/api/v1/users/invite",
                json={"email": "expired@test.example", "role_ids": [str(tenant["sales_role"])]},
            )
        ).json()
        expired_auth_id = next(
            user["id"]
            for mail, user in admin_client.users.items()
            if mail == "expired@test.example"
        )
        await _register_auth_user(setup, UUID(expired_auth_id), "expired@test.example")
        conn = await asyncpg.connect(ADMIN_DSN)
        try:
            await conn.execute(
                "UPDATE core.invitation SET expires_at = now() - interval '1 hour' WHERE id = $1",
                UUID(expired["id"]),
            )
        finally:
            await conn.close()
        async with _claims_client(UUID(expired_auth_id), "expired@test.example") as expired_client:
            assert (
                await expired_client.post(
                    "/api/v1/invitations/accept", json={"invitation_id": expired["id"]}
                )
            ).status_code == 400


async def test_pending_invitations_are_mine_by_email(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant_a = setup["a"]
    async with _client_for(_ctx_for(tenant_a["tenant_id"], tenant_a["admin_id"])) as client_a:
        await client_a.post(
            "/api/v1/users/invite",
            json={"email": "roamer@test.example", "role_ids": [str(tenant_a["sales_role"])]},
        )
    async with _claims_client(uuid.uuid4(), "roamer@test.example") as roamer:
        pending = await roamer.get("/api/v1/invitations/pending")
        assert pending.status_code == 200
        assert len(pending.json()) == 1
        assert pending.json()[0]["tenant_id"] == str(tenant_a["tenant_id"])
    async with _claims_client(uuid.uuid4(), "someone-else@test.example") as other:
        assert (await other.get("/api/v1/invitations/pending")).json() == []


# ---------------------------------------------------------------------------
# Directory, detail, editing
# ---------------------------------------------------------------------------


async def test_user_list_search_and_filters(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        listed = (await client.get("/api/v1/users")).json()
        assert listed["total"] == 2
        assert {user["email"] for user in listed["users"]} == {
            f"u215-a-admin-{tenant['admin_id'].hex}@test.example",
            f"u215-a-member-{tenant['member_id'].hex}@test.example",
        }
        member = next(user for user in listed["users"] if "member" in user["email"])
        assert member["roles"] == ["Sales User"]
        assert member["is_active"] is True
        assert member["user_type"] == "system"

        searched = (await client.get("/api/v1/users", params={"search": "MEMBER"})).json()
        assert searched["total"] == 1
        assert (await client.get("/api/v1/users", params={"status": "inactive"})).json()[
            "total"
        ] == 0
        assert (await client.get("/api/v1/users", params={"user_type": "portal"})).json()[
            "total"
        ] == 0
    async with _client_for(
        _ctx_for(tenant["tenant_id"], tenant["member_id"], admin=False)
    ) as outsider:
        assert (await outsider.get("/api/v1/users")).status_code == 403

    # Tenant B's admin sees only tenant B (never A's users or emails).
    tenant_b = setup["b"]
    async with _client_for(_ctx_for(tenant_b["tenant_id"], tenant_b["admin_id"])) as other:
        body = (await other.get("/api/v1/users")).json()
        assert {user["email"] for user in body["users"]} == {
            f"u215-b-admin-{tenant_b['admin_id'].hex}@test.example",
            f"u215-b-member-{tenant_b['member_id'].hex}@test.example",
        }


async def test_user_detail_and_assignables(setup: dict[str, Any]) -> None:
    tenant_a, tenant_b = setup["a"], setup["b"]
    async with _client_for(_ctx_for(tenant_a["tenant_id"], tenant_a["admin_id"])) as client:
        detail = await client.get(f"/api/v1/users/{tenant_a['member_id']}")
        assert detail.status_code == 200
        assert detail.json()["role_ids"] == [str(tenant_a["sales_role"])]

        assert (await client.get(f"/api/v1/users/{tenant_b['member_id']}")).status_code == 404
        assert (await client.get(f"/api/v1/users/{uuid.uuid4()}")).status_code == 404

        assignables = (await client.get("/api/v1/users/assignables")).json()
        assert {item["name"] for item in assignables["roles"]} >= {
            "Tenant Admin",
            "Sales User",
        }


async def test_update_user_roles(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        updated = await client.patch(
            f"/api/v1/users/{tenant['member_id']}",
            json={"display_name": "Renamed", "role_ids": [str(tenant["sales_role"])]},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["display_name"] == "Renamed"

        # Demoting the last administrator fails with 400, not an orphaned tenant.
        demote = await client.patch(f"/api/v1/users/{tenant['admin_id']}", json={"role_ids": []})
        assert demote.status_code == 400
        assert demote.json()["detail"] == (
            "The last administrator cannot be deactivated, removed or demoted"
        )


async def test_concurrent_direct_grants_of_one_role(setup: dict[str, Any]) -> None:
    """Two requests granting the same new role at once: both succeed, one row.

    Each request runs on its own pooled connection; the direct grant is an
    upsert on the partial unique index ``uq_user_role_direct``, so the
    second insert waits for the first and then does nothing.
    """
    tenant = setup["a"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        stock_role = await admin.fetchval(
            "INSERT INTO core.role (tenant_id, name) VALUES ($1, 'Stock User') RETURNING id",
            tenant["tenant_id"],
        )
    finally:
        await admin.close()
    roles = [str(tenant["sales_role"]), str(stock_role)]
    ctx = _ctx_for(tenant["tenant_id"], tenant["admin_id"])
    async with _client_for(ctx) as first, _client_for(ctx) as second:
        responses = await asyncio.gather(
            *(
                client.patch(f"/api/v1/users/{tenant['member_id']}", json={"role_ids": roles})
                for client in (first, second)
            )
        )
    assert [response.status_code for response in responses] == [200, 200], [
        response.text for response in responses
    ]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        grants = await admin.fetchval(
            "SELECT count(*) FROM core.user_role WHERE tenant_id = $1 AND user_id = $2"
            " AND role_id = $3 AND granted_via_profile_id IS NULL",
            tenant["tenant_id"],
            tenant["member_id"],
            stock_role,
        )
    finally:
        await admin.close()
    assert grants == 1


async def test_last_admin_guard_blocks_removal(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        assert (await client.delete(f"/api/v1/users/{tenant['admin_id']}")).status_code == 400
        assert (await client.get(f"/api/v1/users/{tenant['admin_id']}")).status_code == 200


_LAST_ADMIN = "The last administrator cannot be deactivated, removed or demoted"


async def test_last_admin_guard_answers_400_on_every_membership_route(
    setup: dict[str, Any],
) -> None:
    """The kernel guard hook (issue #360) keeps the API answer of the old trigger.

    A System Manager (admin gate, no administrator role) tries to demote,
    remove and deactivate the tenant's only administrator: each is a 400
    with the same message, and nothing changes.
    """
    tenant = setup["a"]
    manager = RequestContext(
        user_id=str(tenant["member_id"]),
        tenant_id=str(tenant["tenant_id"]),
        roles=("System Manager",),
    )
    admin_path = f"/api/v1/users/{tenant['admin_id']}"
    async with _client_for(manager) as client:
        for response in (
            await client.patch(admin_path, json={"role_ids": [str(tenant["sales_role"])]}),
            await client.delete(admin_path),
            await client.post(f"{admin_path}/deactivate"),
        ):
            assert response.status_code == 400, response.text
            assert response.json()["detail"] == _LAST_ADMIN
        still = await client.get(admin_path)
    assert still.status_code == 200
    assert still.json()["is_active"] is True
    assert "Tenant Admin" in still.json()["roles"]


async def test_demoting_the_only_active_admin_is_a_400(setup: dict[str, Any]) -> None:
    """A deactivated second admin does not count: the active one cannot be demoted."""
    tenant = setup["a"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        admin_role = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'",
            tenant["tenant_id"],
        )
    finally:
        await admin.close()
    member_path = f"/api/v1/users/{tenant['member_id']}"
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        promoted = await client.patch(
            member_path, json={"role_ids": [str(admin_role), str(tenant["sales_role"])]}
        )
        assert promoted.status_code == 200, promoted.text
        assert (await client.post(f"{member_path}/deactivate")).status_code == 200
        demote = await client.patch(
            f"/api/v1/users/{tenant['admin_id']}",
            json={"role_ids": [str(tenant["sales_role"])]},
        )
        assert demote.status_code == 400, demote.text
        assert demote.json()["detail"] == _LAST_ADMIN


@contextmanager
def _pause_once(table: Table, when: WriteWhen, op: str) -> Iterator[None]:
    """Hold the first ``op`` write on ``table`` for half a second (test-only hook).

    Registered after the kernel hooks, so a before pause runs once the write
    layer has locked the rows, and the concurrent request runs meanwhile.
    """
    fired = False

    async def pause(event: WriteEvent) -> None:
        nonlocal fired
        if event.op == op and not fired:
            fired = True
            await asyncio.sleep(0.5)

    registration = write_hooks.register(table, pause, when=when)
    try:
        yield
    finally:
        registration.remove()


async def _race(first: Awaitable[httpx.Response], second: Awaitable[httpx.Response]) -> list[int]:
    """Start ``first``, then ``second`` while ``first`` is paused; their statuses."""

    async def later() -> httpx.Response:
        await asyncio.sleep(0.15)
        return await second

    responses = await asyncio.gather(first, later())
    return [response.status_code for response in responses]


async def test_deactivate_takes_the_admin_lock_first(setup: dict[str, Any]) -> None:
    """Deactivate (paused on the membership row) ‖ remove: no deadlock.

    Without the lock-first call the deactivation held the membership row and
    waited for the administrator lock that the removal held while it waited
    for the row: a deadlock (409 or 500).
    """
    tenant = setup["a"]
    member_path = f"/api/v1/users/{tenant['member_id']}"
    ctx = _ctx_for(tenant["tenant_id"], tenant["admin_id"])
    with _pause_once(TENANT_MEMBER, "before", "upsert"):
        async with _client_for(ctx) as first, _client_for(ctx) as second:
            statuses = await _race(
                first.post(f"{member_path}/deactivate"), second.delete(member_path)
            )
    assert statuses == [200, 204], statuses


async def test_update_user_takes_the_admin_lock_first(setup: dict[str, Any]) -> None:
    """PATCH (type change, then demotion; paused on the row) ‖ deactivate: no deadlock."""
    tenant = setup["a"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        admin_role = await admin.fetchval(
            "SELECT id FROM core.role WHERE tenant_id = $1 AND name = 'Tenant Admin'",
            tenant["tenant_id"],
        )
        await insert(
            TenantConnection(admin, tenant["tenant_id"]),
            USER_ROLE,
            {"user_id": tenant["member_id"], "role_id": admin_role},
        )
    finally:
        await admin.close()
    member_path = f"/api/v1/users/{tenant['member_id']}"
    ctx = _ctx_for(tenant["tenant_id"], tenant["admin_id"])
    with _pause_once(TENANT_MEMBER, "before", "update"):
        async with _client_for(ctx) as first, _client_for(ctx) as second:
            statuses = await _race(
                first.patch(
                    member_path,
                    json={"user_type": "portal", "role_ids": [str(tenant["sales_role"])]},
                ),
                second.post(f"{member_path}/deactivate"),
            )
    assert statuses == [200, 200], statuses


async def test_remove_user_takes_the_admin_lock_first(setup: dict[str, Any]) -> None:
    """Remove (paused on the profile assignment) ‖ unassign that profile: no deadlock."""
    tenant = setup["a"]
    admin = await asyncpg.connect(ADMIN_DSN)
    try:
        scoped = TenantConnection(admin, tenant["tenant_id"])
        profile_id = (await insert(scoped, ROLE_PROFILE, {"name": "Racers"}))["id"]
        await insert(
            scoped, ROLE_PROFILE_ROLE, {"profile_id": profile_id, "role_id": tenant["sales_role"]}
        )
        await insert(
            scoped, USER_ROLE_PROFILE, {"user_id": tenant["member_id"], "profile_id": profile_id}
        )
    finally:
        await admin.close()
    member_path = f"/api/v1/users/{tenant['member_id']}"
    ctx = _ctx_for(tenant["tenant_id"], tenant["admin_id"])
    with _pause_once(USER_ROLE_PROFILE, "before", "delete"):
        async with _client_for(ctx) as first, _client_for(ctx) as second:
            statuses = await _race(
                first.delete(member_path),
                second.delete(
                    f"/api/v1/access/role-profiles/{profile_id}/members/{tenant['member_id']}"
                ),
            )
    assert statuses[0] == 204, statuses
    assert statuses[1] in (204, 404), statuses


# ---------------------------------------------------------------------------
# Deactivation with immediate effect
# ---------------------------------------------------------------------------


async def test_deactivate_takes_effect_on_next_request(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as admin:
        deactivated = await admin.post(f"/api/v1/users/{tenant['member_id']}/deactivate")
        assert deactivated.status_code == 200, deactivated.text
        assert deactivated.json()["is_active"] is False
        assert deactivated.json()["deactivated_at"] is not None
    async with _client_for(
        _ctx_for(tenant["tenant_id"], tenant["member_id"], admin=False)
    ) as member_client:
        assert (await member_client.get("/api/v1/users")).status_code == 401
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as admin:
        reactivated = await admin.post(f"/api/v1/users/{tenant['member_id']}/reactivate")
        assert reactivated.status_code == 200
        assert reactivated.json()["is_active"] is True
    async with _client_for(
        _ctx_for(tenant["tenant_id"], tenant["member_id"], admin=False)
    ) as member_client:
        assert (await member_client.get("/api/v1/me")).status_code == 200


async def test_deactivate_has_the_sessions_ended(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        # A live sidecar session (the identity row cascades it on cleanup).
        async with identity_connection(conn) as identity:
            await identity.execute(
                "INSERT INTO identity.session"
                " (id, user_id, user_agent, token, expires_at, updated_at)"
                " VALUES ($1, $2, 'pytest', $3, now() + interval '1 day', now())",
                uuid.uuid4(),
                setup["a"]["member_id"],
                f"tok-215-{uuid.uuid4().hex}",
            )
    finally:
        await conn.close()
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as admin:
        sessions = await admin.get(f"/api/v1/users/{tenant['member_id']}/sessions")
        assert sessions.status_code == 200
        assert len(sessions.json()["sessions"]) == 1

        await admin.post(f"/api/v1/users/{tenant['member_id']}/deactivate")
        # The worker does it, with the job sent along (its own tests run it).
        conn = await asyncpg.connect(ADMIN_DSN)
        try:
            sent = await conn.fetch(
                "DELETE FROM queue.q_default WHERE message->>'handler' = 'core.end_sessions'"
                " AND message->>'tenant_id' = $1 RETURNING message->'payload'->'args'->>0 AS who",
                str(tenant["tenant_id"]),
            )
        finally:
            await conn.close()
        assert [row["who"] for row in sent] == [str(tenant["member_id"])]


async def test_deactivate_needs_admin(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    async with _client_for(
        _ctx_for(tenant["tenant_id"], tenant["member_id"], admin=False)
    ) as member_client:
        assert (
            await member_client.post(f"/api/v1/users/{tenant['admin_id']}/deactivate")
        ).status_code == 403
        assert (
            await member_client.post(f"/api/v1/users/{tenant['member_id']}/sign-out")
        ).status_code == 403
        # A non-admin cannot edit another member either.
        assert (
            await member_client.patch(
                f"/api/v1/users/{tenant['admin_id']}", json={"display_name": "Hijack"}
            )
        ).status_code == 403


async def test_deactivated_token_fails_verification_time(
    setup: dict[str, Any], _real_verifier_off: Any
) -> None:
    """A deactivated member's token is rejected in get_request_context (401)."""
    tenant = setup["a"]
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as admin:
        assert (
            await admin.post(f"/api/v1/users/{tenant['member_id']}/deactivate")
        ).status_code == 200

    mint = _TokenMinter()

    def _member_token() -> str:
        return mint(str(tenant["member_id"]), "member@test.example", str(tenant["tenant_id"]))

    def _admin_token() -> str:
        return mint(str(tenant["admin_id"]), "member@test.example", str(tenant["tenant_id"]))

    live_app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=live_app), base_url="http://test"
    ) as live:
        revoked = await live.get(
            "/api/v1/users",
            headers={"Authorization": f"Bearer {_member_token()}"},
        )
        assert revoked.status_code == 401

        active = await live.get(
            "/api/v1/users",
            headers={"Authorization": f"Bearer {_admin_token()}"},
        )
        assert active.status_code == 200


async def test_sign_out_and_force_reset(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant = setup["a"]
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as admin:
        signed_out = await admin.post(f"/api/v1/users/{tenant['member_id']}/sign-out")
        assert signed_out.status_code == 200
        assert signed_out.json() == {"revoked": 0}

        member_mail = f"u215-a-member-{tenant['member_id'].hex}@test.example"
        assert (
            await admin.post(f"/api/v1/users/{tenant['member_id']}/force-password-reset")
        ).status_code == 204
        assert admin_client.sent_recovery == [str(tenant["member_id"])]
        assert member_mail.endswith("@test.example")


async def test_remove_membership_keeps_history(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as admin:
        assert (await admin.delete(f"/api/v1/users/{tenant['member_id']}")).status_code == 204
        assert (await admin.get(f"/api/v1/users/{tenant['member_id']}")).status_code == 404
        assert (await admin.delete(f"/api/v1/users/{tenant['member_id']}")).status_code == 404
        # Self-removal is refused.
        assert (await admin.delete(f"/api/v1/users/{tenant['admin_id']}")).status_code == 400


async def test_changes_are_audited(setup: dict[str, Any], admin_client: FakeAdminClient) -> None:
    tenant = setup["a"]
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        created = await client.post(
            "/api/v1/users/invite",
            json={"email": "audited@test.example", "role_ids": [str(tenant["sales_role"])]},
        )
        assert created.status_code == 201
        await client.post(f"/api/v1/users/{tenant['member_id']}/deactivate")

    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        invitation = await conn.fetchval(
            "SELECT count(*) FROM audit.change_log"
            " WHERE tenant_id = $1 AND entity = 'core.invitation'",
            tenant["tenant_id"],
        )
        member = await conn.fetchval(
            "SELECT count(*) FROM audit.change_log"
            " WHERE tenant_id = $1 AND entity = 'core.tenant_member' AND action = 'deactivate'",
            tenant["tenant_id"],
        )
    finally:
        await conn.close()
    assert int(invitation or 0) >= 1
    assert int(member or 0) >= 1


# ---------------------------------------------------------------------------
# Self-service profile
# ---------------------------------------------------------------------------


async def test_profile_read_and_update(setup: dict[str, Any]) -> None:
    tenant = setup["a"]
    admin = await asyncpg.connect(ADMIN_DSN)
    company_id = uuid.uuid4()
    await admin.execute(
        "INSERT INTO core.company (id, tenant_id, name, company_name) VALUES ($1, $2, $3, $4)",
        company_id,
        tenant["tenant_id"],
        f"u215-co-{company_id.hex[:8]}",
        "U215 Co",
    )
    try:
        async with _client_for(
            _ctx_for(tenant["tenant_id"], tenant["member_id"], admin=False)
        ) as client:
            profile = await client.get("/api/v1/profile")
            assert profile.status_code == 200
            assert (
                profile.json()["email"] == f"u215-a-member-{tenant['member_id'].hex}@test.example"
            )
            assert profile.json()["roles"] == ["Sales User"]

            updated = await client.patch(
                "/api/v1/profile",
                json={
                    "display_name": "Member One",
                    "language": "de-AT",
                    "time_zone": "Europe/Vienna",
                    "default_company_id": str(company_id),
                },
            )
            assert updated.status_code == 200, updated.text
            body = updated.json()
            assert body["display_name"] == "Member One"
            assert body["language"] == "de-AT"
            assert body["time_zone"] == "Europe/Vienna"
            assert body["default_company_id"] == str(company_id)

            # Unknown companies never become the default (404, not a silent store).
            ghost = await client.patch(
                "/api/v1/profile", json={"default_company_id": str(uuid.uuid4())}
            )
            assert ghost.status_code == 404
            assert (
                await client.patch("/api/v1/profile", json={"language": "xx!"})
            ).status_code == 400
            assert (
                await client.patch("/api/v1/profile", json={"time_zone": "nowhere;bad"})
            ).status_code == 400
        await admin.execute("UPDATE core.company SET deleted_at = now() WHERE id = $1", company_id)
        async with _client_for(
            _ctx_for(tenant["tenant_id"], tenant["member_id"], admin=False)
        ) as client:
            retired = await client.patch(
                "/api/v1/profile", json={"default_company_id": str(company_id)}
            )
            assert retired.status_code == 404
    finally:
        await admin.execute("DELETE FROM core.company WHERE id = $1", company_id)
        await admin.close()


async def test_profile_isolation(setup: dict[str, Any]) -> None:
    tenant_a, tenant_b = setup["a"], setup["b"]
    async with _client_for(
        _ctx_for(tenant_b["tenant_id"], tenant_b["member_id"], admin=False)
    ) as client_b:
        profile_b = (await client_b.get("/api/v1/profile")).json()
        assert profile_b["email"] == f"u215-b-member-{tenant_b['member_id'].hex}@test.example"
        await client_b.patch("/api/v1/profile", json={"display_name": "Changed B"})
    async with _client_for(
        _ctx_for(tenant_a["tenant_id"], tenant_a["member_id"], admin=False)
    ) as client_a:
        profile_a = (await client_a.get("/api/v1/profile")).json()
        assert profile_a["display_name"] is None


async def test_profile_sign_out_everywhere(setup: dict[str, Any], admin_client: Any) -> None:
    tenant = setup["a"]
    async with _client_for(
        _ctx_for(tenant["tenant_id"], tenant["member_id"], admin=False)
    ) as client:
        response = await client.post("/api/v1/profile/sign-out-everywhere")
        assert response.status_code == 204, response.text
    # Every session of the caller's own identity, nobody else's.
    assert admin_client.revoked == [str(tenant["member_id"])]


# ---------------------------------------------------------------------------
# Invitation safety gate (unsafe Auth configuration refuses everything)
# ---------------------------------------------------------------------------

UNSAFE_SETTINGS = AuthConfig(signup_enabled=True, email_verification_required=False)
SAFE_AUTOCONFIRM_OFF = AuthConfig(signup_enabled=True, email_verification_required=True)


async def test_unsafe_auth_refuses_invite(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant = setup["a"]
    admin_client.auth_config_value = UNSAFE_SETTINGS
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        response = await client.post(
            "/api/v1/users/invite",
            json={"email": "victim@test.example", "role_ids": [str(tenant["sales_role"])]},
        )
        assert response.status_code == 409, response.text
        body = response.json()
        assert body["type"] == "invitations_unsafe_auth_configuration"
        assert body["status"] == 409
        assert "AUTH_SIGNUP_ENABLED" in body["detail"]
        assert "email_verification_required=false" in body["detail"]
        # Nothing was stored: the list stays empty.
        assert (await client.get("/api/v1/invitations")).json()["total"] == 0


async def test_safe_modes_allow_invite(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant = setup["a"]
    # Sign-up disabled (the default fake) is covered everywhere else; the
    # other safe shape is auto-confirm off with sign-up on.
    admin_client.auth_config_value = SAFE_AUTOCONFIRM_OFF
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        response = await client.post(
            "/api/v1/users/invite",
            json={"email": "safe@test.example", "role_ids": [str(tenant["sales_role"])]},
        )
        assert response.status_code == 201, response.text


async def test_unreadable_auth_settings_refuse(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant = setup["a"]
    admin_client.auth_config_value = core_errors.IntegrationError("settings down")
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        response = await client.post(
            "/api/v1/users/invite",
            json={"email": "victim@test.example", "role_ids": [str(tenant["sales_role"])]},
        )
        assert response.status_code == 409
        assert response.json()["type"] == "invitations_unsafe_auth_configuration"
        assert "could not be verified" in response.json()["detail"]


async def test_unsafe_auth_refuses_resend_pending_and_accept(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant = setup["a"]
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        invitation_id = await conn.fetchval(
            "INSERT INTO core.invitation (tenant_id, email) VALUES ($1, $2) RETURNING id",
            tenant["tenant_id"],
            "victim215@test.example",
        )
    finally:
        await conn.close()
    victim_id = uuid.uuid4()
    admin_client.auth_config_value = UNSAFE_SETTINGS
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as client:
        assert (await client.post(f"/api/v1/invitations/{invitation_id}/resend")).status_code == 409
    async with _claims_client(victim_id, "victim215@test.example") as claims:
        pending = await claims.get("/api/v1/invitations/pending")
        assert pending.status_code == 409
        assert pending.json()["type"] == "invitations_unsafe_auth_configuration"
        accepted = await claims.post(
            "/api/v1/invitations/accept", json={"invitation_id": str(invitation_id)}
        )
        assert accepted.status_code == 409
        assert accepted.json()["type"] == "invitations_unsafe_auth_configuration"


async def test_unconfirmed_preexisting_account_cannot_accept(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant = setup["a"]
    attacker_id = uuid.uuid4()
    victim = f"victim-{attacker_id.hex}@test.example"
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        # The victim address already has an identity user (never confirmed).
        await create_identity_user(conn, attacker_id, victim)
    finally:
        await conn.close()
    setup.setdefault("extra_auth_ids", []).append(attacker_id)
    # The attacker registered the address with a password of their own.
    admin_client.register(victim, attacker_id)
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as admin:
        created = await admin.post(
            "/api/v1/users/invite",
            json={"email": victim, "role_ids": [str(tenant["sales_role"])]},
        )
        assert created.status_code == 201, created.text
    # Whoever signs in with the unconfirmed address cannot accept.
    async with _claims_client(attacker_id, victim) as claims:
        refused = await claims.post(
            "/api/v1/invitations/accept", json={"invitation_id": created.json()["id"]}
        )
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"] == "This account's email address is not confirmed"
    # After the legitimate owner confirms the address, acceptance works.
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        async with identity_connection(conn) as identity:
            await identity.execute(
                'UPDATE identity."user" SET email_verified = true WHERE id = $1', attacker_id
            )
    finally:
        await conn.close()
    async with _claims_client(attacker_id, victim) as claims:
        accepted = await claims.post(
            "/api/v1/invitations/accept", json={"invitation_id": created.json()["id"]}
        )
        assert accepted.status_code == 200, accepted.text


async def test_preregistered_attacker_cannot_accept(
    setup: dict[str, Any], admin_client: FakeAdminClient, _real_verifier_off: Any
) -> None:
    """Regression: pre-registered address takeover is refused (issue #215).

    The reported attack: with open sign-up and auto-confirm, the attacker
    holds a validly signed JWT for the victim's address, and the old accept
    trusted the email claim. Now the unsafe configuration refuses every
    invitation endpoint (409); with safe settings the unconfirmed account is
    refused (403); confirming the address unblocks acceptance (200).
    """
    tenant = setup["a"]
    attacker_id = uuid.uuid4()
    victim = f"victim-{attacker_id.hex}@test.example"
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        # Step 1 of the attack: the attacker holds the victim's address
        # (auto-confirmed sign-up on the unsafe stack).
        await create_identity_user(conn, attacker_id, victim)
        # Step 2 (as it happened before the fix): an invitation exists.
        invitation_id = await conn.fetchval(
            "INSERT INTO core.invitation (tenant_id, email, role_ids, preexisting_auth_user)"
            " VALUES ($1, $2, $3::uuid[], true) RETURNING id",
            tenant["tenant_id"],
            victim,
            [tenant["sales_role"]],
        )
    finally:
        await conn.close()
    setup.setdefault("extra_auth_ids", []).append(attacker_id)

    mint = _TokenMinter()
    attacker_token = mint(str(attacker_id), victim)
    live_app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=live_app), base_url="http://test"
    ) as live:
        headers = {"Authorization": f"Bearer {attacker_token}"}
        # Unsafe configuration: every step of the attack now fails closed.
        admin_client.auth_config_value = UNSAFE_SETTINGS
        refused = await live.post(
            "/api/v1/invitations/accept", json={"invitation_id": str(invitation_id)}
        )
        assert refused.status_code == 401  # no token on this call
        refused = await live.post(
            "/api/v1/invitations/accept",
            json={"invitation_id": str(invitation_id)},
            headers=headers,
        )
        assert refused.status_code == 409, refused.text
        assert refused.json()["type"] == "invitations_unsafe_auth_configuration"
        pending = await live.get("/api/v1/invitations/pending", headers=headers)
        assert pending.status_code == 409

        # Safe configuration: the unconfirmed account still cannot accept.
        admin_client.auth_config_value = AuthConfig(
            signup_enabled=False, email_verification_required=True
        )
        unconfirmed = await live.post(
            "/api/v1/invitations/accept",
            json={"invitation_id": str(invitation_id)},
            headers=headers,
        )
        assert unconfirmed.status_code == 403, unconfirmed.text
        assert unconfirmed.json()["detail"] == "This account's email address is not confirmed"

    # The legitimate owner confirms the address, then acceptance works.
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        async with identity_connection(conn) as identity:
            await identity.execute(
                'UPDATE identity."user" SET email_verified = true WHERE id = $1', attacker_id
            )
    finally:
        await conn.close()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=live_app), base_url="http://test"
    ) as live:
        headers = {"Authorization": f"Bearer {attacker_token}"}
        accepted = await live.post(
            "/api/v1/invitations/accept",
            json={"invitation_id": str(invitation_id)},
            headers=headers,
        )
        assert accepted.status_code == 200, accepted.text
        assert accepted.json() == {"tenant_id": str(tenant["tenant_id"])}


async def test_revoking_the_last_pending_invitation_ends_the_link(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    """The sidecar's set-password link dies with the last pending invitation (any tenant)."""
    email = f"linkend-{uuid.uuid4().hex[:8]}@test.example"
    tenant_a, tenant_b = setup["a"], setup["b"]
    async with (
        _client_for(_ctx_for(tenant_a["tenant_id"], tenant_a["admin_id"])) as admin_a,
        _client_for(_ctx_for(tenant_b["tenant_id"], tenant_b["admin_id"])) as admin_b,
    ):
        invite_a = (
            await admin_a.post(
                "/api/v1/users/invite",
                json={"email": email, "role_ids": [str(tenant_a["sales_role"])]},
            )
        ).json()
        identity_id = UUID(admin_client.users[email]["id"])
        await _register_auth_user(setup, identity_id, email)
        invite_b = (
            await admin_b.post(
                "/api/v1/users/invite",
                json={"email": email, "role_ids": [str(tenant_b["sales_role"])]},
            )
        ).json()

        # Tenant B still waits for the invitee: the link stays.
        assert (
            await admin_a.post(f"/api/v1/invitations/{invite_a['id']}/revoke")
        ).status_code == 200
        assert admin_client.revoked_invitations == []

        # The last pending invitation is revoked: the link ends.
        assert (
            await admin_b.post(f"/api/v1/invitations/{invite_b['id']}/revoke")
        ).status_code == 200
        assert admin_client.revoked_invitations == [str(identity_id)]


async def _preexisting_flag(invitation_id: str) -> bool:
    conn = await asyncpg.connect(ADMIN_DSN)
    try:
        return bool(
            await conn.fetchval(
                "SELECT preexisting_auth_user FROM core.invitation WHERE id = $1",
                UUID(invitation_id),
            )
        )
    finally:
        await conn.close()


async def test_reinvite_after_revoke_mails_a_fresh_link(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    """A passwordless invitee is invited like a new user again (new link, not pre-existing)."""
    tenant = setup["a"]
    email = f"reinvite-{uuid.uuid4().hex[:8]}@test.example"
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as admin:
        first = (
            await admin.post(
                "/api/v1/users/invite",
                json={"email": email, "role_ids": [str(tenant["sales_role"])]},
            )
        ).json()
        identity_id = UUID(admin_client.users[email]["id"])
        await _register_auth_user(setup, identity_id, email)
        assert (await admin.post(f"/api/v1/invitations/{first['id']}/revoke")).status_code == 200
        assert admin_client.revoked_invitations == [str(identity_id)]

        again = await admin.post(
            "/api/v1/users/invite",
            json={"email": email, "role_ids": [str(tenant["sales_role"])]},
        )
        assert again.status_code == 201, again.text
        assert again.json()["email_sent"] is True
        assert admin_client.invite_calls == [email, email]
        assert await _preexisting_flag(again.json()["id"]) is False


async def test_resend_mints_a_link_for_a_passwordless_invitee_only(
    setup: dict[str, Any], admin_client: FakeAdminClient
) -> None:
    tenant = setup["a"]
    fresh = f"resend-fresh-{uuid.uuid4().hex[:8]}@test.example"
    registered = f"resend-reg-{uuid.uuid4().hex[:8]}@test.example"
    registered_id = uuid.uuid4()
    async with _client_for(_ctx_for(tenant["tenant_id"], tenant["admin_id"])) as admin:
        created = (
            await admin.post(
                "/api/v1/users/invite",
                json={"email": fresh, "role_ids": [str(tenant["sales_role"])]},
            )
        ).json()
        await _register_auth_user(setup, UUID(admin_client.users[fresh]["id"]), fresh)
        resent = await admin.post(f"/api/v1/invitations/{created['id']}/resend")
        assert resent.status_code == 200, resent.text
        assert resent.json()["email_sent"] is True
        assert admin_client.invite_calls == [fresh, fresh]

        # A registered account (with a password) gets no link, on invite or resend.
        await _register_auth_user(setup, registered_id, registered)
        admin_client.register(registered, registered_id)
        invited = (
            await admin.post(
                "/api/v1/users/invite",
                json={"email": registered, "role_ids": [str(tenant["sales_role"])]},
            )
        ).json()
        assert invited["email_sent"] is False
        assert await _preexisting_flag(invited["id"]) is True
        resent_registered = await admin.post(f"/api/v1/invitations/{invited['id']}/resend")
        assert resent_registered.json()["email_sent"] is False
        assert admin_client.invite_calls == [fresh, fresh]
