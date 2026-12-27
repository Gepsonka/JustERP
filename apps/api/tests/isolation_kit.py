"""Attacks between two companies on module routes (issue #458).

The kernel half of ``test_isolation_modules.py``: what a module says about its
routes, the two companies, and how one attack is judged. It names no module.
Each module keeps its own requests in ``modules/<name>/tests/<name>_attacks.py``:

``ROUTES``
    One :class:`Attack` or :class:`NoIds` per route the module mounts.
``DOCUMENTS``
    One :class:`Submittable` per record type that is submitted and cancelled.
``ENVIRONMENT`` and ``CACHES``
    Optional: the environment variables the routes need, and the cached
    functions (settings) that must forget what another test read before.

An attack builds the same documents in both companies. Company A then sends the
route's own request with company B's ids in it, one id at a time and all at
once. Each answer has to be the one a made-up id gets, and B's rows have to be
as they were. Afterwards the same request with A's own ids has to succeed: a
request that is refused whoever owns the documents would prove nothing.
"""

from __future__ import annotations

import copy
import inspect
import json
import os
import re
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import asyncpg
import httpx
from erp_api.ratelimit import require_rate_limit
from erp_core.deps import RequestContext, get_request_context
from erp_core.modules.activation import plan_enable
from erp_core.modules.discovery import discover_modules, load_repo_manifests
from erp_core.modules.lifecycle import apply_enable_plan
from erp_core.testing import create_app, create_identity_user, delete_identity_user
from fastapi import FastAPI

MODULES = Path(__file__).resolve().parents[3] / "modules"

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")

#: The roles the two companies' administrators hold. Some documents are
#: cancelled with a manager's grant only.
ROLES: tuple[str, ...] = (
    "Tenant Admin",
    "System Manager",
    "Accounts Manager",
    "Invoicing Manager",
    "Payments Manager",
    "Purchase Manager",
    "Purchase User",
    "Sales Manager",
    "Stock Manager",
    "Director",
)

SUCCESS = frozenset({200, 201, 202, 204})

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TIME = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(\.\d+)?(Z|[+-]\d\d:\d\d)?")

Ids = Mapping[str, str]


# -- What a module says ---------------------------------------------------------


@dataclass(frozen=True)
class Call:
    """One request without its method and path template."""

    path: Mapping[str, Any] = field(default_factory=dict)
    query: Mapping[str, Any] | None = None
    json: Any = None
    content: str | None = None
    files: Mapping[str, Any] | None = None
    #: What an earlier request sent for this one to work on (an uploaded file).
    planted: str | None = None

    def sent(self) -> str:
        """Everything that leaves the client, to see which ids are in it."""
        parts = (self.path, self.query, self.json, self.content, self.files, self.planted)
        return repr(parts)


@dataclass(frozen=True)
class Prepared:
    """One company's side of an attack.

    ``ids`` name the documents the request points at, and only those: each one
    is swapped for the other company's. ``call`` builds the request from them;
    everything else it needs (versions, dates, amounts) it takes from the
    company that was prepared. ``call`` may be a coroutine when the ids have to
    be sent ahead of the attacked request; it then says so in ``planted``.
    """

    call: Callable[[Ids], Call | Awaitable[Call]]
    ids: Ids = field(default_factory=dict)


Prepare = Callable[["Company"], Awaitable[Prepared]]


@dataclass(frozen=True)
class Attack:
    """A route that takes ids (or names) of documents.

    ``route`` is ``"METHOD /full/path/{param}"``. ``status`` is what the
    company's own request answers when the route does its work; ``done`` looks
    at the body as well, where a success status can hide that nothing happened.
    """

    route: str
    prepare: Prepare
    status: frozenset[int] = SUCCESS
    #: For a route open to service accounts: record type -> actions of the
    #: scopes with which one of company A attacks it as well.
    account: Mapping[str, frozenset[str]] | None = None
    done: Callable[[Any], bool] | None = None
    #: A table of A's in which the route writes down what it was asked, so B's
    #: id may stand there. Say what keeps the id from reaching B's record.
    keeps: str | None = None


@dataclass(frozen=True)
class NoIds:
    """A route that takes no id, so there is nothing to swap.

    Only for a route without a path parameter and without a ``uuid`` in its
    query or body; the walk checks that. It is still called, as company A, and
    the answer must show nothing of company B. ``prepare`` gives both
    companies something such a list could show.
    """

    route: str
    why: str
    prepare: Prepare | None = None
    status: frozenset[int] = SUCCESS
    done: Callable[[Any], bool] | None = None


@dataclass(frozen=True)
class SharedNames:
    """A route whose path holds names every company shares, and no id.

    The name of a record type or of a report a module ships; the walk checks
    that every value the call puts in the path is one of those, and that the
    route takes no ``uuid``. It is still called, as company A, and the answer
    must show nothing of company B.
    """

    route: str
    why: str
    prepare: Prepare
    status: frozenset[int] = SUCCESS


@dataclass(frozen=True)
class Submittable:
    """A record type that is submitted, cancelled and amended.

    ``draft`` makes a new document that every step can follow. ``steps`` are
    its lifecycle actions in order; each is attacked on a document that the
    steps before it were taken on (a workflow has its own names for them).
    """

    entity: str
    draft: Callable[[Company], Awaitable[dict[str, Any]]]
    steps: tuple[str, ...] = ("submit", "cancel", "amend")


# -- The companies ----------------------------------------------------------------


class Company:
    """One tenant with its administrator, and the documents made in it."""

    def __init__(self, tenant_id: UUID, user_id: UUID, tag: str) -> None:
        self.tenant_id = tenant_id
        self.user_id = user_id
        #: In the names of its documents, so a leak into another company shows.
        self.marker = f"{tag}mark{tenant_id.hex[:6]}"
        self.app = _app(
            RequestContext(
                user_id=str(user_id),
                tenant_id=str(tenant_id),
                roles=ROLES,
                platform_admin=False,
                principal_type="user",
                scopes=(),
            )
        )
        self._memo: dict[object, Any] = {}

    def unique(self, prefix: str = "") -> str:
        """A name or code no other document has, carrying the company's marker."""
        return f"{prefix}{self.marker}-{uuid.uuid4().hex[:8]}"

    def acting(self, app: FastAPI) -> Company:
        """The same company, sending as another principal.

        Master data is shared with it: what :meth:`once` made already is not
        made again with rights the principal may not have.
        """
        other = copy.copy(self)
        other.app = app
        return other

    async def send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        transport = httpx.ASGITransport(app=self.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, url, **kwargs)

    async def ok(self, method: str, url: str, **kwargs: Any) -> Any:
        """A request that has to succeed; its JSON body."""
        response = await self.send(method, url, **kwargs)
        assert response.status_code in SUCCESS, (
            f"{method} {url} -> {response.status_code}: {response.text[:600]}"
        )
        return response.json() if response.content else None

    async def create(self, entity: str, values: dict[str, Any]) -> dict[str, Any]:
        return cast(
            "dict[str, Any]",
            await self.ok("POST", f"/api/v1/resource/{entity}", json=values),
        )

    async def act(self, entity: str, doc: Mapping[str, Any], action: str) -> dict[str, Any]:
        """Submit, cancel or amend a document."""
        return cast(
            "dict[str, Any]",
            await self.ok(
                "POST",
                f"/api/v1/resource/{entity}/{doc['id']}/actions/{action}",
                json={"version": doc["version"]},
            ),
        )

    async def once[T](self, make: Callable[[Company], Awaitable[T]]) -> T:
        """What ``make`` returns, made only the first time (master data)."""
        if make not in self._memo:
            self._memo[make] = await make(self)
        return cast("T", self._memo[make])


def _app(context: RequestContext) -> FastAPI:
    app = create_app()
    app.dependency_overrides[get_request_context] = lambda: context
    # An attack is many requests of one user; the limit is tested elsewhere.
    app.dependency_overrides[require_rate_limit] = lambda: None
    return app


def app_as(context: RequestContext) -> FastAPI:
    """The API as another principal of a company (a service account)."""
    return _app(context)


async def make_company(admin: asyncpg.Connection, tag: str, modules: Sequence[str]) -> Company:
    """A new tenant with ``modules`` and what they depend on enabled."""
    tenant_id = uuid.uuid4()
    user_id = uuid.uuid4()
    await create_identity_user(admin, user_id, f"iso458-{tag}-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Isolation {tag}",
        f"iso458-{tag}-{tenant_id.hex[:12]}",
    )
    await admin.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    for role in ROLES:
        role_id = uuid.uuid4()
        await admin.execute(
            "INSERT INTO core.role (id, tenant_id, name) VALUES ($1, $2, $3)",
            role_id,
            tenant_id,
            role,
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            tenant_id,
            user_id,
            role_id,
        )
    manifests = load_repo_manifests(MODULES)
    plan = plan_enable(set(modules), set(), manifests)
    await apply_enable_plan(
        admin,
        tenant_id=tenant_id,
        plan=plan,
        modules=dict(discover_modules()),
    )
    return Company(tenant_id, user_id, tag)


async def _tenant_tables(admin: asyncpg.Connection) -> list[str]:
    rows = await admin.fetch(
        "SELECT format('%I.%I', c.table_schema, c.table_name) AS name"
        " FROM information_schema.columns c"
        " JOIN information_schema.tables t ON t.table_schema = c.table_schema"
        " AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE'"
        " WHERE c.column_name = 'tenant_id' AND c.data_type = 'uuid'"
        " AND c.table_schema NOT IN ('pg_catalog', 'information_schema') ORDER BY 1"
    )
    return [str(row["name"]) for row in rows]


class Rows:
    """Every row of a company, column by column, to compare before and after."""

    def __init__(self, admin: asyncpg.Connection, tables: list[str]) -> None:
        self._admin = admin
        self._query = " UNION ALL ".join(
            f"SELECT '{table}' AS t, to_jsonb(x)::text AS row FROM {table} x"  # noqa: S608 catalogue identifiers
            " WHERE x.tenant_id = $1"
            for table in tables
        )

    @classmethod
    async def of(cls, admin: asyncpg.Connection) -> Rows:
        return cls(admin, await _tenant_tables(admin))

    async def read(self, company: Company) -> Counter[tuple[str, str]]:
        rows = await self._admin.fetch(self._query, company.tenant_id)
        return Counter((str(row["t"]), str(row["row"])) for row in rows)


def _values(value: Any) -> Iterator[str]:
    """Every string in a row, however deep."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _values(item)
    elif isinstance(value, list):
        for item in value:
            yield from _values(item)


def _record_ids(rows: Counter[tuple[str, str]]) -> set[str]:
    """The ids of the records in ``rows``."""
    found = (json.loads(row).get("id") for _table, row in rows)
    return {value for value in found if isinstance(value, str) and _UUID.fullmatch(value)}


async def ids_of_b_only(world: World) -> set[str]:
    """The ids that are company B's alone.

    B and its administrator, every record B has, and what an attack was
    prepared with (some routes name a record by another column than ``id``).
    """
    theirs = _record_ids(await world.rows.read(world.b)) | world.prepared
    theirs |= {str(world.b.tenant_id), str(world.b.user_id)}
    return theirs - _record_ids(await world.rows.read(world.a))


def _difference(before: Counter[tuple[str, str]], after: Counter[tuple[str, str]]) -> str | None:
    gone = list((before - after).elements())
    new = list((after - before).elements())
    if not gone and not new:
        return None
    shown = [f"- {table} {row[:400]}" for table, row in gone[:3]]
    shown += [f"+ {table} {row[:400]}" for table, row in new[:3]]
    return "\n".join(shown)


async def drop_companies(admin: asyncpg.Connection, companies: Sequence[Company]) -> None:
    """Delete everything the two companies hold."""
    tenants = [company.tenant_id for company in companies]
    users = [company.user_id for company in companies]
    tables = await _tenant_tables(admin)
    async with admin.transaction():
        await admin.execute("SET LOCAL session_replication_role = replica")
        for table in tables:
            await admin.execute(f"DELETE FROM {table} WHERE tenant_id = ANY($1::uuid[])", tenants)  # noqa: S608 catalogue identifiers
        queues = await admin.fetch(
            "SELECT format('queue.%I', tablename) AS name FROM pg_tables"
            " WHERE schemaname = 'queue' AND starts_with(tablename, 'q_')"
        )
        for row in queues:
            await admin.execute(
                f"DELETE FROM {row['name']} WHERE message->>'tenant_id' = ANY($1::text[])",  # noqa: S608 catalogue identifiers
                [str(tenant) for tenant in tenants],
            )
        await admin.execute('DELETE FROM core."user" WHERE id = ANY($1::uuid[])', users)
        await admin.execute("DELETE FROM core.tenant WHERE id = ANY($1::uuid[])", tenants)
    for user in users:
        await delete_identity_user(admin, user)


# -- One attack -----------------------------------------------------------------


@dataclass
class World:
    """Company ``a`` attacks company ``b``."""

    a: Company
    b: Company
    rows: Rows
    admin: asyncpg.Connection
    #: B's ids the attacks were prepared with.
    prepared: set[str] = field(default_factory=set)
    #: B's ids A has put in a request: A may be shown those again.
    sent: set[str] = field(default_factory=set)


def _made_up(own: str) -> str:
    """An id nothing has, shaped like ``own``."""
    if _UUID.fullmatch(own):
        return str(uuid.uuid4())
    return f"{own[: max(0, len(own) - 8)]}{uuid.uuid4().hex[:8]}"


def _plain(response: httpx.Response, sent: Mapping[str, str], theirs: set[str]) -> tuple[int, str]:
    """Status and body without what two equal answers may differ in.

    The ids of the request become their names, times and the ids of records the
    request made (never one of B's) become placeholders.
    """
    text = response.text
    for name, value in sent.items():
        text = text.replace(value, f"<{name}>")
    text = _TIME.sub("<time>", text)
    return response.status_code, _UUID.sub(
        lambda found: found[0] if found[0] in theirs else "<new>", text
    )


def _url(route: str, call: Call) -> tuple[str, str]:
    method, template = route.split(" ", 1)
    url = template
    for name, value in call.path.items():
        url = re.sub(rf"\{{{name}(:path)?\}}", str(value), url)
    assert "{" not in url, f"{route}: a path parameter is missing from the call"
    return method, url


def _request_kwargs(call: Call) -> dict[str, Any]:
    kwargs: dict[str, Any] = {}
    if call.query is not None:
        kwargs["params"] = call.query
    if call.json is not None:
        kwargs["json"] = call.json
    if call.content is not None:
        kwargs["content"] = call.content
    if call.files is not None:
        kwargs["files"] = call.files
    return kwargs


def _leaks(world: World, theirs: set[str], text: str, sent: Sequence[str]) -> str | None:
    """Anything of company B in an answer to A that A did not put there."""
    for value in sent:
        text = text.replace(value, "")
    theirs = theirs - world.sent
    if world.b.marker in text:
        start = text.index(world.b.marker)
        return f"the name {text[max(0, start - 100) : start + 60]!r}"
    found = theirs.intersection(_UUID.findall(text))
    return f"the ids {sorted(found)}" if found else None


async def build_call(prepared: Prepared, ids: Ids) -> Call:
    """The request of ``prepared`` that names ``ids``."""
    call = prepared.call(ids)
    return await call if inspect.isawaitable(call) else call


async def _prepare_both(
    world: World, route: str, prepare: Prepare | None
) -> tuple[Prepared, Prepared]:
    """A's request and B's, and a check that they can prove something."""
    mine = theirs = Prepared(call=lambda _ids: Call())
    if prepare is not None:
        theirs = await prepare(world.b)
        mine = await prepare(world.a)
    assert mine.ids.keys() == theirs.ids.keys(), f"{route}: the two companies name other ids"
    for name, own in mine.ids.items():
        assert own != theirs.ids[name], f"{route}: {name!r} is the same in both companies"
        sent = (await build_call(mine, mine.ids)).sent()
        assert own in sent, f"{route}: the request never sends {name!r}"

    rows = await world.rows.read(world.b)
    held = {value for _table, row in rows for value in _values(json.loads(row))}
    for name, value in theirs.ids.items():
        # Otherwise the attack would not be on anything of B.
        assert not _UUID.fullmatch(value) or value in held, f"{route}: {name!r} is nothing of B's"
    world.prepared.update(value for value in theirs.ids.values() if _UUID.fullmatch(value))
    return mine, theirs


async def _send_foreign(
    world: World,
    path: str,
    *,
    mine: Prepared,
    theirs: Prepared,
    swap: tuple[str, ...],
    b_only: set[str],
) -> list[str]:
    """Send B's ids in the places of ``swap``: the answer must be that of made-up ids."""
    problems: list[str] = []
    label = f"{path} with B's {', '.join(swap)}"
    foreign = {**mine.ids, **{name: theirs.ids[name] for name in swap}}
    missing = {**mine.ids, **{name: _made_up(mine.ids[name]) for name in swap}}
    answers = []
    for ids in (missing, foreign):
        call = await build_call(mine, ids)
        world.sent.update(set(theirs.ids.values()) & set(ids.values()))
        method, url = _url(path, call)
        response = await world.a.send(method, url, **_request_kwargs(call))
        if response.status_code >= 500:
            problems.append(f"{label}: {response.status_code} {response.text[:300]}")
        leak = _leaks(world, b_only, response.text, [ids[name] for name in swap])
        if leak:
            problems.append(f"{label}: the answer shows {leak}")
        answers.append(_plain(response, {name: ids[name] for name in swap}, b_only))
    if answers[0] != answers[1]:
        problems.append(
            f"{label}: not answered like an id that does not exist:\n"
            f"  made up: {answers[0][0]} {answers[0][1][:300]}\n"
            f"  B's:     {answers[1][0]} {answers[1][1][:300]}"
        )
    return problems


async def _control(
    world: World,
    route: str,
    *,
    mine: Prepared,
    status: frozenset[int],
    done: Callable[[Any], bool] | None,
    b_only: set[str],
) -> list[str]:
    """A's own request does the work; also the only call of a route that takes no id."""
    problems: list[str] = []
    call = await build_call(mine, mine.ids)
    method, url = _url(route, call)
    response = await world.a.send(method, url, **_request_kwargs(call))
    if response.status_code not in status or (done and not done(response.json())):
        problems.append(
            f"{route}: A's own request answers {response.status_code} without doing the"
            f" work, so the attacks prove nothing: {response.text[:400]}"
        )
    leak = _leaks(world, b_only, response.text, [])
    if leak:
        problems.append(f"{route}: the answer to A's own request shows {leak}")
    return problems


async def run_attack(
    world: World,
    route: str,
    prepare: Prepare | None,
    status: frozenset[int],
    *,
    aliases: Sequence[str] = (),
    done: Callable[[Any], bool] | None = None,
) -> list[str]:
    """Attack one route; the problems found, empty when it holds.

    ``aliases`` are other paths of the same route: they get the attacks too.
    """
    mine, theirs = await _prepare_both(world, route, prepare)
    swaps: list[tuple[str, ...]] = [(name,) for name in mine.ids]
    if len(mine.ids) > 1:
        swaps.append(tuple(mine.ids))
    before = await world.rows.read(world.b)
    b_only = await ids_of_b_only(world)
    problems: list[str] = []
    for swap in swaps:
        for path in (route, *aliases):
            problems += await _send_foreign(
                world, path, mine=mine, theirs=theirs, swap=swap, b_only=b_only
            )
            after = await world.rows.read(world.b)
            changed = _difference(before, after)
            if changed:
                problems.append(f"{path} with B's {', '.join(swap)}: B's rows changed:\n{changed}")
                before = after

    problems += await _control(world, route, mine=mine, status=status, done=done, b_only=b_only)
    changed = _difference(before, await world.rows.read(world.b))
    if changed:
        problems.append(f"{route}: A's own request changed B's rows:\n{changed}")
    return problems


async def held_by_a(world: World, keeps: frozenset[str] = frozenset()) -> list[str]:
    """B's ids stored in A's rows: a link across companies that was accepted.

    Only a value that is the id counts. A filter A typed, kept as text, may
    name it, and so may the ``keeps`` tables of the attacks.
    """
    theirs = await ids_of_b_only(world)
    problems = []
    for table, row in await world.rows.read(world.a):
        found = theirs.intersection(_values(json.loads(row)))
        if found and table not in keeps:
            problems.append(f"A's row in {table} names B's {sorted(found)}: {row[:400]}")
    return problems
