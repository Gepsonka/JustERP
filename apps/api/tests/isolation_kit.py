"""Attacks between two companies on module routes (issue #458).

The kernel half of ``test_isolation_modules.py``: what a module says about its
routes, the two companies, and how one attack is judged. It names no module.
Each module keeps its own requests in ``modules/<name>/tests/<name>_attacks.py``:

``ROUTES``
    One :class:`Attack`, :class:`NoIds` or :class:`SharedNames` per route the
    module mounts.
``DOCUMENTS``
    One :class:`Submittable` per record type that is submitted and cancelled.
``DIFFERENT``
    Optional: one :class:`Different` per setting that the two companies hold
    other values of, so that reading the wrong company's row shows.
``CLEANUPS``
    Optional: one :class:`Cleanup` per scheduled job that deletes files.
``JOBS``
    One :class:`Job` or :class:`IdlessJob` per worker job and event handler
    (``@scheduled`` ones aside: their messages name nothing).
``ENVIRONMENT``, ``CACHES`` and ``PATCHES``
    Optional: the environment variables the routes need, the cached functions
    (settings) that must forget what another test read before, and what to
    put in place of code that would leave the machine.

The two companies have the same administrator: a check of the user does not
hide a missing check of the company.

An attack builds the same documents in both companies. Company A then sends the
route's own request with company B's ids in it, one id at a time and all at
once. Each answer has to be the one a made-up id gets, B's rows have to be as
they were, and nothing of A's may point at B. The last of them is sent once more
while B is suspended, which is nobody else's business. Afterwards the same request with
A's own ids has to succeed: a request that is refused whoever owns the
documents would prove nothing. Files an answer hands out are opened.
"""

from __future__ import annotations

import copy
import inspect
import io
import json
import os
import re
import uuid
import zipfile
from collections import Counter
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import asyncpg
import httpx
from erp_api.ratelimit import require_rate_limit
from erp_core.db import engine_transaction_for_job, get_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.events import HANDLER_SPEC_ATTRIBUTE, WorkerEvent
from erp_core.jobs import RetryPolicy
from erp_core.kernel.tenant_status import TENANT_ACTIVE, TENANT_SUSPENDED
from erp_core.modules.activation import plan_enable
from erp_core.modules.discovery import discover_modules, load_repo_manifests
from erp_core.modules.lifecycle import apply_enable_plan
from erp_core.storage import get_s3_client, s3_settings_from_env
from erp_core.testing import create_app, create_identity_user, delete_identity_user
from erp_worker.runner import HandlerContext, run_event_handler, run_job_handler
from fastapi import FastAPI
from pypdf import PdfReader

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
_THEIRS = "B's"
#: The audit trail and the event outbox.
_JOURNALS = ("audit.", "events.outbox")
#: A configuration plan's hashes of what was sent and what is there.
_FINGERPRINT = re.compile(r'(_fingerprint":")[0-9a-f]{64}')
#: What a signed file link adds to the file's address, new on every call.
_SIGNATURE = re.compile(r"(https?://[^\s\"?]+)\?[^\s\"]*")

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
    #: A name made anew for every request, which its answer may repeat.
    varies: str | None = None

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
class Known:
    """A hole an open ticket describes: the walk reports it until it is closed.

    ``problem`` matches the problems of the attack that are expected. When
    none is found any more, the walk fails: the exception has to go.
    """

    ticket: int
    problem: str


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
    #: For a route with a free-form body (read from the request, or a ``dict``
    #: field): where in it an id can stand, ``()`` when nowhere. The walk
    #: fails unless some attack of the route sends each, as it does for the
    #: ``uuid`` fields a route declares. ``"json.filters.value[]"``: in the
    #: JSON body, ``filters``, its ``value``, one of the list.
    holds: tuple[str, ...] | None = None
    known: Known | None = None


@dataclass(frozen=True)
class NoIds:
    """A route that takes no id, so there is nothing to swap.

    Only for a route without a path parameter and without a ``uuid`` in its
    query or body, and with ``holds`` empty; the walk checks that. It is still
    called, as company A, and the answer must show nothing of company B.
    ``prepare`` gives both companies something such a list could show.
    """

    route: str
    why: str
    prepare: Prepare | None = None
    status: frozenset[int] = SUCCESS
    done: Callable[[Any], bool] | None = None
    holds: tuple[str, ...] | None = None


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
    holds: tuple[str, ...] | None = None


@dataclass(frozen=True)
class Job:
    """A worker job or event handler that finds its record by its message.

    ``prepare`` leaves a record waiting for the job and returns what the
    message names it by. ``names`` is the key of an event's payload; empty
    for a ``@job``, which takes it as its argument.
    """

    handler: Callable[..., Awaitable[object]]
    prepare: Callable[[Company], Awaitable[str]]
    names: str = ""
    #: What the job sent out of the system, as far as ``PATCHES`` records it.
    outbox: list[Any] | None = None


@dataclass(frozen=True)
class IdlessJob:
    """A job or handler whose message names no record for it to look up."""

    handler: Callable[..., Awaitable[object]]
    why: str


@dataclass(frozen=True)
class Cleanup:
    """A ``@scheduled`` job that deletes files.

    ``leave_due`` leaves a record with a file that the job has to delete now.
    Run for A it leaves B's rows and files where they are.
    """

    handler: Callable[[HandlerContext], Awaitable[object]]
    leave_due: Callable[[Company], Awaitable[None]]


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


@dataclass(frozen=True)
class Different:
    """A setting company B has set otherwise than company A.

    Where the two agree, reading the other company's row gives the same answer.
    ``give_b`` stores B's before A has any record of its own, so that a query
    which forgets the company and takes the first row takes B's. ``read_a`` is what A is then
    answered with; it has to be ``expected``, A's own.
    """

    what: str
    give_b: Callable[[Company], Awaitable[None]]
    read_a: Callable[[Company], Awaitable[object]]
    expected: object


# -- The companies ----------------------------------------------------------------


class Company:
    """One tenant with its administrator, and the documents made in it."""

    def __init__(self, tenant_id: UUID, user_id: UUID, tag: str) -> None:
        self.tenant_id = tenant_id
        self.user_id = user_id
        #: In the names of its documents, so a leak into another company shows.
        self.tag = tag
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

    async def set_settings(self, entity: str, values: Mapping[str, Any]) -> None:
        """Change the company's settings document of one entity."""
        url = f"/api/v1/settings/{entity}"
        stored = await self.ok("GET", url)
        await self.ok("PATCH", url, json={**values, "version": stored["version"]})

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


async def make_company(
    admin: asyncpg.Connection, tag: str, modules: Sequence[str], user_id: UUID | None = None
) -> Company:
    """A new tenant with ``modules`` and what they depend on enabled.

    ``user_id`` is the administrator of another company, who then is this
    one's too.
    """
    tenant_id = uuid.uuid4()
    newcomer = user_id is None
    user_id = user_id or uuid.uuid4()
    if newcomer:
        await create_identity_user(admin, user_id, f"iso458-{user_id.hex}@test.example")
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, $2, $3)",
        tenant_id,
        f"Isolation {tag}",
        f"iso458-{tag}-{tenant_id.hex[:12]}",
    )
    if newcomer:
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

    B itself, every record B has, and what an attack was prepared with (some
    routes name a record by another column than ``id``). Their administrator
    is A's too.
    """
    theirs = _record_ids(await world.rows.read(world.b)) | world.prepared
    theirs |= {str(world.b.tenant_id)}
    return theirs - _record_ids(await world.rows.read(world.a)) - {str(world.a.user_id)}


def _difference(before: Counter[tuple[str, str]], after: Counter[tuple[str, str]]) -> str | None:
    gone = list((before - after).elements())
    new = list((after - before).elements())
    if not gone and not new:
        return None
    shown = [f"- {table} {row[:400]}" for table, row in gone[:3]]
    shown += [f"+ {table} {row[:400]}" for table, row in new[:3]]
    return "\n".join(shown)


async def drop_companies(admin: asyncpg.Connection, companies: Sequence[Company]) -> None:
    """Delete everything the companies hold, and their people."""
    tenants = [company.tenant_id for company in companies]
    users = list({company.user_id for company in companies})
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
    #: Route -> where its requests named a document.
    places: dict[str, set[str]] = field(default_factory=dict)
    #: Requests of A that only read, to be sent again.
    reads: list[Read] = field(default_factory=list)
    #: Further companies of the same administrator, dropped at the end.
    others: list[Company] = field(default_factory=list)


@dataclass(frozen=True)
class Read:
    """A request of A's that changed nothing."""

    label: str
    company: Company
    method: str
    url: str
    kwargs: Mapping[str, Any]


# -- What an answer says --------------------------------------------------------


def _unpacked(data: bytes) -> Iterator[str]:
    """The text of a file: a ZIP's entries by name, a PDF's pages."""
    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            for name in sorted(archive.namelist()):
                yield name
                yield from _unpacked(archive.read(name))
        return
    yield data.decode("utf-8", "replace")
    if data.startswith(b"%PDF"):
        try:
            yield from [page.extract_text() for page in PdfReader(io.BytesIO(data)).pages]
        except Exception:  # noqa: BLE001 - the test double writes no real PDF
            return


def _file_links(value: Any) -> Iterator[str]:
    """The addresses in an answer that point into the file storage."""
    storage = s3_settings_from_env().endpoint_url
    if storage:
        yield from (text for text in _values(value) if text.startswith(storage))


async def contents(response: httpx.Response) -> str:
    """The answer's text, with the files it is or points at."""
    texts = list(_unpacked(response.content))
    if response.content and response.headers.get("content-type", "").startswith("application/json"):
        async with httpx.AsyncClient() as client:
            for url in _file_links(response.json()):
                file = await client.get(url)
                file.raise_for_status()
                texts += _unpacked(file.content)
    return "\n".join(texts)


def _headers(response: httpx.Response) -> str:
    """The headers two equal answers share. The body is compared by itself."""
    own = ("x-request-id", "content-length")
    return _TIME.sub(
        "<time>",
        repr(sorted((name, value) for name, value in response.headers.items() if name not in own)),
    )


def places(call: Call, ids: set[str]) -> set[str]:
    """Where ``call`` names one of ``ids``, as ``holds`` writes it.

    JSON inside a string (filters, a configuration document) is looked into.
    """

    def leaves(value: Any, where: str) -> Iterator[str]:
        if isinstance(value, Mapping):
            for name, item in value.items():
                yield from leaves(item, f"{where}.{name}")
        elif isinstance(value, list | tuple):
            for item in value:
                yield from leaves(item, f"{where}[]")
        elif isinstance(value, str) and value.startswith(("{", "[")):
            yield from leaves(json.loads(value), where)
        elif any(one in str(value) for one in ids):  # "company:<id>"
            yield where

    return {
        where
        for part in ("path", "query", "json", "content")
        for where in leaves(getattr(call, part), part)
    }


def _made_up(own: str) -> str:
    """An id nothing has, shaped like ``own``."""
    if _UUID.fullmatch(own):
        return str(uuid.uuid4())
    return f"{own[: max(0, len(own) - 8)]}{uuid.uuid4().hex[:8]}"


def _plain(
    response: httpx.Response, body: str, sent: Mapping[str, str], theirs: set[str]
) -> tuple[int, str, str]:
    """Status, headers and ``body`` without what two equal answers may differ in.

    The ids of the request become their names, times and the ids of records the
    request made (never one of B's) become placeholders.
    """

    def plain(text: str) -> str:
        for name, value in sent.items():
            text = text.replace(value, f"<{name}>")
        text = _FINGERPRINT.sub(r"\1<hash>", _TIME.sub("<time>", text))
        text = _SIGNATURE.sub(r"\1", text)
        return _UUID.sub(lambda found: found[0] if found[0] in theirs else "<new>", text)

    return response.status_code, plain(_headers(response)), plain(body)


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
    keeps: frozenset[str],
    alone: bool = False,
) -> list[str]:
    """Send B's ids in the places of ``swap``: the answer must be that of made-up ids.

    ``alone`` leaves the other ids out of the query: the check of one that is
    optional can hide the missing check of another.
    """
    problems: list[str] = []
    label = f"{path} with B's {', '.join(swap)}"
    foreign = {**mine.ids, **{name: theirs.ids[name] for name in swap}}
    missing = {**mine.ids, **{name: _made_up(mine.ids[name]) for name in swap}}
    answers = []
    held = await world.rows.read(world.a)
    for ids in (missing, foreign):
        call = await build_call(mine, ids)
        if alone:
            others = {value for name, value in ids.items() if name not in swap}
            query = call.query or {}
            kept = {key: value for key, value in query.items() if str(value) not in others}
            if len(kept) == len(query):
                return problems
            call = replace(call, query=kept)
        world.sent.update(set(theirs.ids.values()) & set(ids.values()))
        method, url = _url(path, call)
        response = await world.a.send(method, url, **_request_kwargs(call))
        if response.status_code >= 500:
            problems.append(f"{label}: {response.status_code} {response.text[:300]}")
        body = await contents(response)
        leak = _leaks(world, b_only, body, [ids[name] for name in swap])
        if leak:
            problems.append(f"{label}: the answer shows {leak}")
        replaced = {name: ids[name] for name in swap}
        if call.varies is not None:
            replaced["varies"] = call.varies
        answers.append(_plain(response, body, replaced, b_only))
    if answers[0] != answers[1]:
        missing_answer, foreign_answer = (repr(answer) for answer in answers)
        problems.append(
            f"{label}: not answered like an id that does not exist:\n"
            f"{_difference_of(missing_answer, foreign_answer, ('made up', _THEIRS))}"
        )
    # Here, not only at the end: the next request may write over it.
    new = (await world.rows.read(world.a)) - held
    problems += [f"{label}: {found}" for found in _pointing_at_b(world, new, b_only, keeps)]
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
    world.places.setdefault(route, set()).update(places(call, set(mine.ids.values())))
    method, url = _url(route, call)
    held = await world.rows.read(world.a)
    response = await world.a.send(method, url, **_request_kwargs(call))
    if held == await world.rows.read(world.a):
        world.reads.append(Read(route, world.a, method, url, _request_kwargs(call)))
    if response.status_code not in status or (done and not done(response.json())):
        problems.append(
            f"{route}: A's own request answers {response.status_code} without doing the"
            f" work, so the attacks prove nothing: {response.text[:400]}"
        )
    leak = _leaks(world, b_only, await contents(response), [])
    if leak:
        problems.append(f"{route}: the answer to A's own request shows {leak}")
    return problems


@asynccontextmanager
async def suspended(world: World, company: Company) -> AsyncIterator[None]:
    """``company`` while the operator has it suspended (issue #397)."""
    status = "UPDATE core.tenant SET status = $2 WHERE id = $1"
    await world.admin.execute(status, company.tenant_id, TENANT_SUSPENDED)
    try:
        yield
    finally:
        await world.admin.execute(status, company.tenant_id, TENANT_ACTIVE)


async def run_attack(
    world: World,
    route: str,
    prepare: Prepare | None,
    status: frozenset[int],
    *,
    aliases: Sequence[str] = (),
    done: Callable[[Any], bool] | None = None,
    keeps: frozenset[str] = frozenset(),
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
            for alone in (False, True) if len(swap) < len(mine.ids) else (False,):
                problems += await _send_foreign(
                    world,
                    path,
                    mine=mine,
                    theirs=theirs,
                    swap=swap,
                    b_only=b_only,
                    keeps=keeps,
                    alone=alone,
                )
            after = await world.rows.read(world.b)
            changed = _difference(before, after)
            if changed:
                problems.append(f"{path} with B's {', '.join(swap)}: B's rows changed:\n{changed}")
                before = after

    if mine.ids:
        async with suspended(world, world.b):
            found = await _send_foreign(
                world,
                route,
                mine=mine,
                theirs=theirs,
                swap=tuple(mine.ids),
                b_only=b_only,
                keeps=keeps,
            )
        after = await world.rows.read(world.b)
        changed = _difference(before, after)
        if changed:
            found.append(f"{route}: B's rows changed:\n{changed}")
            before = after
        problems += [f"while B is suspended: {problem}" for problem in found]

    problems += await _control(world, route, mine=mine, status=status, done=done, b_only=b_only)
    changed = _difference(before, await world.rows.read(world.b))
    if changed:
        problems.append(f"{route}: A's own request changed B's rows:\n{changed}")
    return problems


def without_known(problems: list[str], known: Known | None, route: str) -> list[str]:
    """``problems`` but for the ones ``known`` expects; it must expect some."""
    if known is None:
        return problems
    rest = [problem for problem in problems if not re.search(known.problem, problem)]
    if len(rest) == len(problems):
        rest.append(
            f"{route}: #{known.ticket} no longer happens: remove this `known` from the attack"
        )
    return rest


def _pointing_at_b(
    world: World, rows: Counter[tuple[str, str]], theirs: set[str], keeps: frozenset[str]
) -> list[str]:
    """The rows of A among ``rows`` that hold something of B's.

    Only a value that is the id counts. A filter A typed, kept as text, may
    name it. The journals and the ``keeps`` tables write down what was asked, so
    an id that A sent may stand there too, but nothing else of B's: not an id A
    never had, and not B's name. An event carries what the code puts into it.
    """
    problems = []
    for table, row in rows:
        found = theirs.intersection(_values(json.loads(row)))
        if table in keeps or table.startswith(_JOURNALS):
            found -= world.sent
            if world.b.marker in row:
                problems.append(f"A's row in {table} has B's name: {row[:400]}")
        if found:
            problems.append(f"A's row in {table} names B's {sorted(found)}: {row[:400]}")
    return problems


async def held_by_a(world: World, keeps: frozenset[str] = frozenset()) -> list[str]:
    """B's ids stored in A's rows: a link across companies that was accepted."""
    rows = await world.rows.read(world.a)
    return _pointing_at_b(world, rows, await ids_of_b_only(world), keeps)


# -- Another company's records ----------------------------------------------------


async def add_records(
    company: Company,
    routes: Sequence[tuple[str, Prepare]],
    documents: Sequence[Submittable],
) -> list[str]:
    """Let ``company`` make what the attacks make, its own requests included."""
    problems = []
    for route, prepare in routes:
        try:
            made = await prepare(company)
            call = await build_call(made, made.ids)
            method, url = _url(route, call)
            await company.send(method, url, **_request_kwargs(call))
        except Exception as exc:  # noqa: BLE001 - one broken preparation hides no other
            problems.append(f"{route}: a further company could not prepare: {exc!r}")
    for document in documents:
        doc = await document.draft(company)
        for step in document.steps:
            doc = await company.act(document.entity, doc, step)
    return problems


async def _answer(read: Read) -> tuple[int, str, str]:
    """What a read answers, without what changes by itself."""
    response = await read.company.send(read.method, read.url, **read.kwargs)
    text = _SIGNATURE.sub(r"\1", _TIME.sub("<time>", await contents(response)))
    return response.status_code, _headers(response), text


def _difference_of(one: str, other: str, names: tuple[str, str] = ("was", "now")) -> str:
    """Both texts around the first character they differ in."""
    at = next((i for i, (a, b) in enumerate(zip(one, other, strict=False)) if a != b), len(one))
    return "\n".join(
        f"  {name}: {text[:40]} ...{text[max(40, at - 80) : at + 160]}"
        for name, text in zip(names, (one, other), strict=True)
    )


async def unaffected_by(
    reads: Sequence[Read], add: Callable[[], Awaitable[list[str]]]
) -> list[str]:
    """Send each read, let another company ``add`` records, send it again.

    A count or a sum over every company's records names no id: only its
    value gives it away.
    """
    before = [await _answer(read) for read in reads]
    problems = await add()
    for read, was in zip(reads, before, strict=True):
        now = await _answer(read)
        if now != was:
            problems.append(
                f"{read.label}: A's answer changed when another company added records:\n"
                f"{_difference_of(repr(was), repr(now))}"
            )
    return problems


# -- Worker jobs -------------------------------------------------------------------

#: What the worker writes about any message it handled.
_DELIVERIES = "events.handler_deliveries"


async def _run_job(job: Job, company: Company, value: str) -> tuple[str, str]:
    """One attempt of the real runner at a message of ``company`` naming ``value``."""
    handler: Any = job.handler
    pool = await get_pool()
    spec = getattr(handler, HANDLER_SPEC_ATTRIBUTE, None)
    if spec is None:
        spec = handler.__job_spec__
        outcome = await run_job_handler(
            pool,
            handler_name=spec.name,
            fn=handler,
            tenant_id=company.tenant_id,
            event_id=uuid.uuid4(),
            payload={"args": [value]},
            attempts_made=0,
            policy=spec.retry_policy,
            timeout_seconds=spec.timeout_seconds,
            transaction=spec.transaction,
        )
    else:
        outcome = await run_event_handler(
            pool,
            handler_name=f"{handler.__module__}.{handler.__qualname__}",
            fn=handler,
            event=WorkerEvent(
                event_id=uuid.uuid4(),
                tenant_id=company.tenant_id,
                event_type=spec.event_type,
                entity_key=None,
                document_id=UUID(value) if _UUID.fullmatch(value) else None,
                payload={job.names: value},
                attempts=0,
            ),
            policy=RetryPolicy(max_attempts=spec.max_attempts),
            timeout_seconds=spec.timeout_seconds,
        )
    return outcome.disposition, outcome.last_error.replace(value, "<id>")


def _work(rows: Counter[tuple[str, str]]) -> Counter[tuple[str, str]]:
    return Counter({key: count for key, count in rows.items() if key[0] != _DELIVERIES})


SUSPENDED_B = "B's id while B is suspended"


def _files_of(company: Company) -> set[str]:
    """The stored objects whose key names the company."""
    settings = s3_settings_from_env()
    pages = get_s3_client(settings).get_paginator("list_objects_v2")
    return {
        entry["Key"]
        for page in pages.paginate(Bucket=settings.bucket)
        for entry in page.get("Contents", [])
        if str(company.tenant_id) in entry["Key"]
    }


async def run_cleanup(world: World, cleanup: Cleanup) -> list[str]:
    """A cleanup run for A removes nothing of B's, though B's record is as due."""
    name = f"cleanup {cleanup.handler.__module__}.{cleanup.handler.__name__}"
    await cleanup.leave_due(world.a)
    await cleanup.leave_due(world.b)
    before_b = await world.rows.read(world.b)
    files_a, files_b = _files_of(world.a), _files_of(world.b)
    assert files_b, f"{name}: B has no file to lose"
    async with engine_transaction_for_job(tenant_id=world.a.tenant_id, pool=await get_pool()) as tx:
        await cleanup.handler(
            HandlerContext(tenant_id=world.a.tenant_id, event_id=None, connection=tx.connection)
        )
    problems: list[str] = []
    changed = _difference(before_b, await world.rows.read(world.b))
    if changed:
        problems.append(f"{name}: B's rows changed:\n{changed}")
    if gone := files_b - _files_of(world.b):
        problems.append(f"{name}: B's files are gone: {sorted(gone)}")
    if not files_a - _files_of(world.a):
        problems.append(f"{name}: it removed no file of A's: proves nothing")
    return problems


async def run_job_attack(world: World, job: Job) -> list[str]:
    """A message of A with B's record does what one with a made-up one does: nothing."""
    name = f"job {job.handler.__module__}.{job.handler.__name__}"
    mine = await job.prepare(world.a)
    theirs = await job.prepare(world.b)
    assert mine != theirs, f"{name}: the message cannot name B's record and no record of A's"
    problems: list[str] = []
    outbox = job.outbox if job.outbox is not None else []
    before_a = _work(await world.rows.read(world.a))
    before_b = await world.rows.read(world.b)
    outcomes = []
    for label, value in (
        ("a made-up id", _made_up(mine)),
        ("B's id", theirs),
        (SUSPENDED_B, theirs),
    ):
        world.sent.add(value)
        sent = len(outbox)
        if label == SUSPENDED_B:
            async with suspended(world, world.b):
                outcomes.append(await _run_job(job, world.a, value))
        else:
            outcomes.append(await _run_job(job, world.a, value))
        changed = _difference(before_b, await world.rows.read(world.b))
        if changed:
            problems.append(f"{name} with {label}: B's rows changed:\n{changed}")
        changed = _difference(before_a, _work(await world.rows.read(world.a)))
        if changed:
            problems.append(f"{name} with {label}: it did something for A:\n{changed}")
        if len(outbox) != sent:
            problems.append(f"{name} with {label}: it sent {outbox[sent:]!r:.300}")
    if len(set(outcomes)) > 1:
        problems.append(
            f"{name}: a made-up id ends {outcomes[0]}, B's {outcomes[1]},"
            f" and {outcomes[2]} while B is suspended"
        )

    # The control: the same message with A's own record does the work.
    before_b = await world.rows.read(world.b)
    outcome = await _run_job(job, world.a, mine)
    if outcome[0] != "ok" or before_a == _work(await world.rows.read(world.a)):
        problems.append(f"{name}: with A's own record it does nothing ({outcome}): proves nothing")
    if _difference(before_b, await world.rows.read(world.b)):
        problems.append(f"{name}: A's own message changed B's rows")
    return problems
