"""Company A attacks company B on every module route (issue #458, §5).

The routes come from the app, not from a list: every route a module mounts
needs a request in ``modules/<name>/tests/<name>_attacks.py`` (an
``Attack``), or a ``NoIds`` entry that the walk checks. Every id a route
declares, and every one its ``holds`` states, has to be sent. Every record
type that is submitted needs a ``Submittable`` there, and every worker job a
``Job``. ``isolation_kit`` says what those are and how an attack is judged.
The generic routes are attacked in ``test_isolation_entities.py``.

After a module's attacks a third company makes the same records, and A's
reading requests have to answer as before.
"""

from __future__ import annotations

import importlib
import json
import pkgutil
import re
import sys
import traceback
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from dataclasses import dataclass, replace
from functools import cache
from types import SimpleNamespace
from typing import Any, cast, get_args, get_origin
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
import yaml
from erp_core.db import close_pool
from erp_core.definitions.entity import EntityDefinition
from erp_core.definitions.loader import load_definitions, module_folders
from erp_core.deps import RequestContext, service_accounts_allowed
from erp_core.events import HANDLER_SPEC_ATTRIBUTE
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.discovery import discover_modules, load_repo_manifests
from erp_core.modules.features import invalidate_feature_cache
from erp_core.service_accounts import AccountAccess, Guarantor, Scope
from erp_core.storage import ensure_bucket, get_s3_client, s3_settings_from_env
from erp_core.testing import clear_module_enabled_cache, create_app
from erp_worker.custom_entities import fill_record_copies
from erp_worker.custom_fields import clear_custom_field_values, drop_custom_field_index
from erp_worker.sessions import end_sessions
from fastapi.routing import APIRoute
from isolation_kit import (
    ADMIN_DSN,
    MODULES,
    ROLES,
    SUCCESS,
    Attack,
    Call,
    Cleanup,
    Company,
    Different,
    IdlessJob,
    Job,
    Known,
    NoIds,
    Prepare,
    Prepared,
    Rows,
    SharedNames,
    Submittable,
    World,
    _pointing_at_b,
    add_records,
    app_as,
    build_call,
    drop_companies,
    held_by_a,
    make_company,
    run_attack,
    run_cleanup,
    run_job_attack,
    unaffected_by,
    without_known,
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


def _dependants(dependant: Any) -> Iterator[Any]:
    yield dependant
    for sub in dependant.dependencies:
        yield from _dependants(sub)


def _declared(route: Route) -> set[str]:
    """Where the endpoint declares a ``uuid``, as ``holds`` writes places."""

    def leaves(annotation: Any, where: str, seen: frozenset[type]) -> Iterator[str]:
        if annotation is UUID:
            yield where
        elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
            if annotation not in seen:
                for name, field in annotation.model_fields.items():
                    place = f"{where}.{field.alias or name}"
                    yield from leaves(field.annotation, place, seen | {annotation})
        else:
            mark = "[]" if get_origin(annotation) in (list, tuple, set) else ""
            for part in get_args(annotation):
                yield from leaves(part, where + mark, seen)

    places: set[str] = set()
    for dependant in _dependants(route.route.dependant):
        for part, parameters in (
            ("path", dependant.path_params),
            ("query", dependant.query_params),
            ("json", dependant.body_params),
        ):
            for parameter in parameters:
                annotation = parameter.field_info.annotation
                alone = part == "json" and len(dependant.body_params) == 1
                where = (
                    part if alone and isinstance(annotation, type) else f"{part}.{parameter.alias}"
                )
                places.update(leaves(annotation, where, frozenset()))
    return places


def _free(annotation: Any, seen: frozenset[type] = frozenset()) -> bool:
    """Whether a value of this type can have keys nobody declared."""
    if annotation is Any or annotation is dict or get_origin(annotation) in (dict, Mapping):
        return True
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation not in seen and any(
            _free(field.annotation, seen | {annotation})
            for field in annotation.model_fields.values()
        )
    return any(_free(part, seen) for part in get_args(annotation))


def _takes_free_json(route: Route) -> bool:
    """A body read from the request, or with a ``dict`` in it: types say nothing."""
    dependant = route.route.dependant
    read = route.method != "GET" and dependant.request_param_name and not dependant.body_params
    return bool(read) or any(
        _free(parameter.field_info.annotation)
        for one in _dependants(dependant)
        for parameter in one.body_params
    )


def _shipped_entities() -> Iterator[EntityDefinition]:
    for manifest in MODULES.glob("*/module.yaml"):
        folders = module_folders(manifest.parent.name, manifest.parent)
        yield from (shipped.definition for shipped in load_definitions(folders).entities)


def _shipped_names() -> set[str]:
    """Record types and module reports: the names every company shares."""
    names = {entity.key for entity in _shipped_entities()}
    for path in MODULES.glob("*/metadata/reports/*.yaml"):
        names.add(f"{path.parts[-4]}.{yaml.safe_load(path.read_text())['name']}")
    return names


def test_what_a_row_of_a_may_say_of_b() -> None:
    """An id A sent may be written down in a journal or a ``keeps`` table, no more."""
    sent, unsent = str(uuid.uuid4()), str(uuid.uuid4())
    a = cast("Company", SimpleNamespace())
    b = cast("Company", SimpleNamespace(marker="Bmark"))
    world = World(a, b, cast("Rows", None), cast("asyncpg.Connection", None), sent={sent})

    def found(table: str, **row: str) -> list[str]:
        rows = Counter([(table, json.dumps(row))])
        return _pointing_at_b(world, rows, {sent, unsent}, frozenset({"x.kept"}))

    for table in ("events.outbox", "audit.log", "x.kept"):
        assert not found(table, asked=sent)
        assert found(table, asked=unsent)
        assert found(table, note="about Bmark")
    assert found("x.other", asked=sent)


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
        takes_an_id = bool(_declared(route)) or any(spec.holds for spec in specs)
        if any(isinstance(spec, NoIds) for spec in specs) and (
            "{" in route.paths[0] or takes_an_id
        ):
            problems.append(f"{name}: NoIds, but the route takes an id: it needs an Attack")
        if any(isinstance(spec, SharedNames) for spec in specs) and takes_an_id:
            problems.append(f"{name}: SharedNames, but the route takes an id: it needs an Attack")
        if _takes_free_json(route) and all(spec.holds is None for spec in specs):
            problems.append(
                f"{name}: the body is free-form: state on its entry where it can hold ids,"
                ' as holds=("json.report_id",), or holds=() when it can hold none'
            )
        if service_accounts_allowed(route.endpoint) and not any(
            isinstance(spec, Attack) and spec.account for spec in specs
        ):
            problems.append(
                f"{name}: open to service accounts: give its Attack the `account` scopes"
            )
    assert not problems, "\n".join(sorted(problems))


def _submittable() -> set[str]:
    return {entity.key for entity in _shipped_entities() if entity.to_json().get("submittable")}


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


#: The kernel's own jobs that take something from their message.
KERNEL_JOBS = (
    IdlessJob(
        fill_record_copies,
        "attacked in test_custom_entities_isolation.py: the message names an entity",
    ),
    IdlessJob(drop_custom_field_index, "takes the names of a record type and a field"),
    IdlessJob(
        clear_custom_field_values,
        "takes names, and a position in the company's own records to go on from",
    ),
    IdlessJob(
        end_sessions,
        "takes a person, who is no company's own: nobody who works in any company is signed"
        " out (test_sessions_go_on_while_another_tenant_is_left)",
    ),
)


def _jobs(module: str) -> list[Job | IdlessJob]:
    return list(getattr(_attacks(module), "JOBS", []))


def _cleanups(module: str) -> list[Cleanup]:
    return list(getattr(_attacks(module), "CLEANUPS", []))


def _different(module: str) -> list[Different]:
    return list(getattr(_attacks(module), "DIFFERENT", []))


def _worker_functions() -> set[Callable[..., Any]]:
    """Every job and event handler in the module and worker packages.

    ``@scheduled`` ones aside: the scheduler's messages name no record.
    """
    packages = ["erp_worker"]
    for module in discover_modules().values():
        packages.append(type(module).__module__.split(".")[0])
    found: set[Callable[..., Any]] = set()
    for package in packages:
        for info in pkgutil.walk_packages(importlib.import_module(package).__path__, f"{package}."):
            if info.name.endswith("__main__"):
                continue
            for value in vars(importlib.import_module(info.name)).values():
                if (
                    hasattr(value, "__job_spec__") or hasattr(value, HANDLER_SPEC_ATTRIBUTE)
                ) and not hasattr(value, "__schedule_spec__"):
                    found.add(value)
    return found


def test_every_worker_job_is_attacked() -> None:
    listed = {job.handler for module in ATTACKED for job in _jobs(module)}
    listed |= {job.handler for job in KERNEL_JOBS}
    missing = sorted(f"{fn.__module__}.{fn.__name__}" for fn in _worker_functions() - listed)
    assert not missing, (
        "no attack sends these jobs another company's record. Add a Job to JOBS in the"
        " module's modules/<module>/tests/<module>_attacks.py, or an IdlessJob with the"
        f" reason when the message names none: {missing}"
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
        for module in ATTACKED:
            for target, name, value in getattr(_attacks(module), "PATCHES", ()):
                patch.setattr(target, name, value)
        admin = await asyncpg.connect(ADMIN_DSN)
        companies: list[Company] = []
        made = None
        try:
            modules = sorted(load_repo_manifests(MODULES))
            a = await make_company(admin, "A", modules)
            companies.append(a)
            # The same administrator: a check of the user hides nothing.
            b = await make_company(admin, "B", modules, a.user_id)
            companies.append(b)
            _forget_caches()
            # B's own settings, stored before A has any: a query that forgets
            # the company meets B's row first, and, for what both got when they
            # were made, B's after A's.
            for module in ATTACKED:
                for setting in _different(module):
                    await setting.give_b(b)
            made = World(a, b, await Rows.of(admin), admin)
            yield made
        finally:
            await close_pool()
            await drop_companies(admin, [*companies, *(made.others if made else [])])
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
    """The tables any attack writes B's ids in: for the check of all of A's rows.

    The tests share the companies, so a row of one attack is still there later.
    """
    return frozenset(
        spec.keeps
        for module in ATTACKED
        for spec, _route in _specs(module)
        if isinstance(spec, Attack) and spec.keeps
    )


def _failure(route: str) -> str:
    return f"{route}: could not be attacked:\n{traceback.format_exc(limit=-4)}"


def _known() -> list[Known]:
    return [
        spec.known
        for module in ATTACKED
        for spec, _route in _specs(module)
        if isinstance(spec, Attack) and spec.known
    ]


async def _links_to_b(world: World) -> list[str]:
    """``held_by_a``, but for the rows the known holes leave."""
    known = [one.problem for one in _known()]
    return [
        problem
        for problem in await held_by_a(world, _kept())
        if not any(re.search(pattern, problem) for pattern in known)
    ]


def _never_sent(world: World, module: str) -> list[str]:
    """Ids the routes take that no attack of the module put in a request."""
    problems = []
    specs: dict[str, list[tuple[Entry, Route]]] = {}
    for spec, route in _specs(module):
        specs.setdefault(route.keys[-1], []).append((spec, route))
    for name, entries in specs.items():
        route = entries[0][1]
        needed = _declared(route).union(*(spec.holds or () for spec, _ in entries))
        sent = set().union(*(world.places.get(spec.route, set()) for spec, _ in entries))
        if needed - sent:
            problems.append(f"{name}: no attack sends {sorted(needed - sent)}")
    return problems


async def _others_add(world: World, module: str) -> list[str]:
    """A third company of the same administrator makes what the module's attacks make."""
    company = await make_company(
        world.admin, "C", sorted(load_repo_manifests(MODULES)), world.a.user_id
    )
    world.others.append(company)
    routes = [(spec.route, spec.prepare) for spec, _ in _specs(module) if spec.prepare]
    documents = getattr(_attacks(module), "DOCUMENTS", [])
    return await add_records(company, routes, documents)


# Before the attacks: A has nothing yet that could stand in for B's row.
@pytest.mark.db
@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("module", [name for name in ATTACKED if _different(name)])
async def test_a_company_is_answered_with_its_own_settings(world: World, module: str) -> None:
    for setting in _different(module):
        assert await setting.read_a(world.a) == setting.expected, f"not A's own {setting.what}"


@pytest.mark.db
@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("module", ATTACKED)
async def test_the_routes_of_a_module_hold_against_another_company(
    world: World, module: str
) -> None:
    problems: list[str] = []
    first_read = len(world.reads)
    for spec, route in _specs(module):
        aliases = [key for key in route.keys if key != spec.route]
        prepare = spec.prepare
        if isinstance(spec, SharedNames):
            prepare = _only_shared_names(spec)
        attackers = [world]
        if isinstance(spec, Attack) and spec.account:
            attackers.append(await _as_service_account(world, dict(spec.account)))
        found: list[str] = []
        for attacker in attackers:
            try:
                found += await run_attack(
                    attacker,
                    spec.route,
                    prepare,
                    spec.status,
                    aliases=aliases,
                    done=None if isinstance(spec, SharedNames) else spec.done,
                    keeps=frozenset(
                        {spec.keeps} if isinstance(spec, Attack) and spec.keeps else ()
                    ),
                )
            except Exception:  # noqa: BLE001 - one broken preparation hides no other route
                found.append(_failure(spec.route))
        known = spec.known if isinstance(spec, Attack) else None
        problems += without_known(found, known, spec.route)
    problems += _never_sent(world, module)

    async def add() -> list[str]:
        return await _others_add(world, module)

    if world.reads[first_read:]:
        problems += await unaffected_by(world.reads[first_read:], add)
    problems += await _links_to_b(world)
    assert not problems, "\n\n".join(problems)


@pytest.mark.db
@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("module", [name for name in ATTACKED if _jobs(name)])
async def test_the_jobs_of_a_module_hold_against_another_company(world: World, module: str) -> None:
    problems: list[str] = []
    for job in _jobs(module):
        if isinstance(job, Job):
            try:
                problems += await run_job_attack(world, job)
            except Exception:  # noqa: BLE001 - one broken preparation hides no other job
                problems.append(_failure(f"job {job.handler.__name__}"))
    problems += await _links_to_b(world)
    assert not problems, "\n\n".join(problems)


@pytest.mark.db
@pytest.mark.asyncio(loop_scope="module")
@pytest.mark.parametrize("module", [name for name in ATTACKED if _cleanups(name)])
async def test_the_cleanups_of_a_module_delete_nothing_of_another_company(
    world: World, module: str
) -> None:
    problems: list[str] = []
    for cleanup in _cleanups(module):
        problems += await run_cleanup(world, cleanup)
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
    problems += await _links_to_b(world)
    assert not problems, "\n\n".join(problems)
