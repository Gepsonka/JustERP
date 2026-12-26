# ruff: noqa: S608 - table names come from the constants below, values are bound.
"""The access table of ``internal/api/access.md``, every combination of it (issue #415).

What a user reaches follows from four things: the role grant (none, all
documents, own documents only), record rules, User Permissions and shares.
``_reads`` and ``_acts`` below state the rule in a few lines, written from the
docs and not from the engine; the tests build every combination and compare
documents, their rows and the permission inspector with it.
"""

from __future__ import annotations

import itertools
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from uuid import UUID

import asyncpg
import pytest
import pytest_asyncio
from erp_api.resource.attachments import attachment_store
from erp_core import errors
from erp_core.controllers import ControllerRegistry
from erp_core.db import close_pool, engine_transaction_for
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.registries import EngineRegistries
from erp_core.sdk import EngineHandle, ensure_document_right
from erp_core.services import get_service_registry
from erp_core.storage import S3Settings
from erp_core.testing import create_identity_user, delete_identity_user
from fastapi import FastAPI
from pilot_fixture import ADMIN_DSN, api_request, app_for

pytestmark = pytest.mark.db

PARTY, DOC, LINE = "t415m.Party", "t415m.Doc", "t415m.Line"

type Grant = Literal["none", "all", "own"]
type Share = Literal["no", "read", "pass", "full"]
type Rule = Literal["no", "read", "write", "both"]
#: What a role with every other right lacks: a grant on the rows, or level 0 on the document.
type Gap = Literal["nothing", "row read", "row write", "level-0 write"]
GRANTS: tuple[Grant, ...] = ("none", "all", "own")
SHARES: tuple[Share, ...] = ("no", "read", "full")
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
        {"name": "memo", "type": "data", "storage": "custom"},
        {"name": "hint", "type": "data", "storage": "custom", "permlevel": 1},
    ],
}
_COLUMNS = {
    PARTY: "ADD COLUMN title text",
    DOC: "ADD COLUMN tag text, ADD COLUMN note text, ADD COLUMN secret text, ADD COLUMN party uuid",
    LINE: "ADD COLUMN qty integer, ADD COLUMN cost integer",
}


#: What a share carries besides reading.
_CARRIED: dict[Share, tuple[str, ...]] = {
    "no": (),
    "read": (),
    "pass": ("share",),
    "full": ("write", "submit", "share"),
}


def _role(read: Grant, act: Grant) -> str:
    return f"T415 {read}/{act}"


def _lacking(gap: Gap) -> str:
    return _role("all", "all") if gap == "nothing" else f"T415 without {gap}"


def _missing(gap: Gap, share: Share, right: str) -> str | None:
    """What keeps a role with this gap from giving ``right`` away, unless a share fills it.

    A share opens every base field of the document and of its rows.
    """
    if gap == "row read" and share == "no":
        return f"read access to {LINE}"
    if gap in ("row write", "level-0 write") and right == "write" and share != "full":
        return f"write access to {LINE if gap == 'row write' else DOC}"
    return None


@dataclass(frozen=True, slots=True)
class Traits:
    """What the rules look at in one document."""

    mine: bool
    rule_ok: bool
    permitted: bool
    share: Share


def _reads(doc: Traits, *, grant: Grant, rule: bool, permission: bool) -> bool:
    """A share opens its document. A role grant opens the rest, as far as nothing narrows it."""
    if doc.share != "no":
        return True
    return (
        grant != "none"
        and (grant == "all" or doc.mine)
        and (not rule or doc.rule_ok)
        and (not permission or doc.permitted)
    )


def _acts(
    doc: Traits, *, read: Grant, act: Grant, rule: Rule, permission: bool, right: str
) -> bool:
    """The share carries the right, or the role has it on a document the role can read."""
    if right in _CARRIED[doc.share]:
        return True
    if right == "write" and rule in ("write", "both") and not doc.rule_ok:
        return False
    alone = replace(doc, share="no")
    return act != "none" and _reads(
        alone, grant=read, rule=rule in ("read", "both"), permission=permission
    )


def _holds(doc: Traits, *, act: Grant, right: str, **circumstances: Any) -> bool:
    """``_acts`` where an owner-only grant counts for own documents only."""
    owned = act != "own" or doc.mine or right in _CARRIED[doc.share]
    return owned and _acts(doc, act=act, right=right, **circumstances)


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
        await admin.execute("SELECT core.create_entity_table('t415m', $1, $2)", name.lower(), child)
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
                " (entity_key, fieldname, module, fieldtype, label, storage, permlevel)"
                " VALUES ($1, $2, 't415m', $3, $2, $4, $5)",
                entity,
                item["name"],
                item["type"],
                "virtual" if item["type"] == "table" else item.get("storage", "column"),
                item.get("permlevel", 0),
            )
    for entity in _FIELDS:
        await _grant(admin, entity, ADMIN, "read", "write", "submit", "delete", "share")
        await _grant(admin, entity, ADMIN, "read", "write", level=1)
    await _grant(admin, DOC, DOCS_ONLY, "read")
    await _grant(admin, LINE, ROWS_ONLY, "read")
    for gap in ("row read", "row write", "level-0 write"):
        await _grant(admin, DOC, _lacking(gap), "read", "submit", "share")
        await _grant(admin, DOC, _lacking(gap), "write", level=1 if gap == "level-0 write" else 0)
        row_rights = [right for right in ("read", "write") if gap != f"row {right}"]
        await _grant(admin, LINE, _lacking(gap), *row_rights)
    for read, act in itertools.product(GRANTS, GRANTS):
        role = _role(read, act)
        for entity in (DOC, LINE):
            changes = ("write", "submit", "delete", "share", "print")
            for grant, rights in ((read, ("read",)), (act, changes)):
                if grant != "none":
                    await _grant(admin, entity, role, *rights, own=grant == "own")


async def _grant(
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


class _FakeS3:
    def generate_presigned_url(self, operation: str, Params: dict[str, Any], ExpiresIn: int) -> str:
        return f"https://fake-s3.test/{operation}/{Params['Key']}?exp={ExpiresIn}"


@dataclass(slots=True)
class World:
    """One tenant, an admin, the user under test and somebody else who owns documents."""

    admin: asyncpg.Connection
    tenant_id: UUID
    boss: UUID
    user: UUID
    allowed_party: UUID
    other_party: UUID
    apps: dict[tuple[str, UUID], FastAPI] = field(default_factory=dict)

    def app(self, role: str, user: UUID | None = None) -> FastAPI:
        """The API as one user, built once: it is asked several hundred times."""
        key = (role, user or self.user)
        if key in self.apps:
            return self.apps[key]
        app = app_for({"tenant_id": self.tenant_id, "user_id": key[1]}, (role,))
        settings = S3Settings(
            endpoint_url="https://fake-s3.test", access_key="t", secret_key="t", bucket="t"
        )
        app.dependency_overrides[attachment_store] = lambda: (_FakeS3(), settings)
        self.apps[key] = app
        return app

    async def add(self, doc: Traits) -> tuple[UUID, UUID]:
        """One document with one row (owned by the other side), shared as asked."""
        document_id: UUID = await self.admin.fetchval(
            "INSERT INTO t415m.doc (tenant_id, name, tag, secret, party, owner_id)"
            " VALUES ($1, $2, $3, 'hush', $4, $5) RETURNING id",
            self.tenant_id,
            f"D-{uuid.uuid4().hex[:10]}",
            "ok" if doc.rule_ok else "off",
            self.allowed_party if doc.permitted else self.other_party,
            self.user if doc.mine else self.boss,
        )
        row_id: UUID = await self.admin.fetchval(
            "INSERT INTO t415m.line (tenant_id, parent_id, parent_field, qty, cost, owner_id)"
            " VALUES ($1, $2, 'lines', 7, 3, $3) RETURNING id",
            self.tenant_id,
            document_id,
            self.boss if doc.mine else self.user,
        )
        if doc.share != "no":
            await self.share(document_id, doc.share)
        return document_id, row_id

    async def share(self, document_id: UUID, share: Share) -> None:
        carried = _CARRIED[share]
        await self.admin.execute(
            "INSERT INTO core.doc_share (tenant_id, entity_key, document_id,"
            " shared_with_user_id, can_write, can_submit, can_share)"
            " VALUES ($1, $2, $3, $4, $5, $6, $7)",
            self.tenant_id,
            DOC,
            document_id,
            self.user,
            *(right in carried for right in ("write", "submit", "share")),
        )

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

    async def configure(
        self,
        *,
        rule: Rule,
        permission: bool,
        role: str | None = None,
    ) -> None:
        """Switch the record rule and the User Permission; store ``role`` for the inspector."""
        await self.admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1", self.tenant_id
        )
        await self.admin.execute(
            "DELETE FROM core.user_permission WHERE tenant_id = $1", self.tenant_id
        )
        if rule != "no":
            # No roles: it applies to everybody, users without a grant included.
            await self.admin.execute(
                "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
                " VALUES ($1, $2, 'record_rule', $3::jsonb)",
                self.tenant_id,
                DOC,
                json.dumps(
                    {
                        "entity": DOC,
                        "roles": [],
                        "apply_to": ["read", "write"] if rule == "both" else [rule],
                        "filter": {"field": "tag", "op": "=", "value": "ok"},
                    }
                ),
            )
        if permission:
            await self.admin.execute(
                "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
                " VALUES ($1, $2, $3, $4)",
                self.tenant_id,
                self.user,
                PARTY,
                self.allowed_party,
            )
        if role is not None:
            await self.admin.execute(
                "UPDATE core.user_role SET role_id ="
                " (SELECT id FROM core.role WHERE tenant_id = $1 AND name = $3)"
                " WHERE tenant_id = $1 AND user_id = $2",
                self.tenant_id,
                self.user,
                role,
            )
        invalidate_all_cached()

    async def listed(self, role: str, entity: str) -> set[UUID]:
        response = await api_request(
            self.app(role), "GET", f"/api/v1/resource/{entity}", params={"limit": "200"}
        )
        if response.status_code == 403:
            return set()
        assert response.status_code == 200, response.text
        return {UUID(item["id"]) for item in response.json()["items"]}

    async def inspected(self, entity: str, document_id: UUID | None, right: str) -> bool:
        """The inspector's verdict on the user's stored role."""
        response = await api_request(
            self.app(ADMIN, self.boss),
            "GET",
            "/api/v1/permissions/inspect",
            params={
                "user_id": str(self.user),
                "entity_key": entity,
                "right": right,
                **({"document_id": str(document_id)} if document_id is not None else {}),
            },
        )
        assert response.status_code == 200, response.text
        return bool(response.json()["allowed"])


@pytest_asyncio.fixture
async def world() -> AsyncIterator[World]:
    admin = await asyncpg.connect(ADMIN_DSN)
    tenant_id, boss, user = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    await _drop(admin)
    await _build(admin)
    await admin.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Table 415', $2)",
        tenant_id,
        f"table415-{tenant_id.hex[:12]}",
    )
    roles = [
        ADMIN,
        ROWS_ONLY,
        *(_role(read, act) for read, act in itertools.product(GRANTS, GRANTS)),
    ]
    for role in roles:
        await admin.execute(
            "INSERT INTO core.role (tenant_id, name) VALUES ($1, $2)", tenant_id, role
        )
    for member, role in ((boss, ADMIN), (user, _role("none", "none"))):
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
    invalidate_all_cached()
    try:
        yield World(admin, tenant_id, boss, user, *parties)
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
        for member in (boss, user):
            await admin.execute('DELETE FROM core."user" WHERE id = $1', member)
        await admin.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        for member in (boss, user):
            await delete_identity_user(admin, member)
        await _drop(admin)
        invalidate_all_cached()
        await admin.close()
        await close_pool()


@pytest.mark.parametrize("grant", GRANTS)
async def test_reading_documents_and_their_rows(world: World, grant: Grant) -> None:
    """Every kind of document under every combination, shares present and absent."""
    made: dict[Traits, tuple[UUID, UUID]] = {}
    wrong: list[str] = []
    first_no_share: tuple[Share, ...] = ("no", "read")
    for share in first_no_share:  # Without any share, then with some: none may hide a document.
        for mine, rule_ok, permitted in itertools.product(ON_OFF, ON_OFF, ON_OFF):
            doc = Traits(mine, rule_ok, permitted, share)
            made[doc] = await world.add(doc)
        for rule, permission in itertools.product(ON_OFF, ON_OFF):
            await world.configure(rule="both" if rule else "no", permission=permission)
            documents = await world.listed(_role(grant, "none"), DOC)
            rows = await world.listed(_role(grant, "none"), LINE)
            for doc, (document_id, row_id) in made.items():
                expected = _reads(doc, grant=grant, rule=rule, permission=permission)
                for what, seen in (("document", document_id in documents), ("row", row_id in rows)):
                    if seen != expected:
                        wrong.append(f"{what} {doc} rule={rule} permission={permission}: {seen}")
    assert not wrong, "\n".join(wrong)


_ACTIONS = ("write", "submit", "delete")


async def _run(world: World, app: FastAPI, right: str, document_id: UUID) -> int:
    path = f"/api/v1/resource/{DOC}/{document_id}"
    if right == "write":
        done = await api_request(app, "PATCH", path, json={"version": 1, "note": "changed"})
    elif right == "submit":
        done = await api_request(app, "POST", f"{path}/actions/submit", json={"version": 1})
    else:
        done = await api_request(app, "DELETE", path, json={"version": 1})
    assert done.status_code in (200, 204, 403, 404), done.text
    return done.status_code


@pytest.mark.parametrize("right", _ACTIONS)
@pytest.mark.parametrize("read", GRANTS)
async def test_changing_a_document(world: World, read: Grant, right: str) -> None:
    """Edit, submit and delete, and what the inspector says about them beforehand."""
    wrong: list[str] = []
    acts: tuple[Grant, ...] = ("none", "all")
    for act, (rule, permission) in itertools.product(acts, NARROWED):
        role = _role(read, act)
        await world.configure(rule=rule, permission=permission, role=role)
        app = world.app(role)
        for mine, fits, share in itertools.product(ON_OFF, ON_OFF, SHARES):
            doc = Traits(mine, fits, fits, share)
            document_id, _ = await world.add(doc)
            expected = _acts(doc, read=read, act=act, rule=rule, permission=permission, right=right)
            said = await world.inspected(DOC, document_id, right)
            status = await _run(world, app, right, document_id)
            case = f"{doc} act={act} rule={rule} permission={permission}"
            if (status in (200, 204)) != expected:
                wrong.append(f"{case}: answered {status}")
            if said != expected:
                wrong.append(f"{case}: the inspector said {said}")
            visible = _reads(doc, grant=read, rule=rule in ("read", "both"), permission=permission)
            if status == 404 and visible:
                wrong.append(f"{case}: 404 for a visible document")
    assert not wrong, "\n".join(wrong)


@pytest.mark.parametrize("act", GRANTS)
@pytest.mark.parametrize("read", GRANTS)
async def test_files_of_a_document_and_of_its_row(world: World, read: Grant, act: Grant) -> None:
    """Uploads need a visible document that may be written, owner-only grants included."""
    wrong: list[str] = []
    role = _role(read, act)
    body = {"filename": "x.txt", "size": 1, "content_type": "text/plain"}
    for rule, permission in NARROWED:
        await world.configure(rule=rule, permission=permission, role=role)
        app = world.app(role)
        for mine, fits, share in itertools.product(ON_OFF, ON_OFF, SHARES):
            doc = Traits(mine, fits, fits, share)
            visible = _reads(doc, grant=read, rule=rule in ("read", "both"), permission=permission)
            expected = _holds(
                doc, read=read, act=act, rule=rule, permission=permission, right="write"
            )
            for entity, target in zip((DOC, LINE), await world.add(doc), strict=True):
                said = await world.inspected(entity, target, "write")
                response = await api_request(
                    app,
                    "POST",
                    f"/api/v1/resource/{entity}/{target}/attachments/uploads",
                    json=body,
                )
                status = response.status_code
                assert status in (201, 403, 404), response.text
                if {said, status == 201} != {expected} or (status == 404 and visible):
                    wrong.append(
                        f"{entity} {doc} rule={rule} permission={permission}:"
                        f" {status}, inspector {said}"
                    )
    assert not wrong, "\n".join(wrong)


async def test_removing_files_asks_the_same(world: World) -> None:
    """A read rule hides the document, so its files are out of reach as well."""
    role = _role("all", "all")
    await world.configure(rule="read", permission=False, role=role)
    cases: tuple[tuple[bool, Share, int], ...] = (
        (True, "no", 204),
        (False, "no", 404),
        (False, "read", 403),
        (False, "full", 204),
    )
    for rule_ok, share, expected in cases:
        doc = Traits(mine=False, rule_ok=rule_ok, permitted=True, share=share)
        for entity, target in zip((DOC, LINE), await world.add(doc), strict=True):
            file_id = await world.attach(entity, target)
            answer = await api_request(
                world.app(role), "DELETE", f"/api/v1/resource/{entity}/attachments/{file_id}"
            )
            assert answer.status_code == expected, (entity, doc, answer.text)


_FILE_ROUTES = (("GET", ""), ("DELETE", ""), ("POST", "/finalize"))


async def test_ids_of_hidden_files_and_shares_answer_like_unknown_ids(world: World) -> None:
    """Whatever the role may do with other documents, for documents and rows alike."""
    await world.configure(rule="read", permission=False)
    hidden, row = await world.add(Traits(mine=False, rule_ok=False, permitted=True, share="no"))

    async def answer(app: FastAPI, method: str, path: str, wanted: UUID) -> tuple[int, str]:
        body: dict[str, Any] = {"json": {}} if method == "POST" else {}
        response = await api_request(app, method, path.format(id=wanted), **body)
        return response.status_code, response.text.replace(str(wanted), "ID")

    share_id = await world.admin.fetchval(
        "INSERT INTO core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
        " VALUES ($1, $2, $3, $4) RETURNING id",
        world.tenant_id,
        DOC,
        hidden,
        world.boss,
    )
    asked = [("DELETE", "/api/v1/shares/{id}", share_id)]
    for (entity, target), (method, suffix) in itertools.product(
        ((DOC, hidden), (LINE, row), (DOC, None)), _FILE_ROUTES
    ):
        if target is None and method != "POST":
            continue  # An upload nothing claimed yet can only be finalized.
        file_id = await world.attach(entity, target, pending=method == "POST")
        path = f"/api/v1/resource/{entity}/attachments/{{id}}{suffix}"
        asked.append((method, path, file_id))
    for role in (_role("all", "all"), _role("all", "none"), _role("none", "none")):
        app = world.app(role)
        for method, path, existing in asked:
            if role == _role("all", "all") and existing == asked[-1][2]:
                continue  # They may add documents, so the unclaimed upload is theirs to use.
            found = await answer(app, method, path, existing)
            unknown = await answer(app, method, path, uuid.uuid4())
            assert found == unknown, (role, method, path)
            assert found[0] == 404


async def _reach(world: World, app: FastAPI, document_id: UUID, row_id: UUID) -> set[str]:
    """Every field and row the user can read or write there, found out by trying."""
    path = f"/api/v1/resource/{DOC}/{document_id}"
    found: set[str] = set()

    async def save(what: str, **changes: Any) -> None:
        version = await world.admin.fetchval(
            "SELECT version FROM t415m.doc WHERE id = $1", document_id
        )
        saved = await api_request(app, "PATCH", path, json={"version": version, **changes})
        assert saved.status_code in (200, 400, 403), saved.text
        if saved.status_code == 200:
            found.add(f"write {what}")

    shown = await api_request(app, "GET", path)
    assert shown.status_code == 200, shown.text
    document = shown.json()
    found |= {f"read {name}" for name in document}
    lines = [document.get("lines", []), []]
    alone = await api_request(app, "GET", f"/api/v1/resource/{LINE}/{row_id}")
    if alone.status_code == 200:
        lines[1].append(alone.json())
    for line in itertools.chain(*lines):
        found |= {f"read lines.{name}" for name in line}
    for name in ("note", "secret"):
        await save(name, **{name: "new"})
    same = {"id": str(row_id)}
    for name, value in (("qty", 1), ("cost", 1)):
        await save(f"lines.{name}", lines=[{**same, name: value}])
    await save("more lines", lines=[same, {}])
    await save("no lines", lines=[])
    uploaded = await api_request(
        app,
        "POST",
        f"{path}/attachments/uploads",
        json={"filename": "x.txt", "size": 1, "content_type": "text/plain"},
    )
    if uploaded.status_code == 201:
        found.add("write files")
    return found


@pytest.mark.parametrize(
    ("doc_read_level", "doc_write"),
    [(0, "none"), (0, "all"), (0, "own"), (0, "level 1"), (1, "all")],
)
async def test_no_share_opens_more_than_the_sharer_had(
    world: World, doc_read_level: int, doc_write: str
) -> None:
    """Before and after, for uneven grants on document and rows.

    Each kind of share is first put into the database, to see whether it opens
    anything to its own sharer. The API must refuse exactly the ones that do.
    """
    wrong: list[str] = []
    refused = 0
    grants = list(itertools.product((None, 0), (None, 0, 1)))
    for number, (row_read, row_write) in enumerate(grants):
        role = f"T415 uneven {number}"
        await _grant(world.admin, DOC, role, "share")
        await _grant(world.admin, DOC, role, "read", level=doc_read_level)
        if doc_write != "none":
            level = 1 if doc_write == "level 1" else 0
            await _grant(world.admin, DOC, role, "write", own=doc_write == "own", level=level)
        for right, row_level in (("read", row_read), ("write", row_write)):
            if row_level is not None:
                await _grant(world.admin, LINE, role, right, level=row_level)
    await world.configure(rule="write", permission=False)
    first_no_share: tuple[Share, ...] = ("no", "read")
    for number, (row_read, row_write) in enumerate(grants):
        app = world.app(f"T415 uneven {number}")
        for (mine, rule_ok), had in itertools.product(
            ((True, True), (True, False), (False, True)), first_no_share
        ):
            doc = Traits(mine, rule_ok, True, had)
            before = await _reach(world, app, *await world.add(doc))
            for can_write in ON_OFF:
                document_id, row_id = await world.add(doc)
                given = await api_request(
                    app,
                    "POST",
                    "/api/v1/shares",
                    json={
                        "entity_key": DOC,
                        "document_id": str(document_id),
                        "can_write": can_write,
                    },
                )
                assert given.status_code in (201, 403), given.text
                if given.status_code == 403:
                    refused += 1
                    await world.admin.execute(
                        "INSERT INTO core.doc_share (tenant_id, entity_key, document_id, can_write)"
                        " VALUES ($1, $2, $3, $4)",
                        world.tenant_id,
                        DOC,
                        document_id,
                        can_write,
                    )
                opened = await _reach(world, app, document_id, row_id) - before
                if (given.status_code == 403) != bool(opened):
                    wrong.append(
                        f"{doc} rows read={row_read} write={row_write} can_write={can_write}:"
                        f" {given.text}, would open {sorted(opened)}"
                    )
    assert not wrong, "\n".join(wrong)
    assert refused


@pytest.mark.parametrize(
    ("read", "act", "gap"),
    [
        *((read, act, "nothing") for read, act in itertools.product(GRANTS, GRANTS)),
        ("all", "all", "row read"),
        ("all", "all", "row write"),
        ("all", "all", "level-0 write"),
    ],
)
async def test_passing_a_document_on(world: World, read: Grant, act: Grant, gap: Gap) -> None:
    """Shares are listed, added and revoked with ``share`` on it; no right grows on the way."""
    wrong: list[str] = []
    role = _role(read, act) if gap == "nothing" else _lacking(gap)
    app = world.app(role)
    all_shares: tuple[Share, ...] = ("no", "read", "pass", "full")
    for (rule, permission), mine, fits, share in itertools.product(
        NARROWED, ON_OFF, ON_OFF, all_shares
    ):
        if (mine, fits) == (False, False) and share == "no":
            await world.configure(rule=rule, permission=permission)
        doc = Traits(mine, fits, fits, share)
        document_id, _ = await world.add(doc)
        visible = _reads(doc, grant=read, rule=rule in ("read", "both"), permission=permission)
        held = {
            right: _holds(doc, read=read, act=act, rule=rule, permission=permission, right=right)
            for right in ("write", "submit", "share")
        }
        named = {"entity_key": DOC, "document_id": str(document_id)}
        case = f"{doc} rule={rule} permission={permission}"
        listed = await api_request(app, "GET", "/api/v1/shares", params=named)
        if (listed.status_code == 200) != held["share"]:
            wrong.append(f"{case}: listing answered {listed.status_code}")
        if listed.status_code == 404 and visible:
            wrong.append(f"{case}: 404 for a visible document")
        for right in ("read", "write", "submit", "share"):
            flags = {} if right == "read" else {f"can_{right}": True}
            given = await api_request(
                app,
                "POST",
                "/api/v1/shares",
                json={**named, "shared_with_user_id": str(world.boss), **flags},
            )
            lacks = _missing(gap, share, right)
            may = held["share"] and held.get(right, True) and lacks is None
            if (given.status_code == 201) != may:
                wrong.append(f"{case}: giving {right} answered {given.status_code}")
            if held["share"] and held.get(right, True) and lacks is not None:
                assert given.json()["detail"] == f"You do not have {lacks}."
            await world.admin.execute(
                "DELETE FROM core.doc_share WHERE document_id = $1 AND shared_with_user_id = $2",
                document_id,
                world.boss,
            )
        share_id = await world.admin.fetchval(
            "INSERT INTO core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
            " VALUES ($1, $2, $3, $4) RETURNING id",
            world.tenant_id,
            DOC,
            document_id,
            world.boss,
        )
        revoked = await api_request(app, "DELETE", f"/api/v1/shares/{share_id}")
        if (revoked.status_code == 204) != held["share"]:
            wrong.append(f"{case}: revoking answered {revoked.status_code}")
        if revoked.status_code == 404:
            # The answer to a share that does not exist, naming nothing hidden.
            assert revoked.json()["detail"] == f"Unknown share {share_id}"
    assert not wrong, "\n".join(wrong)


async def test_a_write_share_covers_the_rows(world: World) -> None:
    """Their base fields can be edited, added to and removed; higher levels stay out of reach."""
    document_id, row_id = await world.add(
        Traits(mine=False, rule_ok=True, permitted=True, share="full")
    )
    app = world.app(_role("none", "none"))
    path = f"/api/v1/resource/{DOC}/{document_id}"

    async def save(**changes: Any) -> Any:
        current = (await api_request(app, "GET", path)).json()
        return await api_request(
            app, "PATCH", path, json={"version": current["version"], **changes}
        )

    lines = (await api_request(app, "GET", path)).json()["lines"]
    same = await save(lines=lines)
    assert same.status_code == 200, same.text
    edited = await save(lines=[{**lines[0], "qty": 8}, {"qty": 1}])
    assert edited.status_code == 200, edited.text
    assert [line["qty"] for line in edited.json()["lines"]] == [8, 1]
    refused = await save(lines=[{**lines[0], "cost": 1}])
    assert refused.status_code == 400, refused.text
    cost = await world.admin.fetchval("SELECT cost FROM t415m.line WHERE id = $1", row_id)
    assert cost == 3


@pytest.mark.parametrize("level_1", ON_OFF)
async def test_rows_change_only_with_write_on_their_type(world: World, level_1: bool) -> None:
    """Without it at level 0 they can be sent back as they are; not removed, added or moved."""
    if level_1:
        await _grant(world.admin, LINE, _lacking("row write"), "write", level=1)
        invalidate_all_cached()
    document_id, row_id = await world.add(
        Traits(mine=True, rule_ok=True, permitted=True, share="no")
    )
    second = await world.admin.fetchval(
        "INSERT INTO t415m.line (tenant_id, parent_id, parent_field, idx, qty)"
        " VALUES ($1, $2, 'lines', 1, 8) RETURNING id",
        world.tenant_id,
        document_id,
    )
    rows = [{"id": str(row_id)}, {"id": str(second)}]
    app = world.app(_lacking("row write"))
    path = f"/api/v1/resource/{DOC}/{document_id}"
    for lines in ([], rows[:1], [*rows, {}], rows[::-1]):
        refused = await api_request(app, "PATCH", path, json={"version": 1, "lines": lines})
        assert refused.status_code == 400, (lines, refused.text)
        assert refused.json()["errors"][0]["field"] == "lines"
    kept = await api_request(app, "PATCH", path, json={"version": 1, "note": "new", "lines": rows})
    assert kept.status_code == 200, kept.text
    assert [line["id"] for line in kept.json()["lines"]] == [row["id"] for row in rows]


@pytest.mark.parametrize("share", ["no", "full"])
async def test_saving_a_row_keeps_the_custom_values_not_sent(world: World, share: Share) -> None:
    """Those the user cannot see among them."""
    document_id, row_id = await world.add(
        Traits(mine=False, rule_ok=True, permitted=True, share=share)
    )
    await world.admin.execute(
        "UPDATE t415m.line SET custom = $2::jsonb WHERE id = $1",
        row_id,
        json.dumps({"memo": "old", "hint": "hush"}),
    )
    app = world.app(_role("all", "all") if share == "no" else _role("none", "none"))
    for version, change, memo in ((1, {"qty": 9}, "old"), (2, {"memo": "new"}, "new")):
        saved = await api_request(
            app,
            "PATCH",
            f"/api/v1/resource/{DOC}/{document_id}",
            json={"version": version, "lines": [{"id": str(row_id), **change}]},
        )
        assert saved.status_code == 200, saved.text
        stored = await world.admin.fetchval("SELECT custom FROM t415m.line WHERE id = $1", row_id)
        assert json.loads(stored) == {"memo": memo, "hint": "hush"}


async def test_deleting_a_cancelled_document_shows_only_readable_fields(world: World) -> None:
    role = _role("all", "all")
    document_id, _ = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="no"))
    await world.admin.execute("UPDATE t415m.doc SET docstatus = 2 WHERE id = $1", document_id)
    gone = await api_request(
        world.app(role), "DELETE", f"/api/v1/resource/{DOC}/{document_id}", json={"version": 1}
    )
    assert gone.status_code == 200, gone.text
    assert gone.json()["deleted_at"]
    assert gone.json()["tag"] == "ok"
    assert "secret" not in gone.json()


async def test_a_record_rule_for_write_alone_limits_edits(world: World) -> None:
    """The document stays readable; changing it is refused, by the inspector as well."""
    role = _role("all", "all")
    await world.configure(rule="write", permission=False, role=role)
    fits, _ = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="no"))
    off, _ = await world.add(Traits(mine=False, rule_ok=False, permitted=True, share="no"))
    assert await world.listed(role, DOC) == {fits, off}
    assert await world.inspected(DOC, fits, "write")
    assert not await world.inspected(DOC, off, "write")
    app = world.app(role)
    assert await _run(world, app, "write", fits) == 200
    assert await _run(world, app, "write", off) == 403


async def test_the_inspector_names_what_decides(world: World) -> None:
    """The layers explain a narrowed role and the share that opens the document anyway."""
    role = _role("all", "all")
    await world.configure(rule="no", permission=True, role=role)
    hidden, _ = await world.add(Traits(mine=False, rule_ok=True, permitted=False, share="no"))
    shared, row = await world.add(Traits(mine=False, rule_ok=True, permitted=False, share="read"))
    free, _ = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="no"))

    async def effects(
        document_id: UUID, right: str, entity: str = DOC
    ) -> tuple[bool, dict[str, str]]:
        response = await api_request(
            world.app(ADMIN, world.boss),
            "GET",
            "/api/v1/permissions/inspect",
            params={
                "user_id": str(world.user),
                "entity_key": entity,
                "right": right,
                "document_id": str(document_id),
            },
        )
        body = response.json()
        return body["allowed"], {item["layer"]: item["effect"] for item in body["layers"]}

    allowed, layers = await effects(hidden, "submit")
    assert not allowed
    assert (layers["user_permissions"], layers["document_visibility"]) == ("deny", "deny")
    allowed, layers = await effects(shared, "read")
    assert allowed
    assert (layers["shares"], layers["document_visibility"]) == ("allow", "allow")
    # Visible through the share, but the share carries no submit.
    allowed, layers = await effects(shared, "submit")
    assert not allowed
    assert (layers["shares"], layers["user_permissions"]) == ("neutral", "deny")
    # Printing shows what is read already: the right on the type is enough.
    allowed, layers = await effects(shared, "print")
    assert allowed
    # A row is explained by the share of its document.
    await world.configure(rule="no", permission=True, role=_role("none", "none"))
    allowed, layers = await effects(row, "read", LINE)
    assert allowed
    assert (layers["role_rights"], layers["shares"], layers["permlevel"]) == (
        "deny",
        "allow",
        "allow",
    )
    await world.configure(rule="no", permission=True, role=role)
    allowed, layers = await effects(free, "submit")
    assert allowed
    assert layers["user_permissions"] == "neutral"


async def test_a_share_shows_what_the_basic_read_right_shows(world: World) -> None:
    """Permission level 0 of the document and its rows, in every view; nothing above it."""
    reader, guest = _role("all", "none"), _role("none", "none")
    shared, row = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="no"))
    row_audit = {"parent_id": str(shared), "qty": 7, "cost": 3}
    for table, target, diff in (
        ("t415m.doc", shared, {"tag": "ok", "secret": "hush"}),
        ("t415m.line", row, row_audit),
    ):
        await world.admin.execute(
            "INSERT INTO audit.change_log (tenant_id, entity, document_id, action, diff, actor)"
            " VALUES ($1, $2, $3, 'insert', $4::jsonb, $5)",
            world.tenant_id,
            table,
            target,
            json.dumps(diff),
            world.boss,
        )
    paths = (
        f"{DOC}/{shared}",
        f"{LINE}/{row}",
        f"{DOC}?limit=5",
        f"{LINE}?limit=5",
        f"{LINE}?limit=5&fields=qty,cost",
        f"{DOC}/{shared}/timeline",
        f"{LINE}/{row}/timeline",
    )

    async def views(role: str) -> list[Any]:
        found = []
        for path in paths:
            response = await api_request(world.app(role), "GET", f"/api/v1/resource/{path}")
            assert response.status_code == 200, (path, response.text)
            found.append(response.json())
        return found

    by_role = await views(reader)
    await world.share(shared, "read")
    by_share = await views(guest)
    assert by_share == by_role
    assert by_share[0]["lines"][0]["qty"] == 7
    text = json.dumps(by_share)
    assert "hush" not in text
    assert '"cost"' not in text


async def test_rows_need_a_grant_on_their_own_type_or_a_share(world: World) -> None:
    """Without one, a share of one document opens its rows and not those of all the others."""
    _, other_row = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="no"))
    assert await world.listed(DOCS_ONLY, LINE) == set()
    _, row = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="read"))
    assert await world.listed(DOCS_ONLY, LINE) == {row}
    assert other_row != row
    # Nor is a grant on the rows alone worth anything, also in the inspector's words.
    await world.configure(rule="no", permission=False, role=ROWS_ONLY)
    assert await world.listed(ROWS_ONLY, LINE) == {row}
    assert not await world.inspected(LINE, other_row, "read")
    await world.admin.execute("DELETE FROM core.doc_share WHERE tenant_id = $1", world.tenant_id)
    assert await world.listed(ROWS_ONLY, LINE) == set()
    assert not await world.inspected(LINE, None, "read")


async def test_modules_ask_the_same_question(world: World) -> None:
    """``sdk.ensure_document_right``, which the flow actions of the modules use."""
    wrong: list[str] = []
    for act, mine, permitted, share in itertools.product(GRANTS, ON_OFF, ON_OFF, SHARES):
        role = _role("all", act)
        await world.configure(rule="no", permission=True, role=role)
        doc = Traits(mine, True, permitted, share)
        document_id, _ = await world.add(doc)
        expected = _holds(doc, read="all", act=act, rule="no", permission=True, right="write")
        async with engine_transaction_for(
            user_id=str(world.user), tenant_id=str(world.tenant_id), principal_type="user"
        ) as tx:
            engine = EngineHandle(
                tx=tx,
                registries=EngineRegistries(
                    controllers=ControllerRegistry(),
                    hooks=HookRegistry(),
                    services=get_service_registry(),
                ),
                tenant_id=world.tenant_id,
                user_id=world.user,
                roles=(role,),
            )
            stored = {"id": str(document_id), "owner_id": str(world.user if mine else world.boss)}
            try:
                await ensure_document_right(engine, DOC, "write", stored)
            except errors.PermissionDenied:
                allowed = False
            else:
                allowed = True
        if allowed != expected:
            wrong.append(f"{doc} act={act}: {allowed}")
    assert not wrong, "\n".join(wrong)


async def test_the_share_right_counts_for_its_own_document(world: World) -> None:
    """Passing on, listing and revoking shares need the right on that very document."""
    role = _role("none", "none")
    mine, _ = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="full"))
    given, _ = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="read"))
    app = world.app(role)

    async def ask(method: str, path: str, **kwargs: Any) -> int:
        return (await api_request(app, method, f"/api/v1/shares{path}", **kwargs)).status_code

    async def share_of(document_id: UUID) -> UUID:
        found: UUID = await world.admin.fetchval(
            "SELECT id FROM core.doc_share WHERE document_id = $1", document_id
        )
        return found

    for document_id, passes in ((given, False), (mine, True)):
        params = {"entity_key": DOC, "document_id": str(document_id)}
        assert await ask("GET", "", params=params) == (200 if passes else 403)
        created = await api_request(app, "POST", "/api/v1/shares", json=params)
        assert created.status_code == (201 if passes else 403), created.text
        revoked = await ask("DELETE", f"/{await share_of(document_id)}")
        assert revoked == (204 if passes else 403)
