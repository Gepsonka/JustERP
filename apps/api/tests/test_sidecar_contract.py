"""The engine's clients against the real sign-in service (issue #397).

Everywhere else a fake answers for it, so a change on either side of
``/internal/v1`` would go unnoticed until somebody signs in. These run against
a running ``apps/auth`` (``AUTH_INTERNAL_URL``, ``AUTH_INTERNAL_SECRET``,
``AUTH_URL``) and are skipped without one. CI sets ``REQUIRE_AUTH_SIDECAR``,
which makes a missing one a failure. They send no email.
"""

from __future__ import annotations

import os
import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import timedelta
from uuid import UUID

import httpx
import pytest
from erp_api.auth_admin import AuthUserExistsError, HttpxAuthAdminClient
from erp_core import errors
from erp_core.identity import SidecarClient, SidecarIdentityDirectory

INTERNAL_URL = os.environ.get("AUTH_INTERNAL_URL", "")
SECRET = os.environ.get("AUTH_INTERNAL_SECRET", "")
PUBLIC_URL = os.environ.get("AUTH_URL", "")


@pytest.fixture
async def sidecar() -> AsyncIterator[SidecarClient]:
    client = SidecarClient(INTERNAL_URL, SECRET)
    try:
        try:
            assert INTERNAL_URL
            assert SECRET
            answer = await client.request("GET", "/config")
            assert answer.status_code == 200
        except (AssertionError, errors.IntegrationError):
            if os.environ.get("REQUIRE_AUTH_SIDECAR"):
                raise
            pytest.skip("no sign-in service: start apps/auth to test against it")
        yield client
    finally:
        await client.aclose()


@pytest.fixture
def admin(sidecar: SidecarClient) -> HttpxAuthAdminClient:
    return HttpxAuthAdminClient(sidecar)


@pytest.fixture
def directory(sidecar: SidecarClient) -> SidecarIdentityDirectory:
    return SidecarIdentityDirectory(sidecar)


@pytest.fixture
async def person(admin: HttpxAuthAdminClient) -> AsyncIterator[tuple[UUID, str, str]]:
    """A user made through the client: id, address and password."""
    email, password = f"contract-{uuid.uuid4().hex}@test.example", secrets.token_urlsafe(24)
    user_id = await admin.create_user(email, password=password, email_verified=True)
    try:
        yield UUID(user_id), email, password
    finally:
        await admin.delete_user(user_id)


async def _sign_in(email: str, password: str) -> httpx.Response:
    async with httpx.AsyncClient(base_url=PUBLIC_URL, timeout=30) as http:
        return await http.post(
            "/auth/sign-in/email",
            json={"email": email, "password": password},
            headers={"Origin": PUBLIC_URL},
        )


async def test_both_clients_know_a_new_user(
    admin: HttpxAuthAdminClient,
    directory: SidecarIdentityDirectory,
    person: tuple[UUID, str, str],
) -> None:
    user_id, email, _ = person
    facts = await admin.get_user(str(user_id))
    assert (facts.id, facts.email, facts.email_verified) == (str(user_id), email, True)
    assert facts.created_at is not None

    known = await directory.user(user_id)
    assert known is not None
    assert (known.id, known.email, known.email_verified) == (user_id, email, True)
    assert set(await directory.users([user_id, uuid.uuid4()])) == {user_id}
    assert await directory.find_user_id_by_email(email.upper()) == user_id
    with pytest.raises(AuthUserExistsError):
        await admin.create_user(email)


async def test_sessions_are_listed_and_ended(
    admin: HttpxAuthAdminClient,
    directory: SidecarIdentityDirectory,
    person: tuple[UUID, str, str],
) -> None:
    user_id, email, password = person
    assert await directory.list_sessions(user_id) == []
    for end in (directory.revoke_sessions, lambda who: admin.revoke_sessions(str(who))):
        assert (await _sign_in(email, password)).status_code == 200
        [session] = await directory.list_sessions(user_id)
        assert session.created_at is not None
        assert await end(user_id) == 1
        assert await directory.list_sessions(user_id) == []
        assert await end(user_id) == 0


async def test_only_the_sessions_of_before_are_ended(
    directory: SidecarIdentityDirectory, person: tuple[UUID, str, str]
) -> None:
    user_id, email, password = person
    assert (await _sign_in(email, password)).status_code == 200
    [old] = await directory.list_sessions(user_id)
    assert old.created_at is not None
    assert await directory.revoke_sessions(user_id, before=old.created_at) == 0
    later = old.created_at + timedelta(milliseconds=1)
    assert await directory.revoke_sessions(user_id, before=later) == 1
    assert await directory.list_sessions(user_id) == []


async def test_a_changed_address_and_password_count(
    admin: HttpxAuthAdminClient, person: tuple[UUID, str, str]
) -> None:
    user_id, email, password = person
    changed, new_password = f"new-{email}", secrets.token_urlsafe(24)
    facts = await admin.update_user(str(user_id), email=changed, password=new_password)
    assert (facts.email, facts.email_verified) == (changed, True)
    assert (await _sign_in(email, password)).status_code == 401
    assert (await _sign_in(changed, new_password)).status_code == 200


async def test_somebody_unknown_is_unknown_to_both(
    admin: HttpxAuthAdminClient, directory: SidecarIdentityDirectory
) -> None:
    nobody = uuid.uuid4()
    assert await directory.user(nobody) is None
    assert await directory.find_user_id_by_email(f"{nobody.hex}@test.example") is None
    assert await directory.list_sessions(nobody) == []
    assert await directory.revoke_sessions(nobody) == 0
    with pytest.raises(errors.NotFound):
        await admin.get_user(str(nobody))
    with pytest.raises(errors.NotFound):
        await admin.revoke_sessions(str(nobody))
    # Cleaning up twice is no failure.
    await admin.revoke_invitation(str(nobody))
    await admin.delete_user(str(nobody))


async def test_a_deleted_user_is_gone(
    admin: HttpxAuthAdminClient, directory: SidecarIdentityDirectory
) -> None:
    user_id = await admin.create_user(f"contract-{uuid.uuid4().hex}@test.example")
    await admin.delete_user(user_id)
    assert await directory.user(UUID(user_id)) is None


async def test_the_configuration_has_both_flags(admin: HttpxAuthAdminClient) -> None:
    config = await admin.auth_config()
    assert isinstance(config.signup_enabled, bool)
    assert isinstance(config.email_verification_required, bool)


async def test_a_wrong_secret_is_refused(sidecar: SidecarClient) -> None:
    stranger = SidecarClient(INTERNAL_URL, "not the secret")
    try:
        with pytest.raises(errors.IntegrationError):
            await SidecarIdentityDirectory(stranger).user(uuid.uuid4())
        with pytest.raises(errors.IntegrationError):
            await HttpxAuthAdminClient(stranger).get_user(str(uuid.uuid4()))
    finally:
        await stranger.aclose()
