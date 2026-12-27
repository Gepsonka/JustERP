"""``/api/v1/my-files``: the files of several modules on one page (issue #524).

The modules here are made up: the kernel knows no module that makes files.
"""

from __future__ import annotations

import asyncio
import os
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api import my_files
from erp_api.main import create_app
from erp_core import errors
from erp_core.controllers import ControllerRegistry
from erp_core.db import close_pool
from erp_core.deps import RequestContext, get_request_context
from erp_core.engine import EngineHandle
from erp_core.finished_files import FileContent, FileLink, FilePosition, FileSource, FinishedFile
from erp_core.hooks import HookRegistry
from erp_core.modules.errors import ModuleRegistrationError
from erp_core.modules.registration import BoundFiles
from erp_core.registries import EngineRegistries
from erp_core.testing import create_identity_user, delete_identity_user

ADMIN_DSN = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp")
PATH = "/api/v1/my-files"
NOON = datetime(2026, 5, 4, 12, 0, tzinfo=UTC)


@dataclass
class Shelf:
    """The files of one made-up module, all of them the caller's."""

    files: list[FinishedFile] = field(default_factory=list)
    broken: bool = False
    #: What the module does instead of answering with its files.
    answers: Callable[[EngineHandle], Awaitable[Any]] | None = None
    asked: list[tuple[Any, ...]] = field(default_factory=list)

    async def recent(
        self, engine: EngineHandle, *, language: str, before: FilePosition | None, limit: int
    ) -> Sequence[FinishedFile]:
        if self.broken:
            await engine.tx.connection.fetchval("SELECT $1::text::int", str(self.files[0].id))
        if self.answers is not None:
            answer: Sequence[FinishedFile] = await self.answers(engine)
            return answer
        self.asked.append((engine.user_id, language))
        found = [file for file in self.files if before is None or (file.made_at, file.id) < before]
        return sorted(found, key=lambda file: (file.made_at, file.id), reverse=True)[:limit]

    async def fetch(self, engine: EngineHandle, file_id: UUID) -> FileContent | FileLink:
        if file_id not in {file.id for file in self.files}:
            raise errors.NotFound("Unknown file")
        if self.files[0].id == file_id:
            return FileLink("https://files.example/1")
        return FileContent('Lista "á"\r\nX: 1.csv', "text/csv", b"a;b")

    async def repeat(self, engine: EngineHandle, file_id: UUID, *, language: str) -> None:
        self.asked.append((file_id, language))


def _file(minutes: int, **more: Any) -> FinishedFile:
    made_at = NOON + timedelta(minutes=minutes)
    return FinishedFile(uuid.uuid4(), made_at, f"File {minutes}", "ready", **more)


@dataclass
class Desk:
    """A person's session, with the files the modules have for them."""

    db: asyncpg.Connection
    tenant_id: UUID
    user_id: UUID
    shelves: dict[str, Shelf]

    async def ask(self, method: str, path: str, **more: Any) -> httpx.Response:
        app = create_app()
        app.state.engine_registries = EngineRegistries(
            controllers=ControllerRegistry(), hooks=HookRegistry(), files=self.shelves
        )
        app.dependency_overrides[get_request_context] = lambda: RequestContext(
            user_id=str(self.user_id),
            tenant_id=str(self.tenant_id),
            roles=("Tenant Admin",),
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, **more)

    async def kinds(self, path: str = PATH, **more: Any) -> list[str]:
        answer = await self.ask("GET", path, **more)
        assert answer.status_code == 200, answer.text
        return [item["kind"] for item in answer.json()["items"]]


@pytest_asyncio.fixture
async def desk() -> AsyncIterator[Desk]:
    db = await asyncpg.connect(ADMIN_DSN)
    tenant_id, user_id = uuid.uuid4(), uuid.uuid4()
    await create_identity_user(db, user_id, f"files-{user_id.hex}@test.example")
    await db.execute(
        "INSERT INTO core.tenant (id, name, slug) VALUES ($1, 'Files', $2)",
        tenant_id,
        f"files-{tenant_id.hex}",
    )
    await db.execute(
        'INSERT INTO core."user" (id, active_tenant_id) VALUES ($1, $2)', user_id, tenant_id
    )
    await db.execute(
        "WITH role AS (INSERT INTO core.role (tenant_id, name) VALUES ($1, 'Tenant Admin')"
        " RETURNING id) INSERT INTO core.user_role (tenant_id, user_id, role_id)"
        " SELECT $1, $2, id FROM role",
        tenant_id,
        user_id,
    )
    shelves = {"t524a": Shelf(), "t524b": Shelf()}
    for module in shelves:
        await db.execute(
            "INSERT INTO meta.tenant_module (tenant_id, module, state) VALUES ($1, $2, 'enabled')",
            tenant_id,
            module,
        )
    try:
        yield Desk(db, tenant_id, user_id, shelves)
    finally:
        await close_pool()
        for table in (
            "core.tenant_member",
            "core.user_module_profile",
            "core.module_profile",
            "core.user_role",
            "core.role",
            "meta.tenant_module",
        ):
            await db.execute(f"DELETE FROM {table} WHERE tenant_id = $1", tenant_id)  # noqa: S608
        await db.execute("DELETE FROM audit.change_log WHERE tenant_id = $1", tenant_id)
        await db.execute('DELETE FROM core."user" WHERE id = $1', user_id)
        await db.execute("DELETE FROM core.tenant WHERE id = $1", tenant_id)
        await delete_identity_user(db, user_id)
        await db.close()


@pytest.mark.db
async def test_the_files_of_all_modules_are_one_list(desk: Desk) -> None:
    first, second = desk.shelves.values()
    first.files = [_file(minutes) for minutes in (1, 3, 5)]
    second.files = [_file(minutes) for minutes in (2, 4)]
    # Made at the same moment: the page boundary must not lose one. The higher id
    # comes first, so the module asked first must not be the one with that.
    first.files[1] = replace(first.files[1], id=UUID(int=1))
    second.files.append(replace(first.files[1], id=UUID(int=2)))
    assert await desk.kinds() == ["File 5", "File 4", "File 3", "File 3", "File 2", "File 1"]

    seen: list[str] = []
    cursor: str | None = None
    for _ in range(10):
        params = {"limit": 1, **({"cursor": cursor} if cursor else {})}
        page = (await desk.ask("GET", PATH, params=params)).json()
        seen += [f"{item['module']}/{item['id']}" for item in page["items"]]
        cursor = page["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == len(set(seen)) == 6
    assert seen[2:4] == [f"t524b/{UUID(int=2)}", f"t524a/{UUID(int=1)}"]
    refused = await desk.ask("GET", PATH, params={"cursor": "bm9uc2Vuc2U="})
    assert refused.status_code == 400
    # Each module is asked for the person and in their language.
    await desk.ask("GET", PATH, headers={"accept-language": "hu"})
    assert first.asked[-1] == (desk.user_id, "hu")


@pytest.mark.db
async def test_a_file_shows_the_name_of_its_record_type(desk: Desk) -> None:
    desk.shelves["t524a"].files = [
        _file(
            2,
            entity_key="core.Company",
            document_id=UUID(int=7),
            name="May",
            format="csv",
            note="It has 5 of 7 records.",
            repeatable=True,
        ),
        _file(1, entity_key="gone.Entity"),
    ]
    answer = await desk.ask("GET", PATH, headers={"accept-language": "hu"})
    company, gone = answer.json()["items"]
    assert company["record_type"] == "Vállalat"
    assert (company["name"], company["format"], company["repeatable"]) == ("May", "csv", True)
    # Where it can be made again, and what to know about it.
    assert (company["entity_key"], company["document_id"]) == ("core.Company", str(UUID(int=7)))
    assert company["note"] == "It has 5 of 7 records."
    assert gone["record_type"] == "gone.Entity"


@pytest.mark.db
async def test_a_module_that_is_off_or_blocked_is_left_out(desk: Desk) -> None:
    for shelf in desk.shelves.values():
        shelf.files = [_file(1)]
    file = desk.shelves["t524a"].files[0]
    download = f"{PATH}/t524a/{file.id}/download"
    repeat = f"{PATH}/t524a/{file.id}/repeat"
    assert len(await desk.kinds()) == 2
    assert (await desk.ask("GET", download)).status_code == 200

    async def _closed() -> None:
        assert len(await desk.kinds()) == 1
        assert (await desk.ask("GET", download)).status_code == 404
        assert (await desk.ask("POST", repeat)).status_code == 404

    state = "UPDATE meta.tenant_module SET state = $1 WHERE tenant_id = $2 AND module = 't524a'"
    await desk.db.execute(state, "disabled", desk.tenant_id)
    await _closed()
    await desk.db.execute(state, "enabled", desk.tenant_id)
    profile = await desk.db.fetchval(
        "INSERT INTO core.module_profile (tenant_id, name, blocked_modules)"
        " VALUES ($1, 'No files', ARRAY['t524a']) RETURNING id",
        desk.tenant_id,
    )
    await desk.db.execute(
        "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id) VALUES ($1, $2, $3)",
        desk.tenant_id,
        desk.user_id,
        profile,
    )
    await _closed()


@pytest.mark.db
async def test_a_module_that_fails_takes_nothing_from_the_others(
    desk: Desk, caplog: pytest.LogCaptureFixture
) -> None:
    broken, whole = desk.shelves.values()
    broken.broken = True
    broken.files, whole.files = [_file(2)], [_file(1)]
    answer = await desk.ask("GET", PATH)
    assert answer.status_code == 200, answer.text
    assert answer.json()["incomplete"] is True
    assert [item["kind"] for item in answer.json()["items"]] == ["File 1"]
    assert "t524a" in caplog.text
    assert str(broken.files[0].id) not in caplog.text


async def _nothing(engine: EngineHandle) -> Any:
    return None


async def _no_zone(engine: EngineHandle) -> Any:
    return [replace(_file(3), made_at=datetime(2026, 5, 4, 12, 0))]  # noqa: DTZ001 - on purpose


async def _wrong_types(engine: EngineHandle) -> Any:
    return [_file(3), replace(_file(4), id=17)]  # type: ignore[arg-type]


async def _unknown_state(engine: EngineHandle) -> Any:
    return [replace(_file(3), state="melted")]  # type: ignore[arg-type]


async def _slow_query(engine: EngineHandle) -> Any:
    await engine.tx.connection.execute("SELECT pg_sleep(20)")


async def _slow_elsewhere(engine: EngineHandle) -> Any:
    await asyncio.sleep(20)


@pytest.mark.db
@pytest.mark.parametrize(
    "answers",
    [_nothing, _no_zone, _wrong_types, _unknown_state, _slow_query, _slow_elsewhere],
)
async def test_a_module_that_answers_wrong_or_late_takes_nothing_from_the_others(
    desk: Desk,
    monkeypatch: pytest.MonkeyPatch,
    answers: Callable[[EngineHandle], Awaitable[Any]],
) -> None:
    monkeypatch.setattr(my_files, "_PATIENCE_SECONDS", 0.5)
    odd, whole = desk.shelves.values()
    odd.answers = answers
    whole.files = [_file(1)]
    started = time.monotonic()
    answer = await desk.ask("GET", PATH)
    assert answer.status_code == 200, answer.text
    assert time.monotonic() - started < 10
    assert answer.json()["incomplete"] is True
    assert [item["kind"] for item in answer.json()["items"]] == ["File 1"]


@pytest.mark.db
async def test_what_a_module_sets_does_not_reach_the_others(desk: Desk) -> None:
    timeouts: list[str] = []

    async def _hurried(engine: EngineHandle) -> Any:
        await engine.tx.connection.execute("SET LOCAL statement_timeout = '1ms'")
        return []

    async def _next(engine: EngineHandle) -> Any:
        timeouts.append(
            await engine.tx.connection.fetchval("SELECT current_setting('statement_timeout')")
        )
        return []

    first, second = desk.shelves.values()
    first.answers, second.answers = _next, _next
    assert (await desk.ask("GET", PATH)).json()["incomplete"] is False
    first.answers = _hurried
    assert (await desk.ask("GET", PATH)).json()["incomplete"] is False
    assert timeouts[0] == timeouts[1] == timeouts[2] != "1ms"


@pytest.mark.db
async def test_a_file_is_fetched_from_its_module(desk: Desk) -> None:
    shelf = desk.shelves["t524a"]
    shelf.files = [_file(2), _file(1)]
    link = await desk.ask("GET", f"{PATH}/t524a/{shelf.files[0].id}/download")
    assert link.json() == {"url": "https://files.example/1"}
    kept = await desk.ask("GET", f"{PATH}/t524a/{shelf.files[1].id}/download")
    assert kept.content == b"a;b"
    # A name cannot add a header or end the quotes.
    assert kept.headers["content-disposition"] == 'attachment; filename="Lista _____X: 1.csv"'
    assert "x" not in kept.headers
    for module, file_id in (("t524a", uuid.uuid4()), ("t524b", shelf.files[0].id), ("x", NOON)):
        missing = await desk.ask("GET", f"{PATH}/{module}/{file_id}/download")
        assert missing.status_code == (422 if module == "x" else 404), missing.text

    again = await desk.ask(
        "POST", f"{PATH}/t524a/{shelf.files[1].id}/repeat", headers={"accept-language": "hu"}
    )
    assert again.status_code == 204, again.text
    assert shelf.asked[-1] == (shelf.files[1].id, "hu")


def test_a_module_offers_its_files_once() -> None:
    sink: dict[str, FileSource] = {}
    files = BoundFiles("t524a", sink)
    source = Shelf()
    files.provide(source)
    assert sink == {"t524a": source}
    with pytest.raises(ModuleRegistrationError, match="twice"):
        files.provide(source)
