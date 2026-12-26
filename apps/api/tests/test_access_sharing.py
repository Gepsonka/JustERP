"""Sharing: what a share opens, who may give it, and what stays unsaid (issue #415).

The rules are those of ``internal/api/access.md``, as :mod:`access_world`
states them. Documents and rows without a share in play are in
``test_access_table.py``.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import uuid
from collections.abc import AsyncIterator, Awaitable
from typing import Any
from urllib.parse import urlencode
from uuid import UUID

import pytest
import pytest_asyncio
from access_world import (
    DOC,
    GAPS,
    GRANTS,
    GUEST,
    LINE,
    NARROWED,
    ON_OFF,
    STORE,
    Caller,
    Documents,
    Session,
    Share,
    Traits,
    World,
    gives,
    grant,
    holds,
    missing,
    open_world,
    reads,
)
from erp_api.resource.attachments import request_attachment_upload
from erp_api.resource.read import read_document
from erp_api.resource.write import patch_document
from erp_api.shares import ShareCreate, create_share, delete_share, list_shares
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI
from pilot_fixture import api_request

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[World]:
    async with open_world() as made:
        yield made


async def _give(session: Session, document_id: UUID, to: UUID | None, **flags: bool) -> Any:
    return await create_share(
        ShareCreate(entity_key=DOC, document_id=document_id, shared_with_user_id=to, **flags),
        session.context,
        session.engine.tx,
        session.engine.registries,
    )


@pytest.mark.parametrize("read", GRANTS)
async def test_passing_a_document_on(world: World, read: str) -> None:
    """Shares are listed, added and revoked with ``share`` on it; no right grows on the way."""
    wrong: list[str] = []
    others = {
        user: {
            document_id: await world.share(document_id, "read", world.boss)
            for documents in world.documents()
            for document_id, _ in documents[user].values()
        }
        for user in (world.users[False, True], world.users[True, True])
    }
    # Somebody the documents are not shared with yet.
    recipient = world.users[False, False]

    async def judge(who: Caller, session: Session, documents: Documents) -> None:
        engine, context = session.engine, session.context
        for doc, (document_id, _) in documents.items():
            share_id = others[engine.user_id][document_id]
            listed, _ = await session.answer(
                list_shares(DOC, document_id, context, engine.tx, engine.registries)
            )
            revoked, why = await session.answer(
                delete_share(share_id, context, engine.tx, engine.registries)
            )
            for what, status in (("listing", listed), ("revoking", revoked)):
                if (status == 200) != holds(doc, who, "share") or (
                    status == 404 and reads(doc, who)
                ):
                    wrong.append(f"{doc} {who}: {what} answered {status}")
            if not reads(doc, who):
                # The answer to a share that does not exist, naming nothing hidden.
                assert (revoked, str(why)) == (404, f"Unknown share {share_id}")
            for right in ("read", "write", "submit", "share"):
                flags = {} if right == "read" else {f"can_{right}": True}
                status, answer = await session.answer(
                    _give(session, document_id, recipient, **flags)
                )
                if (status == 200) != gives(doc, who, right):
                    wrong.append(f"{doc} {who}: giving {right} answered {status}")
                lacks = missing(doc, who, right)
                if lacks and holds(doc, who, "share") and holds(doc, who, right):
                    assert (answer.params["right"], answer.params["entity"]) == lacks

    callers = [
        Caller(read, act, *narrowed)  # type: ignore[arg-type]
        for act, narrowed in itertools.product(GRANTS, NARROWED)
    ]
    if read == "all":
        callers += [
            Caller("all", "all", *narrowed, gap)
            for gap, narrowed in itertools.product(GAPS, NARROWED)
        ]
    try:
        await world.each(callers, judge)
    finally:
        await world.admin.execute(
            "DELETE FROM core.doc_share WHERE shared_with_user_id = $1", world.boss
        )
    assert not wrong, "\n".join(wrong)


async def _reach(session: Session, document_id: UUID, row_id: UUID) -> set[str]:
    """Every field and row the user can read or write there, found out by trying."""
    engine = session.engine
    found: set[str] = set()

    async def attempt(what: str, act: Awaitable[Any]) -> None:
        status, _ = await session.answer(act)
        if status == 200:
            found.add(f"write {what}")

    async def save(what: str, **changes: Any) -> None:
        await attempt(what, patch_document(engine, DOC, document_id, {"version": 1, **changes}))

    status, document = await session.answer(read_document(engine, DOC, document_id))
    assert status == 200, document
    found |= {f"read {name}" for name in document}
    lines = list(document.get("lines", []))
    status, line = await session.answer(read_document(engine, LINE, row_id))
    if status == 200:
        lines.append(line)
    found |= {f"read lines.{name}" for item in lines for name in item}
    for name in ("note", "secret"):
        await save(name, **{name: "new"})
    same = {"id": str(row_id)}
    for name, value in (("qty", 1), ("cost", 1)):
        await save(f"lines.{name}", lines=[{**same, name: value}])
    await save("more lines", lines=[same, {}])
    await save("no lines", lines=[])
    file = {"filename": "x.txt", "size": 1, "content_type": "text/plain"}
    await attempt("files", request_attachment_upload(engine, DOC, document_id, file, store=STORE))
    return found


@pytest.mark.parametrize(
    ("doc_read_level", "doc_write"),
    [(0, "none"), (0, "all"), (0, "own"), (0, "level 1"), (1, "all")],
)
async def test_no_share_opens_more_than_the_sharer_had(
    world: World, doc_read_level: int, doc_write: str
) -> None:
    """Before and after, for uneven grants on document and rows.

    Each kind of share is put into the database as well, to see whether it
    opens anything to its own sharer. The API must refuse exactly those that do.
    """
    wrong: list[str] = []
    refused = 0
    roles = {}
    for row_read, row_write in itertools.product((None, 0, 1), (None, 0, 1)):
        role = f"T415 uneven {doc_read_level} {doc_write} {row_read} {row_write}"
        roles[role] = f"rows read={row_read} write={row_write}"
        await grant(world.admin, DOC, role, "share")
        await grant(world.admin, DOC, role, "read", level=doc_read_level)
        if doc_write != "none":
            level = 1 if doc_write == "level 1" else 0
            await grant(world.admin, DOC, role, "write", own=doc_write == "own", level=level)
        for right, row_level in (("read", row_read), ("write", row_write)):
            if row_level is not None:
                await grant(world.admin, LINE, role, right, level=row_level)
    shares: tuple[Share, ...] = ("no", "read")
    kinds = [
        Traits(mine, rule_ok, True, had)
        for (mine, rule_ok), had in itertools.product(
            ((True, True), (True, False), (False, True)), shares
        )
    ]

    async def judge(role: str, documents: Documents) -> None:
        nonlocal refused
        async with world.session(role, world.user) as session:
            before = {doc: await _reach(session, *ids) for doc, ids in documents.items()}
            for (doc, ids), can_write in itertools.product(documents.items(), ON_OFF):
                status, answer = await session.answer(
                    _give(session, ids[0], None, can_write=can_write)
                )
                assert status in (200, 403), answer
                refused += status == 403
                async with session.undone():
                    await session.engine.tx.connection.execute(
                        "INSERT INTO core.doc_share (tenant_id, entity_key, document_id, can_write)"
                        " VALUES ($1, $2, $3, $4)",
                        world.tenant_id,
                        DOC,
                        ids[0],
                        can_write,
                    )
                    async with session.fresh() as later:
                        opened = await _reach(later, *ids) - before[doc]
                if (status == 403) != bool(opened):
                    wrong.append(
                        f"{doc} {roles[role]} can_write={can_write}:"
                        f" {status} {answer}, would open {sorted(opened)}"
                    )

    made = {role: {doc: await world.add(doc) for doc in kinds} for role in roles}
    rule = world.rule({"roles": list(roles), "apply_to": ["write"]})
    async with rule, asyncio.TaskGroup() as tasks:
        for role, documents in made.items():
            tasks.create_task(judge(role, documents))
    assert not wrong, "\n".join(wrong)
    assert refused


_FILE_ROUTES = (("GET", ""), ("DELETE", ""), ("POST", "/finalize"))


async def test_ids_of_hidden_files_and_shares_answer_like_unknown_ids(world: World) -> None:
    """Whatever the role may do with other documents, for documents and rows alike."""
    hidden, row = await world.add(Traits(mine=False, rule_ok=False, permitted=True, share="no"))

    async def answer(app: FastAPI, method: str, path: str, wanted: UUID) -> tuple[int, str]:
        body: dict[str, Any] = {"json": {}} if method == "POST" else {}
        response = await api_request(app, method, path.format(id=wanted), **body)
        return response.status_code, response.text.replace(str(wanted), "ID")

    share_id = await world.share(hidden, "read", world.boss)
    asked = [("DELETE", "/api/v1/shares/{id}", share_id)]
    for (entity, target), (method, suffix) in itertools.product(
        ((DOC, hidden), (LINE, row), (DOC, None)), _FILE_ROUTES
    ):
        if target is None and method != "POST":
            continue  # An upload nothing claimed yet can only be finalized.
        file_id = await world.attach(entity, target, pending=method == "POST")
        path = f"/api/v1/resource/{entity}/attachments/{{id}}{suffix}"
        asked.append((method, path, file_id))
    adder = Caller("all", "all", "read")
    for who in (adder, Caller("all", "none", "read"), GUEST):
        app = world.app(who)
        for method, path, existing in asked:
            if who == adder and existing == asked[-1][2]:
                continue  # They may add documents, so the unclaimed upload is theirs to use.
            found = await answer(app, method, path, existing)
            unknown = await answer(app, method, path, uuid.uuid4())
            assert found == unknown, (who, method, path)
            assert found[0] == 404


async def test_a_write_share_covers_the_rows(world: World) -> None:
    """Their base fields can be edited, added to and removed; higher levels stay out of reach."""
    document_id, row_id = await world.add(
        Traits(mine=False, rule_ok=True, permitted=True, share="full")
    )
    app = world.app(GUEST)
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


async def test_a_write_share_leaves_read_only_tables_closed(world: World) -> None:
    """Its giver needs no ``write`` on such rows, so the share cannot open their files."""
    giver = Caller("all", "all", gap="row write")
    app = world.app(giver)
    document_id, row_id = await world.add(
        Traits(mine=False, rule_ok=True, permitted=True, share="no")
    )
    path = f"/api/v1/resource/{LINE}/{row_id}/attachments/uploads"
    file = {"filename": "x.txt", "size": 1, "content_type": "text/plain"}

    async def lock(read_only: bool) -> None:
        await world.admin.execute(
            "UPDATE meta.field SET read_only = $1 WHERE entity_key = $2 AND fieldname = 'lines'",
            read_only,
            DOC,
        )
        # Like a module sync: write models are kept per metadata version.
        await world.admin.execute("UPDATE meta.metadata_version SET version = version + 1")
        invalidate_all_cached()

    await lock(True)
    try:
        before = await api_request(app, "POST", path, json=file)
        assert before.status_code == 403, before.text
        given = await api_request(
            app,
            "POST",
            "/api/v1/shares",
            json={"entity_key": DOC, "document_id": str(document_id), "can_write": True},
        )
        assert given.status_code == 201, given.text
        for user in (app, world.app(GUEST)):
            after = await api_request(user, "POST", path, json=file)
            assert after.status_code == 403, after.text
            # The rows stay readable, and the document itself takes files.
            row = await api_request(user, "GET", f"/api/v1/resource/{LINE}/{row_id}")
            assert row.status_code == 200, row.text
            whole = f"/api/v1/resource/{DOC}/{document_id}/attachments/uploads"
            assert (await api_request(user, "POST", whole, json=file)).status_code == 201
    finally:
        await lock(False)


def _only(wanted: UUID) -> str:
    return urlencode({"filters": json.dumps({"field": "id", "op": "=", "value": str(wanted)})})


async def test_a_share_shows_what_the_basic_read_right_shows(world: World) -> None:
    """Permission level 0 of the document and its rows, in every view; nothing above it."""
    reader = Caller("all", "none")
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
        f"{DOC}?{_only(shared)}",
        f"{LINE}?{_only(row)}",
        f"{LINE}?{_only(row)}&fields=qty,cost",
        f"{DOC}/{shared}/timeline",
        f"{LINE}/{row}/timeline",
    )

    async def views(who: Caller) -> list[Any]:
        found = []
        for path in paths:
            response = await api_request(world.app(who), "GET", f"/api/v1/resource/{path}")
            assert response.status_code == 200, (path, response.text)
            found.append(response.json())
        return found

    by_role = await views(reader)
    await world.share(shared, "read")
    by_share = await views(GUEST)
    assert by_share == by_role
    assert by_share[0]["lines"][0]["qty"] == 7
    text = json.dumps(by_share)
    assert "hush" not in text
    assert '"cost"' not in text


async def test_the_share_right_counts_for_its_own_document(world: World) -> None:
    """Passing on, listing and revoking shares need the right on that very document."""
    mine, _ = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="full"))
    given, _ = await world.add(Traits(mine=False, rule_ok=True, permitted=True, share="read"))
    app = world.app(GUEST)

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
