# ruff: noqa: S608 - table names come from the constants below, values are bound.
"""The access rules as a model, and documents to try them on (issue #415).

The model states the tables of ``internal/api/access.md`` in a few lines,
written from the docs and not from the engine. ``test_access_model.py`` checks
the model itself, without a database; ``test_access_table.py`` and
``test_access_sharing.py`` compare the engine with it, case by case.

One :class:`World` serves a whole test file. Its roles, rules, users and
documents cover every combination up front, so no test has to reconfigure
anything: a circumstance is a role and a user. :meth:`World.session` opens one
transaction as such a caller and gives many verdicts in it, each undone by a
savepoint; :meth:`World.each` runs several of those side by side.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from unittest.mock import patch
from uuid import UUID

import asyncpg
from erp_api import shares
from erp_api.resource.attachments import attachment_store
from erp_core import errors
from erp_core.controllers import ControllerRegistry
from erp_core.db import EngineTransaction, close_pool, engine_transaction_for
from erp_core.deps import RequestContext
from erp_core.engine import EngineHandle
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.permissions import PermissionStore
from erp_core.registries import EngineRegistries
from erp_core.services import get_service_registry
from erp_core.storage import S3Settings
from erp_core.testing import create_identity_user, delete_identity_user
from erp_core.testing.schema import create_entity_table
from fastapi import FastAPI
from pilot_fixture import ADMIN_DSN, api_request, app_for

PARTY, DOC, LINE = "t415m.Party", "t415m.Doc", "t415m.Line"

type Grant = Literal["none", "all", "own"]
type Share = Literal["no", "read", "pass", "full"]
type Rule = Literal["no", "read", "write", "both"]
#: What a role with every other right lacks: a grant on the rows, or level 0 on the document.
type Gap = Literal["nothing", "row read", "row write", "level-0 write"]
GRANTS: tuple[Grant, ...] = ("none", "all", "own")
SHARES: tuple[Share, ...] = ("no", "read", "pass", "full")
RULES: tuple[Rule, ...] = ("no", "read", "write", "both")
GAPS: tuple[Gap, ...] = ("row read", "row write", "level-0 write")
ON_OFF = (False, True)
#: Which rights the record rule narrows, and whether a User Permission applies as well.
NARROWED: tuple[tuple[Rule, bool], ...] = (
    ("no", False),
    ("no", True),
    ("read", False),
    ("write", False),
    ("both", True),
)
ADMIN = "Tenant Admin"
#: Reads documents, but holds nothing on the type of their rows.
DOCS_ONLY = "T415 documents only"
#: The other way round, which opens nothing.
ROWS_ONLY = "T415 rows only"
#: Sessions running side by side; each has documents of its own.
_SLOTS = 8


# ---------------------------------------------------------------------------
# The model
# ---------------------------------------------------------------------------
#: What a share carries besides reading.
CARRIED: dict[Share, tuple[str, ...]] = {
    "no": (),
    "read": (),
    "pass": ("share",),
    "full": ("write", "submit", "share"),
}


@dataclass(frozen=True, slots=True)
class Traits:
    """What the rules look at in one document."""

    mine: bool
    rule_ok: bool
    permitted: bool
    share: Share


@dataclass(frozen=True, slots=True)
class Caller:
    """What the rules look at in a user: their role's grants, and what narrows them."""

    read: Grant
    act: Grant
    rule: Rule = "no"
    permission: bool = False
    gap: Gap = "nothing"

    @property
    def role(self) -> str:
        lacking = "" if self.gap == "nothing" else f", no {self.gap}"
        return f"T415 {self.read}/{self.act}{lacking}, rule {self.rule}"


GUEST = Caller("none", "none")
EVERYTHING = Caller("all", "all")


def reads(doc: Traits, who: Caller) -> bool:
    """A share opens its document. A role grant opens the rest, as far as nothing narrows it."""
    if doc.share != "no":
        return True
    return (
        who.read != "none"
        and (who.read == "all" or doc.mine)
        and (who.rule not in ("read", "both") or doc.rule_ok)
        and (not who.permission or doc.permitted)
    )


def acts(doc: Traits, who: Caller, right: str) -> bool:
    """The share carries the right, or the role has it on a document the role can read."""
    if right in CARRIED[doc.share]:
        return True
    if right == "write" and who.rule in ("write", "both") and not doc.rule_ok:
        return False
    return who.act != "none" and reads(replace(doc, share="no"), who)


def holds(doc: Traits, who: Caller, right: str) -> bool:
    """:func:`acts` where an owner-only grant counts for own documents only."""
    owned = who.act != "own" or doc.mine or right in CARRIED[doc.share]
    return owned and acts(doc, who, right)


def missing(doc: Traits, who: Caller, right: str) -> tuple[str, str] | None:
    """The right and type that keep the caller from giving ``right`` away, unless a share fills it.

    A share opens every base field of the document and of its rows.
    """
    if who.gap == "row read" and doc.share == "no":
        return "read", LINE
    if who.gap in ("row write", "level-0 write") and right == "write" and doc.share != "full":
        return "write", LINE if who.gap == "row write" else DOC
    return None


def gives(doc: Traits, who: Caller, right: str) -> bool:
    """Whether the caller may share the document with ``right``."""
    held = holds(doc, who, "share") and (right == "read" or holds(doc, who, right))
    return held and missing(doc, who, right) is None


# ---------------------------------------------------------------------------
# The entities and roles
# ---------------------------------------------------------------------------
_FIELDS: dict[str, list[dict[str, Any]]] = {
    PARTY: [{"name": "title", "type": "data"}],
    DOC: [
        {"name": "tag", "type": "data"},
        {"name": "note", "type": "data"},
        {"name": "secret", "type": "data", "permlevel": 1},
        {"name": "party", "type": "link", "target": PARTY},
        {"name": "lines", "type": "table", "target": LINE},
    ],
    LINE: [
        {"name": "qty", "type": "int"},
        {"name": "cost", "type": "int", "permlevel": 1},
        {"name": "rate", "type": "int", "permlevel": 1, "default": 5},
        {"name": "memo", "type": "data", "storage": "custom"},
        {"name": "hint", "type": "data", "storage": "custom", "permlevel": 1},
    ],
}
_COLUMNS = {
    PARTY: "ADD COLUMN title text",
    DOC: "ADD COLUMN tag text, ADD COLUMN note text, ADD COLUMN secret text, ADD COLUMN party uuid",
    LINE: "ADD COLUMN qty integer, ADD COLUMN cost integer,"
    " ADD COLUMN rate integer NOT NULL DEFAULT 5",
}


async def _drop(admin: asyncpg.Connection) -> None:
    for table in ("meta.permission", "meta.field"):
        await admin.execute(f"DELETE FROM {table} WHERE entity_key LIKE 't415m.%'")
    await admin.execute("DELETE FROM meta.entity WHERE module = 't415m'")
    await admin.execute("DROP SCHEMA IF EXISTS t415m CASCADE")


async def _build(admin: asyncpg.Connection) -> None:
    await admin.execute("CREATE SCHEMA t415m")
    for entity, fields in _FIELDS.items():
        name, table = entity.partition(".")[2], entity.lower()
        child = entity == LINE
        await create_entity_table(admin, "t415m", name.lower(), parent="doc" if child else "")
        await admin.execute(f"ALTER TABLE {table} {_COLUMNS[entity]}")
        await admin.execute(
            "INSERT INTO meta.entity"
            " (key, module, table_name, label, is_child, is_submittable, definition)"
            " VALUES ($1, 't415m', $2, $3, $4, $5, $6::jsonb)",
            entity,
            table,
            name,
            child,
            entity == DOC,
            json.dumps({"entity": name, "fields": fields}),
        )
        for item in fields:
            await admin.execute(
                "INSERT INTO meta.field"
                " (entity_key, fieldname, module, fieldtype, label, storage, permlevel,"
                " default_val)"
                " VALUES ($1, $2, 't415m', $3, $2, $4, $5, $6::jsonb)",
                entity,
                item["name"],
                item["type"],
                "virtual" if item["type"] == "table" else item.get("storage", "column"),
                item.get("permlevel", 0),
                json.dumps(item["default"]) if "default" in item else None,
            )
    for entity in _FIELDS:
        await grant(admin, entity, ADMIN, "read", "write", "submit", "delete", "share")
        await grant(admin, entity, ADMIN, "read", "write", level=1)
    await grant(admin, DOC, DOCS_ONLY, "read")
    await grant(admin, LINE, ROWS_ONLY, "read")
    for who in _roles():
        await _grant_role(admin, who)


def _roles() -> list[Caller]:
    """Every role of the model: a role per record rule, so that nobody switches rules."""
    return [
        *(Caller(*parts) for parts in itertools.product(GRANTS, GRANTS, RULES)),
        *(replace(EVERYTHING, rule=rule, gap=gap) for rule, gap in itertools.product(RULES, GAPS)),
    ]


async def _grant_role(admin: asyncpg.Connection, who: Caller) -> None:
    if who.gap != "nothing":
        await grant(admin, DOC, who.role, "read", "submit", "share")
        level = 1 if who.gap == "level-0 write" else 0
        await grant(admin, DOC, who.role, "write", level=level)
        on_rows = [right for right in ("read", "write") if who.gap != f"row {right}"]
        await grant(admin, LINE, who.role, *on_rows)
        return
    changes = ("write", "submit", "cancel", "create", "delete", "share", "print")
    for entity, (how, rights) in itertools.product(
        (DOC, LINE), ((who.read, ("read",)), (who.act, changes))
    ):
        if how != "none":
            await grant(admin, entity, who.role, *rights, own=how == "own")


async def grant(
    admin: asyncpg.Connection,
    entity: str,
    role: str,
    *rights: str,
    own: bool = False,
    level: int = 0,
) -> None:
    columns = ", ".join(f"can_{right}" for right in rights)
    updates = ", ".join(f"can_{right} = TRUE" for right in rights)
    await admin.execute(
        f"INSERT INTO meta.permission (entity_key, role, permlevel, if_owner, module, {columns})"
        f" VALUES ($1, $2, $3, $4, 't415m', {', '.join('TRUE' for _ in rights)})"
        f" ON CONFLICT (module, entity_key, role, permlevel, if_owner) DO UPDATE SET {updates}",
        entity,
        role,
        level,
        own,
    )


# ---------------------------------------------------------------------------
# The tenant
# ---------------------------------------------------------------------------
class _FakeS3:
    def generate_presigned_url(self, operation: str, Params: dict[str, Any], ExpiresIn: int) -> str:
        return f"https://fake-s3.test/{operation}/{Params['Key']}?exp={ExpiresIn}"


STORE = (
    _FakeS3(),
    S3Settings(endpoint_url="https://fake-s3.test", access_key="t", secret_key="t", bucket="t"),
)

type Documents = Mapping[Traits, tuple[UUID, UUID]]


class _UndoneError(Exception):
    """Ends a session: nothing it did stays."""


@dataclass(slots=True)
class Session:
    """One caller's open transaction. What a request loads once, all verdicts here share."""

    engine: EngineHandle
    context: RequestContext

    async def answer(self, act: Awaitable[Any]) -> tuple[int, Any]:
        """Status and result (or error) of one operation, as the routes answer it; then undo it."""
        async with self.undone():
            try:
                return 200, await act
            except errors.NotFound as exc:
                return 404, exc
            except errors.PermissionDenied as exc:
                return 403, exc
            except errors.ValidationError as exc:
                return 400, exc

    @asynccontextmanager
    async def undone(self) -> AsyncIterator[None]:
        savepoint = self.engine.tx.connection.transaction()
        await savepoint.start()
        try:
            yield
        finally:
            await savepoint.rollback()

    @asynccontextmanager
    async def fresh(self) -> AsyncIterator[Session]:
        """The same caller in a new request, which sees shares added since."""
        engine = replace(self.engine, permissions=PermissionStore())
        with _serving(engine):
            yield Session(engine, self.context)


#: The engine of each open session, for the share routes, which build their own.
_ENGINES: dict[int, EngineHandle] = {}


@contextmanager
def _serving(engine: EngineHandle) -> Iterator[None]:
    key = id(engine.tx)
    outer = _ENGINES.get(key)
    _ENGINES[key] = engine
    try:
        yield
    finally:
        if outer is None:
            del _ENGINES[key]
        else:
            _ENGINES[key] = outer


@dataclass(slots=True)
class World:
    """One tenant with an admin, and users with documents of every kind."""

    admin: asyncpg.Connection
    tenant_id: UUID
    boss: UUID
    #: By (a User Permission applies, some documents are shared with them).
    users: dict[tuple[bool, bool], UUID]
    allowed_party: UUID
    other_party: UUID
    _slots: asyncio.Queue[dict[UUID, Documents]] = field(default_factory=asyncio.Queue)
    _apps: dict[tuple[str, UUID], FastAPI] = field(default_factory=dict)

    def documents(self) -> list[dict[UUID, Documents]]:
        """The sets :meth:`each` hands out. Only while none is in use."""
        assert self._slots.qsize() == _SLOTS
        sets = [self._slots.get_nowait() for _ in range(_SLOTS)]
        for one in sets:
            self._slots.put_nowait(one)
        return sets

    @property
    def user(self) -> UUID:
        """The usual user: no User Permission."""
        return self.users[False, True]

    def user_of(self, who: Caller) -> UUID:
        return self.users[who.permission, True]

    def app(self, who: Caller | str, user: UUID | None = None) -> FastAPI:
        """The API as one user, built once per role and user."""
        role = who if isinstance(who, str) else who.role
        if user is None:
            user = self.user if isinstance(who, str) else self.user_of(who)
        if (role, user) not in self._apps:
            app = app_for({"tenant_id": self.tenant_id, "user_id": user}, (role,))
            app.dependency_overrides[attachment_store] = lambda: STORE
            self._apps[role, user] = app
        return self._apps[role, user]

    async def add(self, doc: Traits, user: UUID | None = None) -> tuple[UUID, UUID]:
        """One document with one row (owned by the other side), shared as asked."""
        owner, other = user or self.user, self.boss
        document_id: UUID = await self.admin.fetchval(
            "INSERT INTO t415m.doc (tenant_id, name, tag, secret, party, owner_id)"
            " VALUES ($1, $2, $3, 'hush', $4, $5) RETURNING id",
            self.tenant_id,
            f"D-{uuid.uuid4().hex[:10]}",
            "ok" if doc.rule_ok else "off",
            self.allowed_party if doc.permitted else self.other_party,
            owner if doc.mine else other,
        )
        row_id: UUID = await self.admin.fetchval(
            "INSERT INTO t415m.line (tenant_id, parent_id, parent_field, qty, cost, owner_id)"
            " VALUES ($1, $2, 'lines', 7, 3, $3) RETURNING id",
            self.tenant_id,
            document_id,
            other if doc.mine else owner,
        )
        if doc.share != "no":
            await self.share(document_id, doc.share, owner)
        return document_id, row_id

    async def share(self, document_id: UUID, share: Share, user: UUID | None = None) -> UUID:
        carried = CARRIED[share]
        share_id: UUID = await self.admin.fetchval(
            "INSERT INTO core.doc_share (tenant_id, entity_key, document_id,"
            " shared_with_user_id, can_write, can_submit, can_share)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7) RETURNING id",
            self.tenant_id,
            DOC,
            document_id,
            user or self.user,
            *(right in carried for right in ("write", "submit", "share")),
        )
        return share_id

    async def attach(self, entity: str, target: UUID | None, *, pending: bool = False) -> UUID:
        """One stored file of a document or row, or an upload nothing claimed yet."""
        file_id: UUID = await self.admin.fetchval(
            "INSERT INTO core.attachment (tenant_id, parent_entity, parent_id, filename,"
            " content_type, size_bytes, storage_key, status, uploaded_by, attached_at)"
            " VALUES ($1, $2, $3, 'a', 'text/plain', 1, $4, $5, $6, now()) RETURNING id",
            self.tenant_id,
            entity,
            target,
            uuid.uuid4().hex,
            "pending" if pending else "attached",
            self.boss,
        )
        return file_id

    @asynccontextmanager
    async def rule(self, payload: Mapping[str, Any]) -> AsyncIterator[None]:
        """One more record rule on documents, for the length of the block."""
        rule_id = await self._add_rule(payload)
        invalidate_all_cached()
        try:
            yield
        finally:
            await self.admin.execute("DELETE FROM meta.customization WHERE id = $1", rule_id)
            invalidate_all_cached()

    @asynccontextmanager
    async def read_only(self, entity: str, *fields: str) -> AsyncIterator[None]:
        """These fields closed for everybody, for the length of the block."""
        await self._set_read_only(True, entity, fields)
        try:
            yield
        finally:
            await self._set_read_only(False, entity, fields)

    async def _set_read_only(self, value: bool, entity: str, fields: tuple[str, ...]) -> None:
        await self.admin.execute(
            "UPDATE meta.field SET read_only = $1 WHERE entity_key = $2 AND fieldname = ANY($3)",
            value,
            entity,
            list(fields),
        )
        # Like a module sync: write models are kept per metadata version.
        await self.admin.execute("UPDATE meta.metadata_version SET version = version + 1")
        invalidate_all_cached()

    async def _add_rule(self, payload: Mapping[str, Any]) -> Any:
        rule = {"entity": DOC, "filter": {"field": "tag", "op": "=", "value": "ok"}, **payload}
        return await self.admin.fetchval(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'record_rule', $3::jsonb) RETURNING id",
            self.tenant_id,
            DOC,
            json.dumps(rule),
        )

    async def furnish(self) -> None:
        """The rules, the User Permission, and a set of documents per user and slot."""
        for rule in ("read", "write", "both"):
            await self._add_rule(
                {
                    "roles": [who.role for who in _roles() if who.rule == rule],
                    "apply_to": ["read", "write"] if rule == "both" else [rule],
                }
            )
        for (limited, _), user in self.users.items():
            if limited:
                await self.admin.execute(
                    "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
                    " VALUES ($1, $2, $3, $4)",
                    self.tenant_id,
                    user,
                    PARTY,
                    self.allowed_party,
                )
        kinds = [
            Traits(mine, fits, fits, share)
            for mine, fits, share in itertools.product(ON_OFF, ON_OFF, SHARES)
        ]
        for _ in range(_SLOTS):
            self._slots.put_nowait(
                {
                    user: {doc: await self.add(doc, user) for doc in kinds}
                    for (_, shared), user in self.users.items()
                    if shared
                }
            )

    @asynccontextmanager
    async def session(self, role: str, user: UUID) -> AsyncIterator[Session]:
        """A transaction as ``user`` with ``role``, rolled back at the end."""
        registries = EngineRegistries(
            controllers=ControllerRegistry(), hooks=HookRegistry(), services=get_service_registry()
        )
        with suppress(_UndoneError):
            async with engine_transaction_for(
                user_id=str(user), tenant_id=str(self.tenant_id), principal_type="user"
            ) as tx:
                context = RequestContext(
                    user_id=str(user),
                    tenant_id=str(self.tenant_id),
                    roles=(role,),
                    platform_admin=False,
                    principal_type="user",
                    scopes=(),
                )
                engine = EngineHandle(
                    tx=tx,
                    registries=registries,
                    tenant_id=self.tenant_id,
                    user_id=user,
                    roles=(role,),
                )
                with _serving(engine):
                    yield Session(engine, context)
                raise _UndoneError

    async def each(
        self,
        callers: Iterable[Caller],
        judge: Callable[[Caller, Session, Documents], Awaitable[None]],
    ) -> None:
        """Run ``judge`` for every caller, some at a time, each on documents nobody else uses."""

        async def one(who: Caller) -> None:
            user = self.user_of(who)
            documents = await self._slots.get()
            try:
                async with self.session(who.role, user) as session:
                    await judge(who, session, documents[user])
            finally:
                self._slots.put_nowait(documents)

        async with asyncio.TaskGroup() as tasks:
            for who in callers:
                tasks.create_task(one(who))

    async def listed(self, app: FastAPI, entity: str, *ids: UUID) -> set[UUID]:
        """Which of these documents or rows the list route shows (or of all, without any)."""
        node = {"field": "id", "op": "in", "value": [str(item) for item in ids]}
        response = await api_request(
            app,
            "GET",
            f"/api/v1/resource/{entity}",
            params={"limit": "200", **({"filters": json.dumps(node)} if ids else {})},
        )
        if response.status_code == 403:
            return set()
        assert response.status_code == 200, response.text
        return {UUID(item["id"]) for item in response.json()["items"]}

    async def inspected(
        self,
        who: Caller | str,
        entity: str,
        document_id: UUID | None,
        right: str,
        user: UUID | None = None,
    ) -> dict[str, Any]:
        """The inspector's answer for a user, who gets the role in the database first."""
        if isinstance(who, str):
            role, user = who, user or self.user
        else:
            role, user = who.role, user or self.user_of(who)
        await self.admin.execute(
            "UPDATE core.user_role SET role_id ="
            " (SELECT id FROM core.role WHERE tenant_id = $1 AND name = $3)"
            " WHERE tenant_id = $1 AND user_id = $2",
            self.tenant_id,
            user,
            role,
        )
        response = await api_request(
            self.app(ADMIN, self.boss),
            "GET",
            "/api/v1/permissions/inspect",
            params={
                "user_id": str(user),
                "entity_key": entity,
                "right": right,
                **({"document_id": str(document_id)} if document_id is not None else {}),
            },
        )
        assert response.status_code == 200, response.text
        answer: dict[str, Any] = response.json()
        return answer


def _engine(
    ctx: RequestContext, tx: EngineTransaction, registries: EngineRegistries
) -> EngineHandle:
    """``shares._engine``, except that a session's requests share what they load."""
    return _ENGINES.get(id(tx)) or _BUILD_ENGINE(ctx, tx, registries)


_BUILD_ENGINE = shares._engine


@asynccontextmanager
async def open_world() -> AsyncIterator[World]:
    """The tenant for one test file; entities, users and documents go again afterwards."""
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id, boss = uuid.uuid4(), uuid.uuid4()
    users = {key: uuid.uuid4() for key in itertools.product(ON_OFF, ON_OFF)}
    await _drop(admin)
    await _build(admin)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Table 415', $2)",
        tenant_id,
        f"table415-{tenant_id.hex[:12]}",
    )
    for role in (ADMIN, ROWS_ONLY, DOCS_ONLY, *(who.role for who in _roles())):
        await admin.execute(
            "INSERT INTO core.role (tenant_id, name) VALUES ($1, $2)", tenant_id, role
        )
    members = [(boss, ADMIN), *((user, GUEST.role) for user in users.values())]
    for member, role in members:
        await create_identity_user(admin, member, f"table415-{member.hex}@test.example")
        await admin.execute(
            'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', member, tenant_id
        )
        await admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id)"
            " SELECT $1, $2, id FROM core.role WHERE tenant_id = $1 AND name = $3",
            tenant_id,
            member,
            role,
        )
    parties = [
        await admin.fetchval(
            "INSERT INTO t415m.party (tenant_id, name) VALUES ($1, $2) RETURNING id",
            tenant_id,
            name,
        )
        for name in ("allowed", "other")
    ]
    made = World(admin, tenant_id, boss, users, *parties)
    await made.furnish()
    invalidate_all_cached()
    try:
        with patch.object(shares, "_engine", _engine):
            yield made
    finally:
        for table in (
            "meta.customization",
            "core.user_permission",
            "core.doc_share",
            "core.attachment",
            "events.outbox",
            "audit.change_log",
            "core.user_role",
            "core.role",
        ):
            await admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)
        for member, _ in members:
            await admin.execute('DELETE FROM core."user" WHERE id = $1', member)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        for member, _ in members:
            await delete_identity_user(admin, member)
        await _drop(admin)
        invalidate_all_cached()
        await admin.close()
        await close_pool()
