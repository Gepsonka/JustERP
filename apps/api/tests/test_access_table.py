# ruff: noqa: S608 - table names come from the constants in access_world, values are bound.
"""The access table of ``internal/api/access.md``, every combination of it (issue #415).

What a user reaches follows from four things: the role grant (none, all
documents, own documents only), record rules, User Permissions and shares.
:mod:`access_world` states the rule; here every combination of it is built, and
documents, their rows and the permission inspector are compared with it. Shares
and hidden ids are in ``test_access_sharing.py``.

The combinations call what the routes call, many in one transaction;
:func:`test_the_routes_give_the_same_answers` goes through the API itself.
"""

from __future__ import annotations

import itertools
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from access_world import (
    ADMIN,
    DOC,
    DOCS_ONLY,
    EVERYTHING,
    GRANTS,
    GUEST,
    LINE,
    NARROWED,
    ON_OFF,
    ROWS_ONLY,
    RULES,
    STORE,
    Caller,
    Documents,
    Session,
    Share,
    Traits,
    World,
    acts,
    grant,
    holds,
    open_world,
    reads,
)
from erp_api.inspector import _inspect
from erp_api.resource.attachments import request_attachment_upload
from erp_api.resource.lifecycle import (
    amend_document,
    cancel_document,
    delete_document,
    submit_document,
)
from erp_api.resource.read import document_rights, list_documents
from erp_api.resource.write import patch_document
from erp_core.engine import EngineHandle
from erp_core.metadata.compiler import get_compiled_entity, invalidate_all_cached
from erp_core.sdk import ensure_document_right
from fastapi import FastAPI
from pilot_fixture import api_request

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[World]:
    async with open_world() as made:
        yield made


_FILE = {"filename": "x.txt", "size": 1, "content_type": "text/plain"}


async def _seen(session: Session, entity: str, ids: list[UUID]) -> set[UUID]:
    """Which of these documents or rows a list shows."""
    status, page = await session.answer(
        list_documents(
            session.engine,
            entity,
            filters=json.dumps({"field": "id", "op": "in", "value": [str(item) for item in ids]}),
            fields=None,
            order_by=None,
            limit=200,
            cursor=None,
        )
    )
    return {UUID(item["id"]) for item in page["items"]} if status == 200 else set()


async def _said(session: Session, entity: str, document_id: UUID, right: str) -> bool:
    """The inspector's verdict on the caller of this session."""
    engine = session.engine
    compiled, _ = await get_compiled_entity(
        engine.tx, tenant_id=engine.tenant_id, entity_key=entity
    )
    result = await _inspect(
        engine,
        target_user_id=engine.user_id,
        target_roles=engine.roles,
        entity_key=entity,
        compiled=compiled,
        right=right,
        document_id=document_id,
    )
    return result.allowed


async def test_reading_documents_and_their_rows(world: World) -> None:
    """Every kind of document, for users with shares and without: none may hide a document."""
    wrong: list[str] = []

    async def compare(permission: bool, shared: bool, user: UUID) -> None:
        shares: tuple[Share, ...] = ("no", "read") if shared else ("no",)
        made = {
            Traits(*parts): await world.add(Traits(*parts), user)
            for parts in itertools.product(ON_OFF, ON_OFF, ON_OFF, shares)
        }
        for grants, rule in itertools.product(GRANTS, RULES):
            who = Caller(grants, "none", rule, permission)
            async with world.session(who.role, user) as session:
                for index, entity in enumerate((DOC, LINE)):
                    seen = await _seen(session, entity, [ids[index] for ids in made.values()])
                    wrong.extend(
                        f"{entity} {doc} {who}: {ids[index] in seen}"
                        for doc, ids in made.items()
                        if (ids[index] in seen) != reads(doc, who)
                    )

    for (permission, shared), user in world.users.items():
        await compare(permission, shared, user)
    assert not wrong, "\n".join(wrong)


async def test_a_record_rule_without_roles_applies_to_everybody(world: World) -> None:
    """It narrows every grant and, like any rule, opens nothing to somebody without one."""
    cases: tuple[tuple[bool, Share], ...] = ((True, "no"), (False, "no"), (False, "read"))
    fits, off, shared = [
        (await world.add(Traits(mine=False, rule_ok=ok, permitted=True, share=share)))[0]
        for ok, share in cases
    ]
    async with world.rule({"roles": [], "apply_to": ["read"]}):
        for who, expected in ((EVERYTHING, {fits, shared}), (GUEST, {shared})):
            async with world.session(who.role, world.user) as session:
                assert await _seen(session, DOC, [fits, off, shared]) == expected


_CHANGES: dict[str, Callable[[EngineHandle, UUID], Awaitable[Any]]] = {
    "write": lambda engine, target: patch_document(
        engine, DOC, target, {"version": 1, "note": "changed"}
    ),
    "submit": lambda engine, target: submit_document(engine, DOC, target, {"version": 1}),
    "delete": lambda engine, target: delete_document(engine, DOC, target, {"version": 1}),
    "cancel": lambda engine, target: cancel_document(engine, DOC, target, {"version": 1}),
    # Amending makes a new document.
    "create": lambda engine, target: amend_document(engine, DOC, target, {"version": 1}),
}
#: The state a document must be in for it, where that is not a draft.
_DOCSTATUS = {"cancel": 1, "create": 2}


@pytest.mark.parametrize("right", list(_CHANGES))
async def test_changing_a_document(world: World, right: str) -> None:
    """Edit, submit, cancel, amend and delete, and what the inspector says about them beforehand.

    The form asks before an edit whether it may, and has to hear the same (#538).

    The two differ on owner-only grants: the inspector counts them for own
    documents, while these operations take them owner-blind (#433).
    """
    wrong: list[str] = []

    async def judge(who: Caller, session: Session, documents: Documents) -> None:
        for doc, (document_id, _) in documents.items():
            said = await _said(session, DOC, document_id, right)
            async with session.undone():
                if right in _DOCSTATUS:
                    await session.engine.tx.connection.execute(
                        "UPDATE t415m.doc SET docstatus = $2 WHERE id = $1 AND tenant_id = $3",
                        document_id,
                        _DOCSTATUS[right],
                        world.tenant_id,
                    )
                status, _ = await session.answer(_CHANGES[right](session.engine, document_id))
            assert status in (200, 403, 404), (doc, who, status)
            if (status == 200) != acts(doc, who, right):
                wrong.append(f"{doc} {who}: answered {status}")
            if said != holds(doc, who, right):
                wrong.append(f"{doc} {who}: the inspector said {said}")
            if right == "write":
                asked, rights = await session.answer(
                    document_rights(session.engine, DOC, document_id)
                )
                if (asked == 200) != reads(doc, who):
                    wrong.append(f"{doc} {who}: asked for the rights, answered {asked}")
                elif asked == 200 and rights.write != acts(doc, who, right):
                    wrong.append(f"{doc} {who}: the form is told {rights}")
            if (status == 404) and reads(doc, who):
                wrong.append(f"{doc} {who}: 404 for a visible document")

    await world.each(_callers(), judge)
    assert not wrong, "\n".join(wrong)


def _callers() -> list[Caller]:
    return [
        Caller(read, act, *narrowed)
        for read, act, narrowed in itertools.product(GRANTS, GRANTS, NARROWED)
    ]


async def test_files_of_a_document_and_of_its_row(world: World) -> None:
    """Uploads need a visible document that may be written, owner-only grants included.

    What the inspector says of the document is in ``test_changing_a_document``.
    """
    wrong: list[str] = []

    async def judge(who: Caller, session: Session, documents: Documents) -> None:
        for doc, targets in documents.items():
            expected = holds(doc, who, "write")
            for entity, target in zip((DOC, LINE), targets, strict=True):
                status, _ = await session.answer(
                    request_attachment_upload(session.engine, entity, target, _FILE, store=STORE)
                )
                if (status == 200) != expected or (status == 404 and reads(doc, who)):
                    wrong.append(f"{entity} {doc} {who}: answered {status}")
            if await _said(session, LINE, targets[1], "write") != expected:
                wrong.append(f"{doc} {who}: the inspector is wrong about the row")

    await world.each(_callers(), judge)
    assert not wrong, "\n".join(wrong)


async def test_modules_ask_the_same_question(world: World) -> None:
    """``sdk.ensure_document_right``, which the flow actions of the modules use."""
    wrong: list[str] = []

    async def judge(who: Caller, session: Session, documents: Documents) -> None:
        for doc, (document_id, _) in documents.items():
            owner = session.engine.user_id if doc.mine else world.boss
            stored = {"id": str(document_id), "owner_id": str(owner)}
            for right in ("write", "submit"):
                status, _ = await session.answer(
                    ensure_document_right(session.engine, DOC, right, stored)
                )
                if (status == 200) != holds(doc, who, right):
                    wrong.append(f"{doc} {who} {right}: answered {status}")

    await world.each(_callers(), judge)
    assert not wrong, "\n".join(wrong)


async def test_the_routes_give_the_same_answers(world: World) -> None:
    """The operations judged above through the API, for one document of each outcome."""
    kinds = (
        Traits(mine=False, rule_ok=True, permitted=True, share="no"),
        Traits(mine=False, rule_ok=False, permitted=False, share="no"),
        Traits(mine=False, rule_ok=False, permitted=False, share="read"),
        Traits(mine=False, rule_ok=False, permitted=False, share="full"),
    )
    who = Caller("all", "all", "both", permission=True)
    app, user = world.app(who), world.user_of(who)
    for doc in kinds:
        listed = await world.add(doc, user)
        for index, entity in enumerate((DOC, LINE)):
            assert bool(await world.listed(app, entity, listed[index])) == reads(doc, who)
        asked = await api_request(app, "GET", f"/api/v1/resource/{DOC}/{listed[0]}/rights")
        if reads(doc, who):
            assert asked.json()["write"] == acts(doc, who, "write"), doc
        else:
            assert asked.status_code == 404, asked.text
        refused = 403 if reads(doc, who) else 404
        for right, method, suffix, body, done in (
            ("write", "PATCH", "", {"note": "new"}, 200),
            ("submit", "POST", "/actions/submit", {}, 200),
            ("delete", "DELETE", "", {}, 204),
            ("cancel", "POST", "/actions/cancel", {}, 200),
            ("create", "POST", "/actions/amend", {}, 200),
            ("write", "POST", "/attachments/uploads", _FILE, 201),
        ):
            document_id, _ = await world.add(doc, user)
            if right in _DOCSTATUS:
                await world.admin.execute(
                    "UPDATE t415m.doc SET docstatus = $2 WHERE id = $1",
                    document_id,
                    _DOCSTATUS[right],
                )
            said = await world.inspected(who, DOC, document_id, right)
            assert said["allowed"] == holds(doc, who, right), (doc, right)
            answer = await api_request(
                app,
                method,
                f"/api/v1/resource/{DOC}/{document_id}{suffix}",
                json={"version": 1, **body},
            )
            expected = done if acts(doc, who, right) else refused
            assert answer.status_code == expected, (doc, right, answer.text)
            if answer.status_code == 403:
                # They hold the right on the type, so the text speaks of the document.
                assert f"{right} access to this document" in answer.json()["detail"]


async def test_removing_files_asks_the_same(world: World) -> None:
    """A read rule hides the document, so its files are out of reach as well."""
    who = Caller("all", "all", "read")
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
                world.app(who), "DELETE", f"/api/v1/resource/{entity}/attachments/{file_id}"
            )
            assert answer.status_code == expected, (entity, doc, answer.text)


_FILE_ROUTES = (("GET", ""), ("DELETE", ""), ("POST", "/finalize"))


@pytest.mark.parametrize("level_1", ON_OFF)
async def test_rows_change_only_with_write_on_their_type(world: World, level_1: bool) -> None:
    """Without it at level 0 they can be sent back as they are; not removed, added or moved."""
    who = Caller("all", "all", gap="row write")
    if level_1:
        await grant(world.admin, LINE, who.role, "write", level=1)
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
    app = world.app(who)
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
    app = world.app(EVERYTHING if share == "no" else GUEST)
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


_CELLS = {"qty": 7, "cost": 3, "rate": 9, "memo": "old", "hint": "hush"}


async def _add_with_cells(world: World, share: Share) -> tuple[str, UUID]:
    """The path of a new document, and its row with a value in every cell."""
    document_id, row_id = await world.add(
        Traits(mine=False, rule_ok=True, permitted=True, share=share)
    )
    await world.admin.execute(
        "UPDATE t415m.line SET rate = 9, custom = $2::jsonb WHERE id = $1",
        row_id,
        json.dumps({"memo": "old", "hint": "hush"}),
    )
    return f"/api/v1/resource/{DOC}/{document_id}", row_id


async def _cells(world: World, row_id: UUID) -> dict[str, Any]:
    row = await world.admin.fetchrow(
        "SELECT qty, cost, rate, custom FROM t415m.line WHERE id = $1", row_id
    )
    cells = dict(row)
    return {**json.loads(cells.pop("custom")), **cells}


_LEVEL_0, _LEVEL_1 = ("qty", "memo"), ("cost", "rate", "hint")
_READS_ROWS = Caller("all", "all", "read", gap="row write")
_WRITES_LEVEL_1 = Caller("all", "all", "write", gap="row write")


@pytest.mark.parametrize(
    ("who", "share", "writable"),
    [
        (_READS_ROWS, "no", ()),
        (_WRITES_LEVEL_1, "no", ()),
        (EVERYTHING, "no", _LEVEL_0),
        (GUEST, "full", _LEVEL_0),
        (ADMIN, "no", _LEVEL_0 + _LEVEL_1),
    ],
)
async def test_emptying_a_cell_needs_the_right_to_change_it(
    world: World, who: Caller | str, share: Share, writable: tuple[str, ...]
) -> None:
    """``null`` in a column or custom field is a write like any other.

    ``rate`` cannot be empty and is refused, but only to those who may write it.
    A grant for level 1 alone writes nothing, as for other values.
    """
    if who == _WRITES_LEVEL_1:
        await grant(world.admin, LINE, _WRITES_LEVEL_1.role, "write", level=1)
        invalidate_all_cached()
    path, row_id = await _add_with_cells(world, share)
    app = world.app(who)

    async def empty(*names: str, added: int = 0) -> Any:
        cells = dict.fromkeys(names)
        lines = [{"id": str(row_id), **cells}, *([cells] * added)]
        return await api_request(app, "PATCH", path, json={"version": 1, "lines": lines})

    for name in _CELLS.keys() - set(writable):
        refused = await empty(name, *writable)
        assert refused.status_code == 400, (name, refused.text)
        assert [item["field"] for item in refused.json()["errors"]] == [f"lines[0].{name}"]
        assert await _cells(world, row_id) == _CELLS
    if "rate" in writable:
        refused = await empty("rate")
        assert refused.status_code == 422, refused.text
        assert [item["field"] for item in refused.json()["errors"]] == ["lines[0].rate"]
        assert await _cells(world, row_id) == _CELLS
    writable = tuple(name for name in writable if name != "rate")
    saved = await empty(*writable, added=1 if writable else 0)
    assert saved.status_code == 200, saved.text
    # What the user cannot write stays, hidden custom fields among them.
    emptied = dict.fromkeys(writable)
    assert await _cells(world, row_id) == {**_CELLS, **emptied}
    for line in saved.json()["lines"][1:]:
        assert {name: line[name] for name in writable} == emptied


@pytest.mark.parametrize(("who", "share"), [(ADMIN, "no"), (GUEST, "full")])
async def test_a_read_only_cell_cannot_be_emptied(
    world: World, who: Caller | str, share: Share
) -> None:
    path, row_id = await _add_with_cells(world, share)
    async with world.read_only(LINE, *_LEVEL_0):
        for name in _LEVEL_0:
            line = {"id": str(row_id), name: None}
            refused = await api_request(
                world.app(who), "PATCH", path, json={"version": 1, "lines": [line]}
            )
            assert refused.status_code == 400, refused.text
            assert [item["field"] for item in refused.json()["errors"]] == [f"lines[0].{name}"]
    assert await _cells(world, row_id) == _CELLS


async def test_deleting_a_cancelled_document_shows_only_readable_fields(world: World) -> None:
    document_id, _ = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="no"))
    await world.admin.execute("UPDATE t415m.doc SET docstatus = 2 WHERE id = $1", document_id)
    gone = await api_request(
        world.app(EVERYTHING),
        "DELETE",
        f"/api/v1/resource/{DOC}/{document_id}",
        json={"version": 1},
    )
    assert gone.status_code == 200, gone.text
    assert gone.json()["deleted_at"]
    assert gone.json()["tag"] == "ok"
    assert "secret" not in gone.json()


async def test_the_inspector_names_what_decides(world: World) -> None:
    """The layers explain a narrowed role and the share that opens the document anyway."""
    who = Caller("all", "all", permission=True)
    user = world.user_of(who)

    async def add(*, rule_ok: bool = True, permitted: bool, share: Share) -> tuple[UUID, UUID]:
        doc = Traits(mine=False, rule_ok=rule_ok, permitted=permitted, share=share)
        return await world.add(doc, user)

    async def effects(
        document_id: UUID | None, right: str, entity: str = DOC, caller: Caller = who
    ) -> tuple[bool, dict[str, str]]:
        body = await world.inspected(caller, entity, document_id, right)
        return body["allowed"], {item["layer"]: item["effect"] for item in body["layers"]}

    hidden, _ = await add(permitted=False, share="no")
    shared, row = await add(permitted=False, share="read")
    free, _ = await add(permitted=True, share="no")
    allowed, layers = await effects(hidden, "submit")
    assert not allowed
    assert (layers["user_permissions"], layers["document_visibility"]) == ("deny", "deny")
    assert layers["record_rules"] == "neutral"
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
    allowed, layers = await effects(row, "read", LINE, Caller("none", "none", permission=True))
    assert allowed
    assert (layers["role_rights"], layers["shares"], layers["permlevel"]) == (
        "deny",
        "allow",
        "allow",
    )
    allowed, layers = await effects(free, "submit")
    assert allowed
    assert layers["user_permissions"] == "neutral"
    # Without a document in question, it names the restriction there is.
    allowed, layers = await effects(None, "read")
    assert allowed
    assert layers["user_permissions"] == "deny"


async def test_the_inspector_names_the_rule_and_the_owner_grant(world: World) -> None:
    """A record rule that hides, and an owner-only grant beside one for everything."""
    off = (await world.add(Traits(mine=False, rule_ok=False, permitted=True, share="no")))[0]

    async def effect(who: Caller, layer: str) -> tuple[bool, str]:
        body = await world.inspected(who, DOC, off, "write")
        return body["allowed"], {item["layer"]: item["effect"] for item in body["layers"]}[layer]

    for rule in ("read", "write"):
        ruled = Caller("all", "all", "read" if rule == "read" else "write")
        assert await effect(ruled, "record_rules") == (False, "deny")
    assert await effect(EVERYTHING, "record_rules") == (True, "neutral")
    assert await effect(Caller("all", "own"), "if_owner") == (False, "deny")
    # Somebody else's document, but another grant of the role covers all.
    both = Caller("own", "all")
    await grant(world.admin, DOC, both.role, "read")
    await grant(world.admin, DOC, both.role, "write", own=True)
    invalidate_all_cached()
    try:
        assert await effect(both, "if_owner") == (True, "neutral")
    finally:
        await world.admin.execute(
            "DELETE FROM meta.permission WHERE entity_key = $1 AND role = $2"
            " AND ((if_owner AND can_write) OR (NOT if_owner AND can_read))",
            DOC,
            both.role,
        )
        await grant(world.admin, DOC, both.role, "read", own=True)
        await grant(world.admin, DOC, both.role, "write", "submit", "delete", "share", "print")
        invalidate_all_cached()


async def test_the_inspector_reports_a_blocked_module(world: World) -> None:
    """The profile outweighs the role and the share."""
    document_id, _ = await world.add(Traits(mine=True, rule_ok=True, permitted=True, share="full"))
    profile = await world.admin.fetchval(
        "INSERT INTO core.module_profile (tenant_id, name, blocked_modules)"
        " VALUES ($1, 'Blocked', $2) RETURNING id",
        world.tenant_id,
        ["t415m"],
    )
    await world.admin.execute(
        "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id) VALUES ($1, $2, $3)",
        world.tenant_id,
        world.user,
        profile,
    )
    try:
        for target in (document_id, None):
            body = await world.inspected(EVERYTHING, DOC, target, "read")
            assert not body["allowed"]
            assert body["layers"][0] == {
                "layer": "module_profile",
                "effect": "deny",
                "detail": {"blocked_modules": ["t415m"], "entity_module": "t415m"},
            }
            if target is not None:
                assert body["layers"][-1]["layer"] == "document_visibility"
                assert body["layers"][-1]["effect"] == "deny"
    finally:
        for table in ("core.user_module_profile", "core.module_profile"):
            await world.admin.execute(f"DELETE FROM {table} WHERE tenant_id = $1", world.tenant_id)


async def test_rows_need_a_grant_on_their_own_type_or_a_share(world: World) -> None:
    """Without one, a share of one document opens its rows and not those of all the others."""
    _, other_row = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="no"))
    shared, row = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="read"))
    both = {other_row, row}
    assert await world.listed(world.app(DOCS_ONLY), LINE, *both) == {row}
    # Nor is a grant on the rows alone worth anything, also in the inspector's words.
    assert await world.listed(world.app(ROWS_ONLY), LINE, *both) == {row}
    assert not (await world.inspected(ROWS_ONLY, LINE, other_row, "read"))["allowed"]
    await world.admin.execute("DELETE FROM core.doc_share WHERE document_id = $1", shared)
    alone = world.users[False, False]
    for role in (DOCS_ONLY, ROWS_ONLY):
        assert await world.listed(world.app(role), LINE, *both) == set()
        assert await world.listed(world.app(role, alone), LINE) == set()
    # Asked about rows in general, too, for somebody without any share.
    assert not (await world.inspected(ROWS_ONLY, LINE, None, "read", alone))["allowed"]


#: One change per field and per column of a row.
_NEW_VALUES: dict[str, Any] = {"tag": "ok", "note": "n", "secret": "s"}
_NEW_CELLS: dict[str, Any] = {"qty": 1, "cost": 1, "rate": 1, "memo": "m", "hint": "h"}


async def _refused_fields(app: FastAPI, document_id: UUID | None) -> set[str]:
    """What the API refuses to write in this document, or in a new one, field by field."""
    rows: list[dict[str, Any]] = [{}]
    head: dict[str, Any] = {}
    if document_id is not None:
        path, method = f"/api/v1/resource/{DOC}/{document_id}", "PATCH"
        rows = [{"id": row["id"]} for row in (await api_request(app, "GET", path)).json()["lines"]]
    else:
        path, method = f"/api/v1/resource/{DOC}", "POST"
    changes: dict[str, dict[str, Any]] = {
        name: {name: value} for name, value in _NEW_VALUES.items()
    }
    changes["lines"] = {"lines": [*rows, {}]}
    for name, value in _NEW_CELLS.items():
        changes[f"lines.{name}"] = {"lines": [{**rows[0], name: value}]}
    refused: set[str] = set()
    for name, change in changes.items():
        if document_id is not None:
            head = {"version": (await api_request(app, "GET", path)).json()["version"]}
        answer = await api_request(app, method, path, json={**head, **change})
        assert answer.status_code in (200, 201, 400), (name, answer.text)
        if answer.status_code == 400:
            refused.add(name)
    # A table without any column to write in is closed as a whole.
    cells = {f"lines.{name}" for name in _NEW_CELLS}
    return (refused - cells) | {"lines"} if cells <= refused else refused


async def test_a_form_is_told_the_fields_that_the_api_refuses(world: World) -> None:
    """By roles for a new document, by roles and shares for a stored one (issue #538)."""
    everything = ("read", "write", "create")
    # (role, on the document, on its rows, whether it reads level 1 and writes it)
    kinds = (
        ("T538 all", everything, everything, True, True),
        ("T538 base", everything, everything, True, False),
        ("T538 no rows", everything, ("read",), True, False),
        ("T538 create", ("read", "create"), ("read", "create"), True, False),
        ("T538 blind", everything, everything, False, False),
    )
    told: dict[tuple[str, str], set[str]] = {}
    for role, on_document, on_rows, reads_more, writes_more in kinds:
        for entity, rights in ((DOC, on_document), (LINE, on_rows)):
            await grant(world.admin, entity, role, *rights)
            more = [*(["read"] if reads_more else []), *(["write"] if writes_more else [])]
            if more:
                await grant(world.admin, entity, role, *more, level=1)
    # A new document needs a name.
    await world.admin.execute(
        "UPDATE meta.entity SET naming_rule = $2::jsonb WHERE key = $1",
        DOC,
        json.dumps({"series": "D-.#####"}),
    )
    invalidate_all_cached()
    levels = {"secret", "lines.cost", "lines.rate", "lines.hint"}
    for role, *_ in kinds:
        app = world.app(role)
        meta = (await api_request(app, "GET", f"/api/v1/meta/{DOC}")).json()
        shown = {item["name"] for item in meta["fields"]} | {
            f"{item['name']}.{column['name']}"
            for item in meta["fields"]
            for column in (item.get("options") or {}).get("fields") or []
        }
        listed = set(meta["caller_read_only_fields"]) - {"party"}
        assert listed == {name for name in await _refused_fields(app, None) if name in shown}, role
        told[role, "new"] = listed
        for share in ("no", "full"):
            document_id, _ = await world.add(
                Traits(mine=False, rule_ok=True, permitted=True, share=share)
            )
            path = f"/api/v1/resource/{DOC}/{document_id}"
            asked = (await api_request(app, "GET", f"{path}/rights")).json()
            listed = set(asked["read_only_fields"]) - {"party"}
            if asked["write"]:
                assert listed == {
                    name for name in await _refused_fields(app, document_id) if name in shown
                }, (role, share)
            told[role, share] = listed
    assert told["T538 all", "new"] == told["T538 all", "no"] == set()
    assert told["T538 base", "new"] == told["T538 base", "no"] == levels
    assert told["T538 no rows", "no"] == {"secret", "lines"}
    # The share opens the base fields of the document and of its rows, no level above.
    assert told["T538 no rows", "full"] == levels
    assert told["T538 create", "new"] == {"tag", "note", "secret", "lines"}
    assert told["T538 create", "full"] == levels
    # What somebody may not even read has no name here, nor in the metadata.
    assert told["T538 blind", "new"] == told["T538 blind", "no"] == set()


async def test_metadata_changes_with_the_rights_of_a_role(world: World) -> None:
    """The browser keeps the metadata until its tag changes: also for the same roles."""
    role, url = "T538 growing", f"/api/v1/meta/{DOC}"
    await grant(world.admin, DOC, role, "read")
    invalidate_all_cached()
    app = world.app(role)
    before = await api_request(app, "GET", url)
    assert before.json()["caller_rights"]["write"] is False
    await grant(world.admin, DOC, role, "write")
    invalidate_all_cached()
    after = await api_request(app, "GET", url, headers={"If-None-Match": before.headers["etag"]})
    assert after.status_code == 200, after.text
    assert after.json()["caller_rights"]["write"] is True


@pytest.mark.parametrize("still_reads_others", [True, False])
async def test_a_repeated_write_says_that_it_went_through_and_no_more(
    world: World, still_reads_others: bool
) -> None:
    """Whoever saved may know that, also when the record is out of reach since (issue #538)."""
    role = f"T538 repeat {still_reads_others}"
    for right in ("read", "write", "create"):
        await grant(world.admin, DOC, role, right)
    invalidate_all_cached()
    person = world.users[False, False]
    app = world.app(role, person)
    document_id, _ = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="no"))
    path = f"/api/v1/resource/{DOC}/{document_id}"
    version = (await api_request(app, "GET", path)).json()["version"]
    writes: list[tuple[str, str, dict[str, Any]]] = [
        ("PATCH", path, {"version": version, "note": "my words"}),
        ("POST", f"{path}/comments", {"body": "my comment"}),
    ]
    keys = [{"Idempotency-Key": uuid4().hex} for _ in writes]
    for (method, url, body), key in zip(writes, keys, strict=True):
        assert (await api_request(app, method, url, json=body, headers=key)).is_success
    elsewhere = str(uuid4())
    if still_reads_others:
        await world.admin.execute(
            "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
            " VALUES ($1, $2, $3, $4)",
            world.tenant_id,
            person,
            DOC,
            elsewhere,
        )
    else:
        await world.admin.execute("DELETE FROM meta.permission WHERE role = $1", role)
    try:
        invalidate_all_cached()
        for (method, url, body), key in zip(writes, keys, strict=True):
            again = await api_request(app, method, url, json=body, headers=key)
            assert again.status_code == (404 if still_reads_others else 403), again.text
            assert again.json()["details"] == {"went_through": True}
            for secret in (str(document_id), "my words", "my comment", DOC):
                assert secret not in again.text
            # What was never carried out says nothing of the kind.
            other = await api_request(app, method, url, json=body)
            assert other.status_code in (403, 404)
            assert "went_through" not in (other.json().get("details") or {})
    finally:
        await world.admin.execute("DELETE FROM core.user_permission WHERE value = $1", elsewhere)
        invalidate_all_cached()
