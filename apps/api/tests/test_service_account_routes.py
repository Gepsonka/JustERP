"""Which routes a service account reaches (issue #412, ADR 0014).

A route is closed to accounts until its endpoint is marked with
``allow_service_accounts``. The list of open ones is written out here, so opening
a route is a decision somebody reviews, and forgetting the question leaves it
closed. The walk covers every route the real app serves, installed modules
included.
"""

from __future__ import annotations

import ast
import inspect
import re
import uuid
from collections.abc import AsyncIterator, Iterable, Iterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from account_world import DRAFTING, AccountWorld, account_world
from erp_api.main import create_app
from erp_core.deps import (
    CurrentContext,
    allow_service_accounts,
    get_request_context,
    service_accounts_allowed,
)
from fastapi import FastAPI

#: Every open route, and why. Each takes its rights from the permission store.
OPEN_ROUTES = {
    # Who am I: answers from the token and the account.
    "GET /api/v1/me",
    # The record types it can read, and one of them cut to the scope on it.
    "GET /api/v1/meta/navigation",
    "GET /api/v1/meta/{entity}",
    # Documents, their rows, files, comments and history.
    "GET /api/v1/resource/{entity}",
    "POST /api/v1/resource/{entity}",
    "POST /api/v1/resource/{entity}/bulk",
    "GET /api/v1/resource/{entity}/search",
    "GET /api/v1/resource/{entity}/aggregate",
    "GET /api/v1/resource/{entity}/{document_id}",
    "PATCH /api/v1/resource/{entity}/{document_id}",
    "DELETE /api/v1/resource/{entity}/{document_id}",
    "POST /api/v1/resource/{entity}/{document_id}/actions/{action}",
    "GET /api/v1/resource/{entity}/{document_id}/children",
    "GET /api/v1/resource/{entity}/{document_id}/ancestors",
    "GET /api/v1/resource/{entity}/{document_id}/timeline",
    "GET /api/v1/resource/{entity}/{document_id}/comments",
    "POST /api/v1/resource/{entity}/{document_id}/comments",
    "PATCH /api/v1/resource/{entity}/{document_id}/comments/{comment_id}",
    "DELETE /api/v1/resource/{entity}/{document_id}/comments/{comment_id}",
    "POST /api/v1/resource/{entity}/attachments/uploads",
    "POST /api/v1/resource/{entity}/{document_id}/attachments/uploads",
    "POST /api/v1/resource/{entity}/attachments/{attachment_id}/finalize",
    "GET /api/v1/resource/{entity}/{document_id}/attachments",
    "GET /api/v1/resource/{entity}/attachments/{attachment_id}",
    "DELETE /api/v1/resource/{entity}/attachments/{attachment_id}",
    # Exports of record types whose scope says `export`, own files only.
    # A module's routes are served under two prefixes.
    "POST /api/v1/import_export/export/{entity}",
    "GET /api/v1/import_export/export/{entity}/{job_id}",
    "GET /api/v1/import_export/export/{entity}/{job_id}/download",
    "POST /api/v1/m/import_export/export/{entity}",
    "GET /api/v1/m/import_export/export/{entity}/{job_id}",
    "GET /api/v1/m/import_export/export/{entity}/{job_id}/download",
    # A report on a record type whose scope says `report`.
    "POST /api/v1/reporting/run/builder",
    "POST /api/v1/m/reporting/run/builder",
    # Making entities, with a scope on `custom.entities`; who else may make them is
    # for administrators (`/access`), and so is what decides who sees what.
    "GET /api/v1/entity-definitions",
    "POST /api/v1/entity-definitions",
    "GET /api/v1/entity-definitions/schema",
    "GET /api/v1/entity-definitions/{key}",
    "PUT /api/v1/entity-definitions/{key}",
    "DELETE /api/v1/entity-definitions/{key}",
    "POST /api/v1/entity-definitions/{key}/check",
    "POST /api/v1/entity-definitions/{key}/apply",
    "POST /api/v1/entity-definitions/{key}/restore",
    "GET /api/v1/entity-definitions/{key}/versions",
    "GET /api/v1/entity-definitions/{key}/versions/{applied_version}",
}


def _routes(routes: Iterable[Any]) -> Iterator[Any]:
    for route in routes:
        expand = getattr(route, "effective_candidates", None)
        nested = expand() if callable(expand) else getattr(route, "routes", None)
        if nested is not None:
            yield from _routes(nested)
        elif getattr(route, "dependant", None) is not None:
            yield route


def _asks_who_calls(dependant: Any) -> bool:
    return any(
        dependency.call is get_request_context or _asks_who_calls(dependency)
        for dependency in dependant.dependencies
    )


@pytest.fixture(scope="module")
def served() -> list[Any]:
    return list(_routes(create_app().routes))


def _names(routes: Iterable[Any]) -> set[str]:
    return {f"{method} {route.path}" for route in routes for method in route.methods or ()}


def test_the_open_routes_are_the_reviewed_ones(served: list[Any]) -> None:
    opened = [route for route in served if service_accounts_allowed(route.endpoint)]
    assert _names(opened) == OPEN_ROUTES
    assert len(served) > 200  # the walk saw the modules too


def test_an_open_route_asks_who_calls(served: list[Any]) -> None:
    """The mark counts only where the shared dependency reads it."""
    for route in served:
        if service_accounts_allowed(route.endpoint):
            assert _asks_who_calls(route.dependant), route.path


def test_an_open_endpoint_takes_its_rights_from_the_shared_store(served: list[Any]) -> None:
    """No role by name, no store and no engine of its own in an open endpoint's module.

    ``EngineHandle.for_request`` and ``PermissionStore.for_context`` know the
    account; the plain constructors would answer for somebody without rights, or
    for the roles somebody passes in.
    """
    modules = {
        Path(inspect.getfile(inspect.unwrap(route.endpoint)))
        for route in served
        if service_accounts_allowed(route.endpoint)
    }
    assert len(modules) >= 4
    for path in modules:
        plain = {
            node.func.id
            for node in ast.walk(ast.parse(path.read_text()))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        assert not plain & {"EngineHandle", "PermissionStore"}, path


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[AccountWorld]:
    with pytest.MonkeyPatch.context() as patched:
        async with account_world(patched) as made:
            yield made


@pytest.mark.db
@pytest.mark.asyncio(loop_scope="module")
async def test_every_other_route_refuses_an_account(world: AccountWorld, served: list[Any]) -> None:
    """Asked for real, with a token that works: 403 before anything else happens."""
    account = await world.account(DRAFTING)
    assert (await account.call("GET", "/api/v1/me")).status_code == 200
    asked = 0
    for route in served:
        if service_accounts_allowed(route.endpoint) or not _asks_who_calls(route.dependant):
            continue
        path = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), route.path)
        for method in route.methods or ():
            answer = await account.call(method, path)
            assert answer.status_code == 403, (method, route.path, answer.text)
            assert "Service accounts" in answer.json()["detail"], (method, route.path)
            asked += 1
    assert asked > 150


@pytest.mark.db
@pytest.mark.asyncio(loop_scope="module")
async def test_routes_with_their_own_token_check_refuse_an_account(world: AccountWorld) -> None:
    """They verify the token themselves: accepting invitations, platform administration."""
    account = await world.account(DRAFTING)
    for method, path in (
        ("GET", "/api/v1/invitations/pending"),
        ("POST", "/api/v1/invitations/accept"),
        ("GET", "/api/v1/platform/tenants"),
        ("GET", "/api/v1/platform/health"),
    ):
        answer = await account.call(method, path, json={} if method == "POST" else None)
        assert answer.status_code == 403, (path, answer.text)


@pytest.mark.db
@pytest.mark.asyncio(loop_scope="module")
async def test_a_new_route_is_closed_until_it_is_marked(world: AccountWorld) -> None:
    app: FastAPI = world.app

    @app.get("/forgotten-412")
    async def forgotten(ctx: CurrentContext) -> str:
        return ctx.user_id

    @app.get("/opened-412")
    @allow_service_accounts
    async def opened(ctx: CurrentContext) -> str:
        return ctx.user_id

    account = await world.account([])
    assert (await account.call("GET", "/forgotten-412")).status_code == 403
    answer = await account.call("GET", "/opened-412")
    assert answer.status_code == 200
    assert answer.json() == account.user_id
