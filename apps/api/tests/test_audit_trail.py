"""Every resource API write path leaves its audit rows (issue #357, ARCHITECTURE.md §19).

The audit trail is the kernel's after-write hook now, not a trigger. Over
the scratch ``t28.Order`` / ``t28.OrderLine`` entities of the timeline
suite, each write path of the resource API (create with child rows,
update, submit, cancel, amend with its copied children, delete, bulk
create and update) is checked for its ``audit.change_log`` rows, their
actor (the request user) and their request id (the ``X-Request-ID``
header, echoed in the response, or a minted one).
"""

from __future__ import annotations

import uuid
from typing import Any
from uuid import UUID

import asyncpg
import pytest
from test_timeline import (
    PARENT,
    _app_for,
    _close_engine_pool,  # noqa: F401 autouse fixture of the timeline suite
    _request,
)
from test_timeline import timeline_seed as audit_seed  # noqa: F401 the timeline suite's fixture

pytestmark = pytest.mark.db


async def _log(admin: asyncpg.Connection, tenant_id: UUID, request_id: str) -> list[Any]:
    rows: list[Any] = await admin.fetch(
        "SELECT entity, document_id, action, actor FROM audit.change_log"
        " WHERE tenant_id = $1 AND request_id = $2 ORDER BY created_at, id",
        tenant_id,
        request_id,
    )
    return rows


def _rid() -> str:
    return f"req-{uuid.uuid4().hex}"


async def test_lifecycle_and_child_rows_are_audited_with_actor_and_request(
    audit_seed: dict[str, Any],  # noqa: F811 the imported fixture
) -> None:
    admin = audit_seed["admin"]
    member = audit_seed["member"]
    tenant_id, user_id = member["tenant_id"], member["user_id"]
    app = _app_for(member, ("Tenant Admin",))

    rid = _rid()
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}",
        json={
            "title": "Audited",
            "lines": [{"item_code": "A", "qty": 1}, {"item_code": "B", "qty": 2}],
        },
        headers={"X-Request-ID": rid},
    )
    assert created.status_code == 201, created.text
    assert created.headers["X-Request-ID"] == rid
    doc = created.json()
    log = await _log(admin, tenant_id, rid)
    assert {(row["entity"], row["action"]) for row in log} == {
        ("t28.shop_order", "insert"),
        ("t28.order_line", "insert"),
    }
    assert [row["entity"] for row in log].count("t28.order_line") == 2
    assert {row["actor"] for row in log} == {user_id}
    assert UUID(doc["id"]) in {row["document_id"] for row in log}

    rid = _rid()
    updated = await _request(
        app,
        "PATCH",
        f"/api/v1/resource/{PARENT}/{doc['id']}",
        json={"title": "Audited again", "version": doc["version"]},
        headers={"X-Request-ID": rid},
    )
    assert updated.status_code == 200, updated.text
    assert [(row["entity"], row["action"]) for row in await _log(admin, tenant_id, rid)] == [
        ("t28.shop_order", "update")
    ]

    version = updated.json()["version"]
    for action in ("submit", "cancel"):
        rid = _rid()
        response = await _request(
            app,
            "POST",
            f"/api/v1/resource/{PARENT}/{doc['id']}/actions/{action}",
            json={"version": version},
            headers={"X-Request-ID": rid},
        )
        assert response.status_code == 200, response.text
        version = response.json()["version"]
        log = await _log(admin, tenant_id, rid)
        assert ("t28.shop_order", "update") in {(row["entity"], row["action"]) for row in log}
        assert {row["actor"] for row in log} == {user_id}

    # Amend copies the child rows with one INSERT ... SELECT (a raw write).
    rid = _rid()
    amended = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/{doc['id']}/actions/amend",
        json={"version": version},
        headers={"X-Request-ID": rid},
    )
    assert amended.status_code == 200, amended.text
    log = await _log(admin, tenant_id, rid)
    amended_id = UUID(amended.json()["id"])
    assert ("t28.shop_order", "insert", amended_id) in {
        (row["entity"], row["action"], row["document_id"]) for row in log
    }
    assert [(row["entity"], row["action"]) for row in log].count(("t28.order_line", "insert")) == 2

    rid = _rid()
    deleted = await _request(
        app,
        "DELETE",
        f"/api/v1/resource/{PARENT}/{amended_id}",
        json={"version": amended.json()["version"]},
        headers={"X-Request-ID": rid},
    )
    assert deleted.status_code == 204, deleted.text
    log = await _log(admin, tenant_id, rid)
    assert ("t28.shop_order", "delete", amended_id) in {
        (row["entity"], row["action"], row["document_id"]) for row in log
    }
    assert [(row["entity"], row["action"]) for row in log].count(("t28.order_line", "delete")) == 2


async def test_bulk_create_and_update_audit_every_document(
    audit_seed: dict[str, Any],  # noqa: F811 the imported fixture
) -> None:
    admin = audit_seed["admin"]
    member = audit_seed["member"]
    tenant_id = member["tenant_id"]
    app = _app_for(member, ("Tenant Admin",))

    rid = _rid()
    created = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/bulk",
        json={"mode": "create", "items": [{"title": f"Bulk {index}"} for index in range(5)]},
        headers={"X-Request-ID": rid},
    )
    assert created.status_code == 201, created.text
    items = created.json()["items"]
    log = await _log(admin, tenant_id, rid)
    assert {row["document_id"] for row in log if row["action"] == "insert"} == {
        UUID(item["id"]) for item in items
    }

    rid = _rid()
    updated = await _request(
        app,
        "POST",
        f"/api/v1/resource/{PARENT}/bulk",
        json={
            "mode": "update",
            "items": [
                {"id": item["id"], "version": item["version"], "title": "Bulk edited"}
                for item in items
            ],
        },
        headers={"X-Request-ID": rid},
    )
    assert updated.status_code == 200, updated.text
    log = await _log(admin, tenant_id, rid)
    assert sorted(row["document_id"] for row in log if row["action"] == "update") == sorted(
        UUID(item["id"]) for item in items
    )


async def test_request_id_is_minted_when_missing_or_unsafe(
    audit_seed: dict[str, Any],  # noqa: F811 the imported fixture
) -> None:
    admin = audit_seed["admin"]
    member = audit_seed["member"]
    app = _app_for(member, ("Tenant Admin",))

    for headers in ({}, {"X-Request-ID": "bad id; drop table"}):
        response = await _request(
            app, "POST", f"/api/v1/resource/{PARENT}", json={"title": "Minted"}, headers=headers
        )
        assert response.status_code == 201, response.text
        minted = response.headers["X-Request-ID"]
        assert minted != headers.get("X-Request-ID")
        assert len(minted) == 32
        rows = await _log(admin, member["tenant_id"], minted)
        assert [(row["entity"], row["action"]) for row in rows] == [("t28.shop_order", "insert")]
