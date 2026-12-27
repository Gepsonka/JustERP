"""Company A attacks company B on every module route (issue #458, §5).

The routes come from the app, not from a list: every route a module mounts
needs a request in ``modules/<name>/tests/<name>_attacks.py`` (an
``Attack``), or a ``NoIds`` entry that the walk checks. Every record type that
is submitted needs a ``Submittable`` there. ``isolation_kit`` says what those
are and how an attack is judged. The generic routes are attacked in
``test_isolation_entities.py``.
"""

from __future__ import annotations

import importlib
import sys
import traceback
import typing
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, replace
from functools import cache
from typing import Any
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
import yaml
from erp_core.db import close_pool
from erp_core.deps import RequestContext, service_accounts_allowed
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.discovery import load_repo_manifests
from erp_core.modules.features import invalidate_feature_cache
from erp_core.service_accounts import AccountAccess, Guarantor, Scope
from erp_core.storage import ensure_bucket, get_s3_client, s3_settings_from_env
from erp_core.testing import clear_module_enabled_cache, create_app
from fastapi.routing import APIRoute
from isolation_kit import (
    ADMIN_DSN,
    MODULES,
    ROLES,
    SUCCESS,
    Attack,
    Call,
    Company,
    NoIds,
    Prepare,
    Prepared,
    Rows,
    SharedNames,
    Submittable,
    World,
    app_as,
    build_call,
    drop_companies,
    held_by_a,
    make_company,
    run_attack,
)
from pydantic import BaseModel

#: The modules that keep attacks, by name.
ATTACKED = sorted(path.parent.parent.name for path in MODULES.glob("*/tests/*_attacks.py"))


Entry = Attack | NoIds | SharedNames


def _attacks(module: str) -> Any:
    """``modules/<module>/tests/<module>_attacks.py``; the others import it by name."""
    for folder in sorted(str(path) for path in MODULES.glob("*/tests")):
        if folder not in sys.path:
            sys.path.append(folder)
    return importlib.import_module(f"{module}_attacks")


@dataclass(frozen=True)
class Route:
    """One route of one module, under every path it is mounted at."""

    module: str
    method: str
    endpoint: Any
    #: ``/api/v1/m/<module>/...`` and, with an ``api_prefix``, the short path.
    paths: tuple[str, ...]
    route: APIRoute

    @property
    def keys(self) -> list[str]:
        return [f"{self.method} {path}" for path in self.paths]


@cache
def _routes() -> tuple[Route, ...]:
    app = create_app()
    served: set[str] = set(app.state.module_route_paths)
    prefixes = {
        name: str(manifest.api_prefix)
        for name, manifest in load_repo_manifests(MODULES).items()
        if manifest.api_prefix is not None
    }
    routes = []
    for registration in app.state.module_routers:
        mounts = [f"/api/v1/m/{registration.module}{registration.prefix}"]
        if registration.module in prefixes:
            mounts.append(prefixes[registration.module])
        for route in registration.router.routes:
            if not isinstance(route, APIRoute):
                continue
            for method in sorted(route.methods or ()):
                paths = tuple(f"{mount}{route.path}" for mount in mounts)
                routes.append(Route(registration.module, method, route.endpoint, paths, route))
    listed = {key for route in routes for key in route.keys}
    assert listed == served, f"routes the walk does not see: {sorted(served ^ listed)}"
    return tuple(routes)


def _specs(module: str) -> list[tuple[Entry, Route]]:
    """The module's entries with the route each one is for."""
    by_key = {key: route for route in _routes() for key in route.keys}
    return [(spec, by_key[spec.route]) for spec in _attacks(module).ROUTES if spec.route in by_key]


def _uuids_in(annotation: Any, seen: set[type]) -> bool:
    if annotation is UUID:
        return True
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        if annotation in seen:
            return False
        seen.add(annotation)
        return any(_uuids_in(f.annotation, seen) for f in annotation.model_fields.values())
    return any(_uuids_in(part, seen) for part in typing.get_args(annotation))


def _parameters(dependant: Any) -> Iterator[Any]:
    yield from dependant.query_params
    yield from dependant.body_params
    for sub in dependant.dependencies:
        yield from _parameters(sub)


def _takes_a_uuid(route: Route) -> bool:
    """In the path, the query or the body, as far as the endpoint declares them."""
    dependant = route.route.dependant
    declared = [*dependant.path_params, *_parameters(dependant)]
    return any(_uuids_in(parameter.field_info.annotation, set()) for parameter in declared)


def _shipped_names() -> set[str]:
    """Record types and module reports: the names every company shares."""
    names = set()
    for path in MODULES.glob("*/metadata/entities/*.yaml"):
        document = yaml.safe_load(path.read_text())
        names.add(f"{document['module']}.{document['entity']}")
    for path in MODULES.glob("*/metadata/reports/*.yaml"):
        names.add(f"{path.parts[-4]}.{yaml.safe_load(path.read_text())['name']}")
    return names


def test_every_module_route_is_attacked() -> None:
    entries: dict[str, list[Entry]] = {}
    for module in ATTACKED:
        for spec in _attacks(module).ROUTES:
            entries.setdefault(spec.route, []).append(spec)
    served = {key for route in _routes() for key in route.keys}
    problems = [f"{key}: no module mounts this route any more" for key in set(entries) - served]
    for route in _routes():
        specs = [spec for key in route.keys for spec in entries.get(key, [])]
        name = route.keys[-1]
        if not specs:
            problems.append(
                f"{name}: nothing attacks this route. Add an Attack (its own request, with"
                " the ids it takes) to ROUTES in"
                f" modules/{route.module}/tests/{route.module}_attacks.py, or a NoIds entry"
                " when it takes none; isolation_kit.py says what each needs."
            )
            continue
        excused = [spec for spec in specs if isinstance(spec, NoIds)]
        if excused and ("{" in route.paths[0] or _takes_a_uuid(route)):
            problems.append(f"{name}: NoIds, but the route takes an id: it needs an Attack")
        if any(isinstance(spec, SharedNames) for spec in specs) and _takes_a_uuid(route):
            problems.append(f"{name}: SharedNames, but the route takes an id: it needs an Attack")
        if service_accounts_allowed(route.endpoint) and not any(
            isinstance(spec, Attack) and spec.account for spec in specs
        ):
            problems.append(
                f"{name}: open to service accounts: give its Attack the `account` scopes"
            )
    assert not problems, "\n".join(sorted(problems))


def _submittable() -> set[str]:
    entities = set()
    for path in MODULES.glob("*/metadata/entities/*.yaml"):
        document = yaml.safe_load(path.read_text())
        if document.get("submittable"):
            entities.add(f"{document['module']}.{document['entity']}")
    return entities


def _documents() -> dict[str, Submittable]:
    return {
        document.entity: document
        for module in ATTACKED
        for document in getattr(_attacks(module), "DOCUMENTS", [])
    }


def test_every_submittable_record_type_is_attacked() -> None:
    missing = _submittable() - set(_documents())
    assert not missing, (
        f"submitted and cancelled, but in no DOCUMENTS of a modules/*/tests/*_attacks.py:"
        f" {sorted(missing)}"
    )


# -- The attacks ----------------------------------------------------------------


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[World]:
    """Two companies with every module; their documents are shared by the tests."""
    with pytest.MonkeyPatch.context() as patch:
        # What each module's routes need set, as its attacks say.
        for module in ATTACKED:
            for name, value in getattr(_attacks(module), "ENVIRONMENT", {}).items():
                patch.setenv(name, value)
        settings = s3_settings_from_env()
        if settings.endpoint_url and settings.bucket:
            ensure_bucket(get_s3_client(settings), settings.bucket)
        admin = await asyncpg.connect(ADMIN_DSN)
        companies = []
        try:
            for tag in ("A", "B"):
                companies.append(
                    await make_company(admin, tag, sorted(load_repo_manifests(MODULES)))
                )
            _forget_caches()
            yield World(companies[0], companies[1], await Rows.of(admin), admin)
        finally:
            await close_pool()
            await drop_companies(admin, companies)
            await admin.close()
            _forget_caches()


def _forget_caches() -> None:
    for module in ATTACKED:
        for cached in getattr(_attacks(module), "CACHES", ()):
            cached.cache_clear()
    clear_module_enabled_cache()
    invalidate_all_cached()
    invalidate_feature_cache()


async def _as_service_account(world: World, scopes: dict[str, frozenset[str]]) -> World:
    """The same attacker as a service account of company A with ``scopes``."""
    account_id, user_id = uuid.uuid4(), uuid.uuid4()
    name = f"Attacker {account_id}"
    # Each request checks that the account exists and is enabled; its scopes
    # come with the signed-in context below.
    await world.admin.execute(
        "INSERT INTO core.service_account (id, tenant_id, auth_user_id, name)"
        " VALUES ($1, $2, $3, $4)",
        account_id,
        world.a.tenant_id,
        user_id,
        name,
    )
    account = AccountAccess(
        account_id=account_id,
        user_id=user_id,
        name=name,
        scopes=tuple(Scope(entity, actions) for entity, actions in scopes.items()),
        guarantors=(Guarantor(world.a.user_id, ROLES),),
    )
    context = RequestContext(
        user_id=str(account.user_id),
        tenant_id=str(world.a.tenant_id),
        roles=(),
        platform_admin=False,
        principal_type="service",
        scopes=tuple(text for scope in account.scopes for text in scope.as_text()),
        account=account,
    )
    # ``prepared`` and ``sent`` stay the sets of the test's world.
    return replace(world, a=world.a.acting(app_as(context)))


def _only_shared_names(spec: SharedNames) -> Prepare:
    """``spec.prepare``, refusing a path value that could be one company's own."""

    async def prepare(company: Company) -> Prepared:
        made = await spec.prepare(company)
        values = set((await build_call(made, made.ids)).path.values())
        assert not made.ids, "names every company shares are not ids"
        assert values <= _shipped_names(), f"not shared names: {values}"
        return made

    return prepare


def _kept() -> frozenset[str]:
    """The tables any attack writes B's ids in: the tests share the companies."""
    return frozenset(
        spec.keeps
        for module in ATTACKED
        for spec, _route in _specs(module)
        if isinstance(spec, Attack) and spec.keeps
    )


def _failure(route: str) -> str:
    return f"{route}: could not be attacked:\n{traceback.format_exc(limit=-4)}"


@pytest.mark.db
@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("module", ATTACKED)
async def test_the_routes_of_a_module_hold_against_another_company(
    world: World, module: str
) -> None:
    problems: list[str] = []
    for spec, route in _specs(module):
        aliases = [key for key in route.keys if key != spec.route]
        prepare = spec.prepare
        if isinstance(spec, SharedNames):
            prepare = _only_shared_names(spec)
        attackers = [world]
        if isinstance(spec, Attack) and spec.account:
            attackers.append(await _as_service_account(world, dict(spec.account)))
        for attacker in attackers:
            try:
                problems += await run_attack(
                    attacker,
                    spec.route,
                    prepare,
                    spec.status,
                    aliases=aliases,
                    done=None if isinstance(spec, SharedNames) else spec.done,
                )
            except Exception:  # noqa: BLE001 - one broken preparation hides no other route
                problems.append(_failure(spec.route))
    problems += await held_by_a(world, _kept())
    assert not problems, "\n\n".join(problems)


@pytest.mark.db
@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("entity", sorted(_submittable()))
async def test_submit_cancel_and_amend_hold_against_another_company(
    world: World, entity: str
) -> None:
    document = _documents()[entity]
    problems: list[str] = []
    for number, action in enumerate(document.steps):
        before = document.steps[:number]
        route = f"POST /api/v1/resource/{entity}/{{id}}/actions/{action}"

        async def prepare(company: Company, before: tuple[str, ...] = before) -> Prepared:
            doc = await document.draft(company)
            for step in before:
                doc = await company.act(entity, doc, step)
            return Prepared(
                ids={"id": str(doc["id"])},
                call=lambda i: Call(path={"id": i["id"]}, json={"version": doc["version"]}),
            )

        try:
            problems += await run_attack(world, route, prepare, SUCCESS)
        except Exception:  # noqa: BLE001 - one broken step hides no other
            problems.append(_failure(route))
    problems += await held_by_a(world, _kept())
    assert not problems, "\n\n".join(problems)
