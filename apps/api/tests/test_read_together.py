"""Documents read together are what each of them reads alone (issue #535).

For every kind of caller of :mod:`access_world` (role grants, record rules, User
Permissions, shares, field levels, rights on the rows alone), and for a service
account with a limit. What is in the documents is compared with the lists too,
which find it with queries of their own.
"""

from __future__ import annotations

import itertools
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

import pytest
import pytest_asyncio
from access_world import (
    ADMIN,
    DOC,
    DOCS_ONLY,
    EVERYTHING,
    GAPS,
    GRANTS,
    LINE,
    NARROWED,
    ON_OFF,
    Caller,
    Session,
    Share,
    Traits,
    World,
    grant,
    open_world,
    reads,
)
from account_world import CUSTOMER, ITEM, ORDER, account_world
from erp_api.resource import read
from erp_api.resource.read import list_documents, read_document, read_documents
from erp_core import errors
from erp_core.controllers import ControllerRegistry
from erp_core.db import engine_transaction_for
from erp_core.engine import EngineHandle
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.permissions import PermissionStore
from erp_core.registries import EngineRegistries
from erp_core.service_accounts import load_account_access
from erp_core.services import get_service_registry
from erp_core.testing.queries import logged_queries
from pilot_fixture import create

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[World]:
    async with open_world() as made:
        yield made


async def _together(
    engine: EngineHandle, entity: str, ids: Sequence[UUID], *, max_rows: int | None = None
) -> list[dict[str, Any]]:
    pages = [page async for page in read_documents(engine, entity, ids, max_rows=max_rows)]
    assert all(pages), "an empty page"
    return [document for page in pages for document in page]


async def _listed(session: Session, entity: str, name: str, ids: Sequence[UUID]) -> dict[str, Any]:
    """The documents or rows with one of these ids in ``name``, as a list shows them."""
    page = await list_documents(
        session.engine,
        entity,
        filters=json.dumps({"field": name, "op": "in", "value": [str(item) for item in ids]}),
        fields=None,
        order_by=None,
        limit=200,
        cursor=None,
    )
    return {item["id"]: item for item in page["items"]}


async def _compare(session: Session, ids: Sequence[UUID]) -> list[dict[str, Any]]:
    """Read every document alone and those that open together; return the latter."""
    alone = [(item, await session.answer(read_document(session.engine, DOC, item))) for item in ids]
    opened = [item for item, (status, _) in alone if status == 200]
    together = await session.answer(_together(session.engine, DOC, opened))
    if opened:
        assert together == (200, [document for _, (status, document) in alone if status == 200])
    for item, (status, error) in alone:
        if status == 200:
            continue
        # One closed document closes them all, with what it says on its own.
        mixed = [*opened[:2], item, *opened[2:]]
        refused, why = await session.answer(_together(session.engine, DOC, mixed))
        assert (refused, str(why), why.code) == (status, str(error), error.code)
    return together[1] if opened else []


async def test_every_reader_sees_the_same_together(world: World) -> None:
    callers = [
        *(Caller(reading, "none", *how) for reading, how in itertools.product(GRANTS, NARROWED)),
        *(Caller("all", "all", gap=gap) for gap in GAPS),
    ]
    for (permission, shared), user in world.users.items():
        shares: tuple[Share, ...] = ("no", "read") if shared else ("no",)
        kinds = [Traits(*parts) for parts in itertools.product(ON_OFF, ON_OFF, ON_OFF, shares)]
        made = {kind: (await world.add(kind, user))[0] for kind in kinds}
        # One with more rows, in another order than they were written, and one without.
        several, bare = list(made.values())[:2]
        for qty, idx in ((30, 3), (20, 2)):
            await world.admin.execute(
                "INSERT INTO t415m.line (tenant_id, parent_id, parent_field, qty, idx, owner_id)"
                " VALUES ($1, $2, 'lines', $3, $4, $5)",
                world.tenant_id,
                several,
                qty,
                idx,
                user,
            )
        await world.admin.execute("DELETE FROM t415m.line WHERE parent_id = $1", bare)
        for who in (who for who in callers if who.permission == permission):
            async with world.session(who.role, user) as session:
                together = await _compare(session, list(made.values()))
                seen = {UUID(document["id"]): document for document in together}
                assert set(seen) == {made[kind] for kind in kinds if reads(kind, who)}, who
                # Without a role that reads any, a document that is not shared is forbidden.
                closed = [item for item in made.values() if item not in seen]
                for item in closed[:1]:
                    status, _ = await session.answer(_together(session.engine, DOC, [item]))
                    assert status == (403 if who.read == "none" else 404), who
                if not seen:
                    continue
                listed = await _listed(session, DOC, "id", list(seen))
                for kind in (kind for kind in kinds if made[kind] in seen):
                    document = dict(seen[made[kind]])
                    rows = document.pop("lines")
                    assert document == {
                        name: value
                        for name, value in listed[document["id"]].items()
                        if name != "lines"
                    }
                    assert "secret" not in document
                    if made[kind] == several:
                        assert [row.get("qty") for row in rows][-2:] in ([20, 30], [None, None])
                        assert len(rows) == 3
                    elif made[kind] == bare:
                        assert rows == []
                    else:
                        assert len(rows) == 1
                    # A share opens the fields of the rows, too, and of its own document only.
                    may_see_rows = who.gap != "row read" and who.read != "none"
                    for row in rows:
                        assert row["parent_id"] == document["id"]
                        assert ("qty" in row) == (may_see_rows or kind.share != "no"), (who, kind)
                        assert "cost" not in row


async def test_documents_without_a_right_on_their_rows(world: World) -> None:
    ids = [
        (await world.add(Traits(mine=False, rule_ok=True, permitted=True, share=share)))[0]
        for share in ("no", "read")
    ]
    async with world.session(DOCS_ONLY, world.user) as session:
        plain, shared = await _compare(session, ids)
        assert "qty" not in plain["lines"][0]
        assert shared["lines"][0]["qty"] == 7


async def test_a_share_opens_the_fields_of_its_own_document_only(world: World) -> None:
    role = "T415 level 1 only"
    await grant(world.admin, DOC, role, "read", level=1)
    invalidate_all_cached()
    ids = [
        (await world.add(Traits(mine=False, rule_ok=True, permitted=True, share=share)))[0]
        for share in ("no", "read")
    ]
    async with world.session(role, world.user) as session:
        plain, shared = await _compare(session, ids)
        assert "tag" not in plain
        assert "lines" not in plain
        assert shared["tag"] == "ok"
        assert len(shared["lines"]) == 1


@asynccontextmanager
async def _file_fields(world: World) -> AsyncIterator[None]:
    """Documents have files at level 0 and a picture at level 1, for the length of the block."""
    await world.admin.executemany(
        "INSERT INTO meta.field"
        " (entity_key, fieldname, module, fieldtype, label, storage, permlevel)"
        " VALUES ($1, $2, 't415m', $3, $2, 'virtual', $4)",
        [(DOC, "files", "attachment", 0), (DOC, "scan", "image", 1)],
    )
    await _changed_metadata(world)
    try:
        yield
    finally:
        await world.admin.execute(
            "DELETE FROM meta.field WHERE entity_key = $1 AND fieldname IN ('files', 'scan')", DOC
        )
        await _changed_metadata(world)


async def _changed_metadata(world: World) -> None:
    await world.admin.execute("UPDATE meta.metadata_version SET version = version + 1")
    invalidate_all_cached()


async def test_files_and_pictures_follow_the_level_of_their_field(world: World) -> None:
    role = "T415 level 1 only"
    await grant(world.admin, DOC, role, "read", level=1)
    ids = [
        (await world.add(Traits(mine=False, rule_ok=True, permitted=True, share=share)))[0]
        for share in ("no", "read")
    ]
    held: dict[str, list[str]] = {"files": [], "scan": []}
    for document_id, name in itertools.product(ids, held):
        file_id = await world.attach(DOC, document_id)
        await world.admin.execute(
            "UPDATE core.attachment SET field_name = $2 WHERE id = $1", file_id, name
        )
        held[name].append(str(file_id))
    async with _file_fields(world):
        async with world.session(ADMIN, world.boss) as session:
            for number, document in enumerate(await _compare(session, ids)):
                assert document["files"] == [held["files"][number]]
                assert document["scan"] == held["scan"][number]
        async with world.session(EVERYTHING.role, world.user) as session:
            for number, document in enumerate(await _compare(session, ids)):
                assert document["files"] == [held["files"][number]]
                assert "scan" not in document
        # Without level 0 only the shared document shows its files.
        async with world.session(role, world.user) as session:
            plain, shared = await _compare(session, ids)
            assert "files" not in plain
            assert shared["files"] == [held["files"][1]]


async def test_the_order_asked_for_and_no_document_twice(world: World) -> None:
    kind = Traits(mine=True, rule_ok=True, permitted=True, share="no")
    ids = sorted([(await world.add(kind))[0] for _ in range(3)], reverse=True)
    async with world.session(EVERYTHING.role, world.user) as session:
        read = await _together(session.engine, DOC, [*ids, ids[0]])
        assert [document["id"] for document in read] == [str(item) for item in ids]
        assert await _together(session.engine, DOC, []) == []
        # Modules also pass an id as a document has it, which is text.
        as_text: list[Any] = [document["id"] for document in read]
        assert await _together(session.engine, DOC, as_text) == read
        assert await read_document(session.engine, DOC, as_text[0]) == read[0]
    # Nothing asked for is nothing refused, whoever asks.
    async with world.session("T415 nobody", world.boss) as session:
        with pytest.raises(errors.PermissionDenied):
            await _together(session.engine, DOC, ids)
        assert await _together(session.engine, DOC, []) == []


async def test_pages_are_cut_by_the_number_of_rows(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    kind = Traits(mine=True, rule_ok=True, permitted=True, share="no")
    ids = [(await world.add(kind))[0] for _ in range(5)]
    for number in range(4):  # the third document has five rows, the others one
        await world.admin.execute(
            "INSERT INTO t415m.line (tenant_id, parent_id, parent_field, qty, idx, owner_id)"
            " VALUES ($1, $2, 'lines', 1, $3, $4)",
            world.tenant_id,
            ids[2],
            number + 1,
            world.user,
        )

    async def sizes() -> list[int]:
        async with world.session(EVERYTHING.role, world.user) as session:
            pages = [page async for page in read_documents(session.engine, DOC, ids)]
        assert [document["id"] for page in pages for document in page] == [str(i) for i in ids]
        assert [len(document["lines"]) for page in pages for document in page] == [1, 1, 5, 1, 1]
        return [len(page) for page in pages]

    assert await sizes() == [5]
    monkeypatch.setattr(read, "ROWS_PER_PAGE", 2)
    assert await sizes() == [2, 1, 2]
    monkeypatch.setattr(read, "ROWS_PER_PAGE", 20)
    monkeypatch.setattr(read, "DOCUMENTS_PER_PAGE", 3)
    assert await sizes() == [3, 2]
    async with world.session(EVERYTHING.role, world.user) as session:
        with pytest.raises(errors.ValidationError):  # the limit is for all pages together
            await _together(session.engine, DOC, ids, max_rows=8)


@pytest.mark.parametrize("change", ["edited", "deleted"])
async def test_a_later_page_shows_a_document_as_it_is_by_then(
    world: World, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """Its fields and its rows belong together, though an earlier page took long."""
    kind = Traits(mine=True, rule_ok=True, permitted=True, share="no")
    first, second = [(await world.add(kind))[0] for _ in range(2)]
    monkeypatch.setattr(read, "ROWS_PER_PAGE", 1)
    async with world.session(EVERYTHING.role, world.user) as session:
        pages = read_documents(session.engine, DOC, [first, second])
        [before] = await anext(pages)
        assert before["id"] == str(first)
        if change == "deleted":
            for table, column in (("line", "parent_id"), ("doc", "id")):
                await world.admin.execute(
                    f"UPDATE t415m.{table} SET deleted_at = now()"  # noqa: S608 a table above
                    f" WHERE {column} = $1",
                    second,
                )
            with pytest.raises(errors.NotFound):
                await anext(pages)
            return
        await world.admin.execute(
            "UPDATE t415m.doc SET version = version + 1 WHERE id = $1", second
        )
        await world.admin.execute("UPDATE t415m.line SET qty = 77 WHERE parent_id = $1", second)
        [after] = await anext(pages)
        assert after["version"] == before["version"] + 1
        assert [float(line["qty"]) for line in after["lines"]] == [77]


async def test_too_many_rows_are_refused_before_they_are_read(world: World) -> None:
    kind = Traits(mine=True, rule_ok=True, permitted=True, share="no")
    ids = [(await world.add(kind))[0] for _ in range(4)]
    async with world.session(EVERYTHING.role, world.user) as session:
        assert len(await _together(session.engine, DOC, ids, max_rows=4)) == 4
        async with logged_queries(session.engine.tx.connection) as queries:
            with pytest.raises(errors.ValidationError) as refused:
                await _together(session.engine, DOC, ids, max_rows=2)
        assert refused.value.code == "too_many_rows"
        about_rows = [query.sql for query in queries if LINE.lower() in query.sql.replace('"', "")]
        assert len(about_rows) == 1
        assert "count(*)" in about_rows[0]
    # Whoever may not see the table does not learn from the limit how long it is.
    role = "T415 no table"
    await grant(world.admin, DOC, role, "read", level=1)
    async with world.session(role, world.user) as session:
        for document in await _together(session.engine, DOC, ids, max_rows=0):
            assert "lines" not in document


async def test_an_account_reads_together_what_it_reads_alone() -> None:
    """The scopes and limits of a service account hold for each document."""
    with pytest.MonkeyPatch.context() as patched:
        async with account_world(patched) as shop:
            person, mine = shop.person(), shop.shop["masters"]["customer"]["id"]
            other = await create(person, CUSTOMER, {"customer_name": "Other Ltd"})
            orders = [
                UUID((await create(person, ORDER, shop.order_values(customer=customer)))["id"])
                for customer in (mine, other["id"], mine)
            ]
            account = await shop.account(
                [{"entity": entity, "actions": ["read"]} for entity in (ORDER, CUSTOMER, ITEM)],
                limits=[{"entity": CUSTOMER, "values": [mine]}],
            )
            access = await load_account_access(
                shop.admin,
                tenant_id=shop.tenant_id,
                user_id=UUID(account.user_id),
                secret_id=uuid.UUID(account.secret_id),
            )
            registries = EngineRegistries(
                controllers=ControllerRegistry(),
                hooks=HookRegistry(),
                services=get_service_registry(),
            )
            async with engine_transaction_for(
                user_id=account.user_id, tenant_id=str(shop.tenant_id), principal_type="service"
            ) as tx:
                engine = EngineHandle(
                    tx=tx,
                    registries=registries,
                    tenant_id=shop.tenant_id,
                    user_id=UUID(account.user_id),
                    permissions=PermissionStore(account=access),
                )
                first, hidden, third = orders
                alone = [await read_document(engine, ORDER, item) for item in (first, third)]
                assert await _together(engine, ORDER, [first, third]) == alone
                assert all(document["lines"] for document in alone)
                for ids in ([hidden], orders):
                    with pytest.raises(errors.NotFound):
                        await _together(engine, ORDER, ids)
