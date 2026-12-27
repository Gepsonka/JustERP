"""What the API answers to a form whose save got lost and whose right is gone (issue #538).

The tests of the form talk to a stub (``apps/web/src/test/writeBackend.ts``), which
takes these answers from ``apps/web/src/test/serverAnswers.json``. Here the real API
is asked for the same ones: a stub that has drifted from it hides faults.

After a change of the API that is meant, write the file anew and look at the diff:
``UPDATE_SERVER_ANSWERS=1 pytest apps/api/tests/test_form_answers.py``.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import pytest_asyncio
from access_world import DOC, LINE, Caller, Traits, World, grant, open_world
from erp_core.kernel.stored_answers import forget_erased_answers
from erp_core.metadata.compiler import invalidate_all_cached
from fastapi import FastAPI
from pilot_fixture import api_request

pytestmark = [pytest.mark.db, pytest.mark.asyncio(loop_scope="module")]

ANSWERS = Path(__file__).parents[3] / "apps/web/src/test/serverAnswers.json"
PATH = f"/api/v1/resource/{DOC}"
OPEN = Traits(mine=False, rule_ok=True, permitted=True, share="no")

#: What takes the right away: nothing, a record rule, the share, the role's grant. With
#: the last two, the right to read goes as well: for this record, or for the whole type.
CAUSES = ("none", "rule", "share", "role", "hidden", "closed")


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def world() -> AsyncIterator[World]:
    async with open_world() as made:
        yield made


async def _role(world: World, *rights: str) -> str:
    """A role of its own with these rights on documents and rows."""
    role = f"T538 {uuid4().hex[:8]}"
    for entity in (DOC, LINE):
        await grant(world.admin, entity, role, *rights)
    invalidate_all_cached()
    return role


async def _open_to_write(world: World, cause: str) -> tuple[FastAPI, UUID, list[str]]:
    """Somebody who may change a document with two rows, for now."""
    if cause == "share":
        # Without a role that reads, nobody gets as far as the form.
        who: Caller | str = Caller("all", "none")
    elif cause == "rule":
        who = Caller("all", "all", rule="write")
    elif cause == "hidden":
        who = Caller("all", "all", rule="both")
    else:
        who = await _role(world, "read", "write", "create")
    document_id, _ = await world.add(
        Traits(mine=False, rule_ok=True, permitted=True, share="full") if cause == "share" else OPEN
    )
    app = world.app(who)
    path = f"{PATH}/{document_id}"
    version = (await api_request(app, "GET", path)).json()["version"]
    rows = {"version": version, "lines": [{"qty": 1}, {"qty": 2}]}
    made = await api_request(app, "PATCH", path, json=rows)
    assert made.status_code == 200, made.text
    return app, document_id, [row["id"] for row in made.json()["lines"]]


async def _take_away(world: World, cause: str, document_id: UUID, app: FastAPI) -> None:
    if cause in ("rule", "hidden"):
        await world.admin.execute("UPDATE t415m.doc SET tag = 'off' WHERE id = $1", document_id)
    elif cause == "share":
        await world.admin.execute(
            "UPDATE core.doc_share SET can_write = false WHERE document_id = $1", document_id
        )
    elif cause in ("role", "closed"):
        await _take_from_roles(world, "write")
        if cause == "closed":
            await _take_from_roles(world, "read")
            # A share of any other document would still open the type.
            await world.admin.execute("DELETE FROM core.doc_share WHERE entity_key = $1", DOC)
    invalidate_all_cached()


async def _take_from_roles(world: World, right: str) -> None:
    await world.admin.execute(
        f"UPDATE meta.permission SET can_{right} = false WHERE role LIKE 'T538 %'"  # noqa: S608
    )
    invalidate_all_cached()


def _told(answer: httpx.Response, names: Mapping[str, str]) -> dict[str, Any]:
    """Status and content of a refusal; of a success only the status."""
    if answer.is_success:
        return {"status": answer.status_code}
    text = answer.text
    for name, value in names.items():
        text = text.replace(value, f"{{{name}}}")
    body = json.loads(text)
    # Its own for each request.
    for name in ("instance", "request_id", "trace_id"):
        body.pop(name, None)
    return {"status": answer.status_code, "body": body}


def _fields(meta: dict[str, Any]) -> set[str]:
    return {
        field["name"]
        for field in meta["fields"]
        if not field.get("read_only") and field["type"] != "computed"
    }


def _listed(names: list[str], every: set[str]) -> Any:
    """``"every"`` stands for all fields that somebody with the right could change."""
    return "every" if names and set(names) == every else names


async def _stored(world: World, cause: str) -> dict[str, Any]:
    app, document_id, _ = await _open_to_write(world, cause)
    path = f"{PATH}/{document_id}"
    every = _fields((await api_request(app, "GET", f"/api/v1/meta/{DOC}")).json())
    before = (await api_request(app, "GET", path)).json()["version"]
    first = {"Idempotency-Key": uuid4().hex}
    change = {"note": "first", "version": before}
    saved = await api_request(app, "PATCH", path, json=change, headers=first)
    assert saved.status_code == 200, saved.text
    await _take_away(world, cause, document_id, app)

    names = {"key": first["Idempotency-Key"], "record": str(document_id), "entity": DOC}

    async def patch(headers: dict[str, str] | None = None, **content: Any) -> dict[str, Any]:
        answer = await api_request(app, "PATCH", path, json=content, headers=headers or {})
        return _told(answer, names)

    replayed = await api_request(app, "PATCH", path, json=change, headers=first)
    if replayed.is_success:
        assert replayed.headers["Idempotent-Replay"] == "true"
        assert replayed.json()["note"] == "first"
        assert replayed.json()["version"] == saved.json()["version"]
    now = saved.json()["version"]
    meta = await api_request(app, "GET", f"/api/v1/meta/{DOC}")
    rights = await api_request(app, "GET", f"{path}/rights")
    return {
        "rights": {
            "write": rights.json()["write"],
            "read_only_fields": _listed(rights.json()["read_only_fields"], every),
        }
        if rights.is_success
        else _told(rights, names),
        "metadata": {
            "write": meta.json()["caller_rights"]["write"],
            "caller_read_only_fields": _listed(meta.json()["caller_read_only_fields"], every),
        }
        if meta.is_success
        else _told(meta, names),
        "read": _told(await api_request(app, "GET", path), names),
        "same_again": _told(replayed, names),
        "other_with_the_key": await patch(first, note="second", version=before),
        "change_of_an_old_version": await patch(note="second", version=before),
        "change": await patch(note="second", version=now),
    }


async def _new(world: World) -> dict[str, Any]:
    """Of a new record: the right to create goes."""
    await world.admin.execute(
        "UPDATE meta.entity SET naming_rule = $2::jsonb WHERE key = $1",
        DOC,
        json.dumps({"series": "D-.#####"}),
    )
    invalidate_all_cached()
    app = world.app(await _role(world, "read", "write", "create"))
    first = {"Idempotency-Key": uuid4().hex}
    made = await api_request(app, "POST", PATH, json={"note": "first"}, headers=first)
    assert made.status_code == 201, made.text
    await _take_from_roles(world, "create")
    names = {"key": first["Idempotency-Key"], "entity": DOC}
    again = await api_request(app, "POST", PATH, json={"note": "first"}, headers=first)
    assert again.json()["id"] == made.json()["id"]
    other = await api_request(app, "POST", PATH, json={"note": "second"}, headers=first)
    another = await api_request(app, "POST", PATH, json={"note": "second"})
    return {
        "same_again": _told(again, names),
        "other_with_the_key": _told(other, names),
        "create": _told(another, names),
    }


async def _gone(world: World, cause: str) -> dict[str, Any]:
    """The change is stored, and then an anonymization empties the record and the answer."""
    app, document_id, _ = await _open_to_write(world, cause)
    path = f"{PATH}/{document_id}"
    before = (await api_request(app, "GET", path)).json()["version"]
    first = {"Idempotency-Key": uuid4().hex}
    change = {"note": "first", "version": before}
    saved = await api_request(app, "PATCH", path, json=change, headers=first)
    assert saved.status_code == 200, saved.text
    async with world.admin.transaction():
        await world.admin.execute(
            "UPDATE t415m.doc SET note = NULL, version = version + 1 WHERE id = $1", document_id
        )
        erased = {DOC: [document_id]}
        assert await forget_erased_answers(
            world.admin, tenant_id=world.tenant_id, records=erased
        ), "no answer was emptied"
    await _take_away(world, cause, document_id, app)
    names = {"key": first["Idempotency-Key"], "record": str(document_id), "entity": DOC}
    again = await api_request(app, "PATCH", path, json=change, headers=first)
    other = {"note": "second", "version": before}
    later = {"note": "second", "version": saved.json()["version"]}
    return {
        "same_again": _told(again, names),
        "other_with_the_key": _told(
            await api_request(app, "PATCH", path, json=other, headers=first), names
        ),
        "change_of_the_version_it_made": _told(
            await api_request(app, "PATCH", path, json=later), names
        ),
    }


async def _rows(world: World) -> dict[str, list[str]]:
    """Which rows a change leaves: those it names, in its order, and new ones without an id."""
    app, document_id, (first, second) = await _open_to_write(world, "none")
    path = f"{PATH}/{document_id}"
    version = (await api_request(app, "GET", path)).json()["version"]
    third = await api_request(
        app,
        "PATCH",
        path,
        json={"version": version, "lines": [{"id": first}, {"id": second}, {"qty": 3}]},
    )
    names = dict(zip([row["id"] for row in third.json()["lines"]], "123", strict=True))
    sent = [{"id": names_id} for names_id in reversed(names) if names[names_id] != "1"]
    after = await api_request(
        app,
        "PATCH",
        path,
        json={"version": third.json()["version"], "lines": [*sent, {"qty": 4}]},
    )
    assert after.status_code == 200, after.text
    return {
        "before": list(names.values()),
        "sent": [*(names[row["id"]] for row in sent), "without id"],
        "after": [names.get(row["id"], "new") for row in after.json()["lines"]],
    }


async def test_the_stub_of_the_forms_answers_like_the_api(world: World) -> None:
    answers = {
        "stored": {cause: await _stored(world, cause) for cause in CAUSES},
        "new": await _new(world),
        "gone": {cause: await _gone(world, cause) for cause in ("none", "hidden", "closed")},
        "rows": await _rows(world),
    }
    if os.environ.get("UPDATE_SERVER_ANSWERS"):
        ANSWERS.write_text(json.dumps(answers, indent=2, ensure_ascii=False) + "\n")
    assert json.loads(ANSWERS.read_text()) == answers
