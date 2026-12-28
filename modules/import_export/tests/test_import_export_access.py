"""Who may export, import and see a transfer job (issue #492).

Exporting needs the ``export`` right, importing the rights a save needs, and
a job belongs to the person who made it. The rights are checked again when an
import runs and when a finished file is fetched. :data:`EXPORTS` states which
shipped role exports what; every one of them is tried on every record type.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import AsyncIterator
from fnmatch import fnmatch
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
import scratch
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.sdk.files import read_at_once
from erp_import_export import service
from fastapi import FastAPI
from test_import_export_transfer import (
    ADMIN_DSN,
    CSV_TWO_ROWS,
    EXPORT,
    IMPORT,
    WIDGET,
    _app_for,
    _close_engine_pool,  # noqa: F401 autouse fixture of the transfer suite
    _request,
    _upload,
    _widget_count,
    seed,  # noqa: F401 the transfer suite's fixture
)

pytestmark = pytest.mark.db

DOCS = f"/api/v1/resource/{WIDGET}"
MAPPING = {"Widget name": "widget_name", "Email": "email", "Status": "status"}

#: What each shipped role may export. The "User" roles, the Director and Bank
#: Reconciliation work with records one by one and take no file along.
EXPORTS: dict[str, tuple[str, ...]] = {
    "Tenant Admin": ("*",),
    "Administrator": ("masterdata.*", "exchange_rates.*"),
    "System Manager": ("masterdata.*", "exchange_rates.*"),
    "Sales Manager": ("crm.*", "sales.*", "reporting.*"),
    "Accounts Manager": ("accounting.*", "exchange_rates.*"),
    "Stock Manager": ("inventory.*", "labels.*"),
    "Purchase Manager": ("purchasing.*",),
    "Invoicing Manager": ("invoicing.*",),
    "Payments Manager": ("payments.*",),
    "Sales User": (),
    "Accounts User": (),
    "Stock User": (),
    "Purchase User": (),
    "Invoicing User": (),
    "Payments User": (),
    "Bank Reconciliation": (),
    "Director": (),
    "All": (),
}


@pytest_asyncio.fixture
async def catalog() -> AsyncIterator[asyncpg.Connection]:
    """A connection to change grants and rules with; call ``_changed`` afterwards."""
    connection = await asyncpg.connect(ADMIN_DSN)
    try:
        yield connection
    finally:
        await connection.execute("DELETE FROM meta.record_rule WHERE entity_key = $1", WIDGET)
        invalidate_all_cached()
        await connection.close()


async def _set_right(
    catalog: asyncpg.Connection, role: str, right: str, value: bool, *, own: bool = False
) -> None:
    await catalog.execute(
        f"UPDATE meta.permission SET can_{right} = $3, if_owner = $4"  # noqa: S608 test constants
        " WHERE entity_key = $1 AND role = $2 AND permlevel = 0",
        WIDGET,
        role,
        value,
        own,
    )
    invalidate_all_cached()


async def _add_rule(
    catalog: asyncpg.Connection, role: str, rights: list[str], rule: Any, *, entity: str = WIDGET
) -> None:
    await catalog.execute(
        "INSERT INTO meta.record_rule (entity_key, module, roles, apply_to, filter, is_active)"
        " VALUES ($1, 't99', $2, $3, $4::jsonb, TRUE)",
        entity,
        [role],
        rights,
        json.dumps(rule),
    )
    invalidate_all_cached()


async def _add_widget(app: FastAPI, name: str, **values: Any) -> dict[str, Any]:
    response = await _request(app, "POST", DOCS, json={"widget_name": name, **values})
    assert response.status_code == 201, response.text
    return dict(response.json())


async def _export(app: FastAPI, **options: Any) -> str:
    response = await _request(app, "POST", EXPORT, json=options)
    assert response.status_code == 201, response.text
    return str(response.json()["job_id"])


async def _download(app: FastAPI, job_id: str) -> httpx.Response:
    return await _request(app, "GET", f"{EXPORT}/{job_id}/download")


async def _run(app: FastAPI, job_id: str, **options: Any) -> httpx.Response:
    return await _request(
        app, "POST", f"{IMPORT}/{job_id}/run", json={"column_mapping": MAPPING, **options}
    )


async def _uploaded(app: FastAPI, payload: bytes = CSV_TWO_ROWS) -> str:
    response = await _upload(app, payload, "widgets.csv")
    assert response.status_code == 201, response.text
    return str(response.json()["job"]["id"])


def _cells(response: httpx.Response) -> list[dict[str, str]]:
    assert response.status_code == 200, response.text
    return list(csv.DictReader(io.StringIO(response.text.lstrip("\ufeff"))))


# ---------------------------------------------------------------------------
# The export right
# ---------------------------------------------------------------------------


async def test_the_table_names_every_shipped_role(catalog: asyncpg.Connection) -> None:
    rows = await catalog.fetch(
        "SELECT DISTINCT role FROM meta.permission p JOIN meta.entity e ON e.key = p.entity_key"
        " JOIN meta.installed_module m ON m.name = e.module"
    )
    assert {row["role"] for row in rows} <= EXPORTS.keys()


@pytest.mark.parametrize("role", EXPORTS)
async def test_a_shipped_role_exports_what_its_description_says(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
    role: str,
) -> None:
    app = _app_for(seed["viewer"], roles=(role,))
    readable = await catalog.fetch(
        "SELECT DISTINCT p.entity_key AS key FROM meta.permission p"
        " JOIN meta.entity e ON e.key = p.entity_key"
        " LEFT JOIN meta.installed_module m ON m.name = e.module"
        " WHERE p.role = $1 AND p.can_read AND NOT e.is_singleton"
        " AND (m.name IS NOT NULL OR e.module = 'core')",
        role,
    )
    for entity in (str(row["key"]) for row in readable):
        response = await _request(
            app, "POST", f"/api/v1/import_export/export/{entity}", json={"limit": 1}
        )
        may = any(fnmatch(entity, pattern) for pattern in EXPORTS[role])
        assert response.status_code == (201 if may else 403), f"{role} on {entity}: {response.text}"


async def test_reading_a_list_is_no_right_to_export_it(seed: dict[str, Any]) -> None:  # noqa: F811
    user = _app_for(seed["viewer"], roles=("Sales User",))
    assert (await _request(user, "GET", DOCS)).status_code == 200
    refused = await _request(user, "POST", EXPORT, json={})
    assert refused.status_code == 403
    assert "export" in refused.json()["detail"]


async def test_an_export_right_on_own_records_exports_only_those(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    admin = _app_for(seed["tenant_a"])
    await _add_widget(admin, "Theirs")
    both = _app_for(seed["viewer"], roles=("Visitor", "Sales Manager"))
    await _add_widget(both, "Mine")
    await _set_right(catalog, "Sales Manager", "export", True, own=True)
    job_id = await _export(both, columns=["widget_name"])
    assert _cells(await _download(both, job_id)) == [{"widget_name": "Mine"}]
    filtered = await _export(
        both, filters=json.dumps({"field": "widget_name", "op": "=", "value": "Theirs"})
    )
    assert _cells(await _download(both, filtered)) == []


async def test_more_shared_records_than_a_filter_may_name_are_exported(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    """The access rule names them all, for the export and for fetching its file (issue #602)."""
    tenant_id, viewer = seed["tenant_a"]["tenant_id"], seed["viewer"]["user_id"]
    count = 501
    await catalog.execute("UPDATE meta.permission SET if_owner = TRUE WHERE role = 'Visitor'")
    await _set_right(catalog, "Visitor", "export", True, own=True)
    await catalog.execute(
        "WITH made AS (INSERT INTO t99.widget (tenant_id, name, widget_name)"
        " SELECT $1, 'W-' || n, 'W-' || n FROM generate_series(1, $3::int) AS n RETURNING id)"
        " INSERT INTO core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
        " SELECT $1, $4, id, $2 FROM made",
        tenant_id,
        viewer,
        count,
        WIDGET,
    )
    try:
        reader = _app_for(seed["viewer"], roles=("Visitor",))
        # Only their own records may leave, so the file is empty, but it is made.
        own = await _export(reader, columns=["widget_name"])
        assert _cells(await _download(reader, own)) == []
        both = _app_for(seed["viewer"], roles=("Visitor", "Exporter"))
        await catalog.execute(
            "INSERT INTO meta.permission (entity_key, role, permlevel, module, can_export)"
            " VALUES ($1, 'Exporter', 0, 't99', TRUE)",
            WIDGET,
        )
        invalidate_all_cached()
        every = await _export(both, columns=["widget_name"])
        assert len(_cells(await _download(both, every))) == count
    finally:
        await catalog.execute("DELETE FROM core.doc_share WHERE tenant_id = $1", tenant_id)


# ---------------------------------------------------------------------------
# Jobs belong to the person who made them
# ---------------------------------------------------------------------------


async def test_nobody_but_the_maker_and_administrators_sees_a_job(
    seed: dict[str, Any],  # noqa: F811
) -> None:
    maker = _app_for(seed["tenant_a"], roles=("Sales Manager",))
    # The same role, so only the job's owner makes the difference.
    colleague = _app_for(seed["viewer"], roles=("Sales Manager",))
    admin = _app_for(seed["viewer"], roles=("Tenant Admin",))
    export_id = await _export(maker)
    broken = await _uploaded(maker, b"Widget name,Email,Status\nAcme,a@example.com,Nonsense\n")
    assert (await _run(maker, broken)).status_code == 200
    waiting = await _uploaded(maker)

    paths = [
        f"{EXPORT}/{export_id}",
        f"{EXPORT}/{export_id}/download",
        f"{IMPORT}/{broken}",
        f"{IMPORT}/{broken}/errors",
        f"{IMPORT}/{waiting}",
    ]
    for path in paths:
        assert (await _request(colleague, "GET", path)).status_code == 404, path
        assert (await _request(maker, "GET", path)).status_code == 200, path
        assert (await _request(admin, "GET", path)).status_code == 200, path

    assert (await _run(colleague, waiting)).status_code == 404
    assert await _widget_count(seed["tenant_a"]) == 0
    assert (await _run(admin, waiting)).status_code == 200


# ---------------------------------------------------------------------------
# Rights lost after the job was made
# ---------------------------------------------------------------------------


async def test_a_file_is_gone_with_the_export_right(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    manager = _app_for(seed["viewer"], roles=("Sales Manager",))
    job_id = await _export(manager)
    demoted = _app_for(seed["viewer"], roles=("Sales User",))
    assert (await _download(demoted, job_id)).status_code == 404
    await _set_right(catalog, "Sales Manager", "export", False)
    assert (await _download(manager, job_id)).status_code == 404
    await _set_right(catalog, "Sales Manager", "export", True)
    assert (await _download(manager, job_id)).status_code == 200


async def test_a_file_is_gone_with_a_field_or_record_it_shows(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    admin = _app_for(seed["tenant_a"])
    secret = await _add_widget(admin, "Secret", phone="1")
    await _add_widget(admin, "Open")
    manager = _app_for(seed["viewer"], roles=("Sales Manager",))
    names = await _export(manager, columns=["widget_name"])
    phones = await _export(manager, columns=["widget_name", "phone"])
    only_open = await _export(
        manager, filters=json.dumps({"field": "widget_name", "op": "=", "value": "Open"})
    )

    await catalog.execute(
        "UPDATE meta.field SET permlevel = 1 WHERE entity_key = $1 AND fieldname = 'phone'", WIDGET
    )
    invalidate_all_cached()
    assert (await _download(manager, names)).status_code == 200
    assert (await _download(manager, phones)).status_code == 404

    await _add_rule(
        catalog, "Sales Manager", ["read"], {"field": "widget_name", "op": "!=", "value": "Secret"}
    )
    assert (await _download(manager, names)).status_code == 404
    assert (await _download(manager, only_open)).status_code == 404  # It shows the phone.
    open_name = await _export(manager, columns=["widget_name"])
    assert _cells(await _download(manager, open_name)) == [{"widget_name": "Open"}]

    # An administrator still reads everything in it, a deleted record included.
    assert (await _download(admin, names)).status_code == 200
    deleted = await _request(
        admin, "DELETE", f"{DOCS}/{secret['id']}", json={"version": secret["version"]}
    )
    assert deleted.status_code in (200, 204), deleted.text
    assert _cells(await _download(admin, names)) == [
        {"widget_name": "Open"},
        {"widget_name": "Secret"},
    ]
    # Deleting it doesn't open it to somebody it was hidden from.
    assert (await _download(manager, names)).status_code == 404


@pytest.mark.parametrize(
    "search",
    [
        {"filters": json.dumps({"field": "node.title", "op": "=", "value": "North"})},
        {"order_by": "-node.title"},
    ],
    ids=["filter", "sort"],
)
async def test_a_file_is_gone_with_what_the_list_was_searched_by(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
    search: dict[str, str],
) -> None:
    """Which records are in the file tells about the linked ones and their fields."""
    tenant_id = seed["tenant_a"]["tenant_id"]
    admin = _app_for(seed["tenant_a"])
    await scratch.ensure_node(catalog)
    try:
        await scratch.link_widgets(catalog, tenant_id)
        invalidate_all_cached()
        node = await scratch.make_node(catalog, tenant_id, "North")
        await _add_widget(admin, "Acme", node=node)
        job_id = await _export(admin, columns=["widget_name"], **search)
        plain = await _export(admin, columns=["widget_name"])
        assert _cells(await _download(admin, job_id)) == [{"widget_name": "Acme"}]

        for level, status in ((1, 404), (0, 200)):
            await catalog.execute(
                "UPDATE meta.field SET permlevel = $2 WHERE entity_key = $1"
                " AND fieldname = 'title'",
                scratch.NODE,
                level,
            )
            invalidate_all_cached()
            assert (await _download(admin, job_id)).status_code == status
        await _add_rule(
            catalog,
            "Tenant Admin",
            ["read"],
            {"field": "title", "op": "!=", "value": "North"},
            entity=scratch.NODE,
        )
        assert (await _download(admin, job_id)).status_code == 404
        assert (await _download(admin, plain)).status_code == 200
        # Exported under the rule, the file tells nothing the rule hides.
        again = await _export(admin, columns=["widget_name"], **search)
        assert (await _download(admin, again)).status_code == 200
    finally:
        await catalog.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        await scratch.unlink_widgets(catalog, tenant_id)
        await scratch.drop_node(catalog)
        invalidate_all_cached()


async def test_a_file_is_gone_when_the_list_filtered_by_a_field_now_hidden(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    admin = _app_for(seed["tenant_a"])
    await _add_widget(admin, "Acme", phone="1")
    job_id = await _export(
        admin,
        columns=["widget_name"],
        filters=json.dumps({"field": "phone", "op": "=", "value": "1"}),
    )
    assert (await _download(admin, job_id)).status_code == 200
    await catalog.execute(
        "UPDATE meta.field SET permlevel = 1 WHERE entity_key = $1 AND fieldname = 'phone'", WIDGET
    )
    invalidate_all_cached()
    assert (await _download(admin, job_id)).status_code == 404


async def test_a_file_is_gone_when_a_record_moves_out_of_sight(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    """The rule stays the same here, the record no longer matches it."""
    admin = _app_for(seed["tenant_a"])
    widget = await _add_widget(admin, "Handed over", email="mine@example.com")
    await _add_rule(
        catalog,
        "Sales Manager",
        ["read"],
        {"field": "email", "op": "=", "value": "mine@example.com"},
    )
    manager = _app_for(seed["viewer"], roles=("Sales Manager",))
    job_id = await _export(manager)
    assert (await _download(manager, job_id)).status_code == 200
    moved = await _request(
        admin,
        "PATCH",
        f"{DOCS}/{widget['id']}",
        json={"version": widget["version"], "email": "theirs@example.com"},
    )
    assert moved.status_code == 200, moved.text
    assert (await _download(manager, job_id)).status_code == 404


async def test_a_file_is_gone_when_the_right_shrinks_to_own_records(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    admin = _app_for(seed["tenant_a"])
    theirs = await _add_widget(admin, "Theirs")
    both = _app_for(seed["viewer"], roles=("Visitor", "Sales Manager"))
    await _add_widget(both, "Mine")
    everything = await _export(both)
    mine = await _export(
        both, filters=json.dumps({"field": "widget_name", "op": "=", "value": "Mine"})
    )
    await _set_right(catalog, "Sales Manager", "export", True, own=True)
    assert (await _download(both, everything)).status_code == 404
    assert (await _download(both, mine)).status_code == 200
    # The file still shows the record of somebody else after it was deleted.
    deleted = await _request(
        admin, "DELETE", f"{DOCS}/{theirs['id']}", json={"version": theirs["version"]}
    )
    assert deleted.status_code in (200, 204), deleted.text
    assert (await _download(both, everything)).status_code == 404


async def test_the_status_says_whether_the_file_is_available(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    manager = _app_for(seed["viewer"], roles=("Sales Manager",))
    job_id = await _export(manager)

    async def _available() -> bool:
        status = await _request(manager, "GET", f"{EXPORT}/{job_id}")
        assert (status.status_code, status.json()["status"]) == (200, "done"), status.text
        available = status.json()["available"]
        assert ((await _download(manager, job_id)).status_code == 200) is available
        return bool(available)

    assert await _available()
    await _set_right(catalog, "Sales Manager", "export", False)
    assert not await _available()
    await _set_right(catalog, "Sales Manager", "export", True)
    assert await _available()
    await catalog.execute(
        "UPDATE import_export.transfer_job SET expires_at = now() - interval '1 minute'"
        " WHERE id = $1",
        UUID(job_id),
    )
    assert not await _available()


async def test_a_file_shows_the_whole_list_at_one_moment(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In pages, a record that is edited in between would move to a page already read."""
    admin = _app_for(seed["tenant_a"])
    await catalog.execute(
        "INSERT INTO t99.widget (tenant_id, name, widget_name)"
        " SELECT $1, 'WDG-' || gen_random_uuid(), 'Widget ' || n FROM generate_series(1, 250) n",
        seed["tenant_a"]["tenant_id"],
    )
    reads = 0

    async def _read_and_edit(*args: Any, **kwargs: Any) -> Any:
        nonlocal reads
        reads += 1
        found = await read_at_once(*args, **kwargs)
        await catalog.execute(
            "UPDATE t99.widget SET modified_at = now() WHERE tenant_id = $1 AND widget_name = $2",
            seed["tenant_a"]["tenant_id"],
            "Widget 250",
        )
        return found

    monkeypatch.setattr(service, "read_at_once", _read_and_edit)
    job_id = await _export(admin, columns=["widget_name"])
    names = [row["widget_name"] for row in _cells(await _download(admin, job_id))]
    assert sorted(names) == sorted(f"Widget {n}" for n in range(1, 251))
    assert reads == 1
    summary = (await _request(admin, "GET", f"{EXPORT}/{job_id}")).json()["summary"]
    assert (summary["rows"], summary["truncated"]) == (250, False)
    some = await _export(admin, columns=["widget_name"], limit=249)
    summary = (await _request(admin, "GET", f"{EXPORT}/{some}")).json()["summary"]
    assert (summary["rows"], summary["truncated"]) == (249, True)


async def _share(
    catalog: asyncpg.Connection, member: dict[str, Any], entity: str, document_id: str
) -> None:
    await catalog.execute(
        "INSERT INTO core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
        " VALUES ($1, $2, $3, $4)",
        member["tenant_id"],
        entity,
        UUID(document_id),
        member["user_id"],
    )


async def test_more_access_does_not_close_a_file(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    """One more share, or a wider rule, on the listed type and on the one it was filtered by."""
    member = seed["viewer"]
    tenant_id = member["tenant_id"]
    admin = _app_for(seed["tenant_a"])
    manager = _app_for(member, roles=("Sales Manager", "Node Viewer"))
    await scratch.ensure_node(catalog)
    try:
        await scratch.link_widgets(catalog, tenant_id)
        await _add_rule(
            catalog,
            "Sales Manager",
            ["read"],
            {"field": "title", "op": "in", "value": ["North"]},
            entity=scratch.NODE,
        )
        await _add_rule(
            catalog,
            "Sales Manager",
            ["read"],
            {"field": "email", "op": "=", "value": "a@b.example"},
        )
        north = await scratch.make_node(catalog, tenant_id, "North")
        south = await scratch.make_node(catalog, tenant_id, "South")
        gone = await _add_widget(admin, "Acme", node=north, email="a@b.example")
        hidden = await _add_widget(admin, "Hidden", node=south, email="c@d.example")
        job_id = await _export(
            manager,
            columns=["widget_name"],
            filters=json.dumps({"field": "node.title", "op": "=", "value": "North"}),
        )
        # Of a deleted record, only the rules tell whether it was open.
        await _request(admin, "DELETE", f"{DOCS}/{gone['id']}", json={"version": gone["version"]})
        await catalog.execute("DELETE FROM t99.widget WHERE id = $1", UUID(gone["id"]))
        assert (await _download(manager, job_id)).status_code == 200

        await _share(catalog, member, scratch.NODE, south)
        await _share(catalog, member, WIDGET, hidden["id"])
        assert (await _download(manager, job_id)).status_code == 200
        shared_too = await _export(
            manager,
            columns=["widget_name"],
            filters=json.dumps({"field": "node.title", "op": "=", "value": "North"}),
        )
        for value, status in ((["North", "South"], 200), (["South"], 404), (["North"], 200)):
            await catalog.execute(
                "UPDATE meta.record_rule SET filter = $2::jsonb WHERE entity_key = $1",
                scratch.NODE,
                json.dumps({"field": "title", "op": "in", "value": value}),
            )
            invalidate_all_cached()
            assert (await _download(manager, job_id)).status_code == status
        await catalog.execute("DELETE FROM core.doc_share WHERE tenant_id = $1", tenant_id)
        assert (await _download(manager, job_id)).status_code == 200
        assert (await _download(manager, shared_too)).status_code == 404
    finally:
        await catalog.execute("DELETE FROM core.doc_share WHERE tenant_id = $1", tenant_id)
        await catalog.execute("DELETE FROM meta.record_rule WHERE module = 't99'")
        await scratch.unlink_widgets(catalog, tenant_id)
        await scratch.drop_node(catalog)
        invalidate_all_cached()


async def test_an_import_runs_with_the_rights_of_the_moment(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    manager = _app_for(seed["viewer"], roles=("Sales Manager",))
    job_id = await _uploaded(manager)
    await _set_right(catalog, "Sales Manager", "create", False)
    assert (await _run(manager, job_id)).status_code == 403
    assert await _widget_count(seed["tenant_a"]) == 0
    await _set_right(catalog, "Sales Manager", "write", False)
    refused = await _run(manager, job_id, mode="update", key_field="email")
    assert refused.status_code == 403
    await _set_right(catalog, "Sales Manager", "create", True)
    await _set_right(catalog, "Sales Manager", "write", True)
    done = await _run(manager, job_id)
    assert done.status_code == 200, done.text


async def test_an_error_report_is_gone_with_the_right_to_import(
    seed: dict[str, Any],  # noqa: F811
) -> None:
    manager = _app_for(seed["viewer"], roles=("Sales Manager",))
    job_id = await _uploaded(manager, b"Widget name,Email,Status\nAcme,a@example.com,Nonsense\n")
    assert (await _run(manager, job_id)).status_code == 200
    report = f"{IMPORT}/{job_id}/errors"
    assert (await _request(manager, "GET", report)).status_code == 200
    reader = _app_for(seed["viewer"], roles=("Visitor",))
    assert (await _request(reader, "GET", report)).status_code == 404


# ---------------------------------------------------------------------------
# Import: each row like a save by hand
# ---------------------------------------------------------------------------


async def test_who_may_not_create_may_not_even_upload(seed: dict[str, Any]) -> None:  # noqa: F811
    reader = _app_for(seed["viewer"], roles=("Visitor",))
    # No row of these files is good enough to reach the write path.
    for payload in (b"Widget name\n", b"Widget name,Status\nAcme,Nonsense\n"):
        assert (await _upload(reader, payload, "w.csv")).status_code == 403


async def test_an_update_reaches_only_records_the_person_may_change(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    admin = _app_for(seed["tenant_a"])
    await _add_widget(admin, "Hidden", email="hidden@example.com")
    await _add_widget(admin, "Shown", email="shown@example.com")
    rule = {"field": "widget_name", "op": "!=", "value": "Hidden"}
    await _add_rule(catalog, "Sales Manager", ["read", "write"], rule)
    await _add_rule(
        catalog, "Sales Manager", ["write"], {"field": "owner_id", "op": "=", "value": "$user.id"}
    )
    manager = _app_for(seed["viewer"], roles=("Sales Manager",))
    mine = await _add_widget(manager, "Mine", email="mine@example.com")
    job_id = await _uploaded(
        manager,
        b"Widget name,Email,Status\n"
        b"X,hidden@example.com,Active\n"
        b"X,nobody@example.com,Active\n"
        b"X,shown@example.com,Active\n"
        b"X,mine@example.com,Active\n",
    )
    run = await _run(manager, job_id, mode="update", key_field="email")
    assert run.json()["summary"]["updated"] == 1, run.text
    assert run.json()["summary"]["failed"] == 3
    names = {
        row["email"]: row["widget_name"]
        for row in (await _request(admin, "GET", DOCS)).json()["items"]
    }
    assert names == {
        "hidden@example.com": "Hidden",
        "shown@example.com": "Shown",
        "mine@example.com": "X",
    }
    assert (await _request(manager, "GET", f"{DOCS}/{mine['id']}")).json()["status"] == "Active"

    report = _cells(await _request(manager, "GET", f"{IMPORT}/{job_id}/errors"))
    # A hidden record and one that does not exist read the same.
    hidden, nobody = (row["message"] for row in report[:2])
    assert hidden.replace("hidden@", "nobody@") == nobody


async def test_a_field_the_person_may_not_write_is_no_import_target(
    seed: dict[str, Any],  # noqa: F811
    catalog: asyncpg.Connection,
) -> None:
    admin = _app_for(seed["tenant_a"])
    await _add_widget(admin, "Acme", email="acme@example.com", phone="555")
    manager = _app_for(seed["viewer"], roles=("Sales Manager",))
    job_id = await _uploaded(manager, b"Widget name,Phone\nAcme,555\nBeta,1\n")
    await catalog.execute(
        "UPDATE meta.field SET permlevel = 1 WHERE entity_key = $1 AND fieldname = 'phone'", WIDGET
    )
    invalidate_all_cached()
    preview = await _upload(manager, b"Widget name,Phone\nAcme,555\n", "w.csv")
    assert "phone" not in {field["name"] for field in preview.json()["fields"]}

    mapped = {"Widget name": "widget_name", "Phone": "phone"}
    assert (await _run(manager, job_id, column_mapping=mapped)).status_code == 400
    # Nor does matching by it tell which record holds the value.
    probe = await _run(
        manager,
        job_id,
        column_mapping={"Widget name": "widget_name"},
        mode="update",
        key_field="phone",
    )
    assert probe.json()["summary"] == {**probe.json()["summary"], "updated": 0, "failed": 2}
    assert await _widget_count(seed["tenant_a"]) == 1


# ---------------------------------------------------------------------------
# What the options accept
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("limit", ["abc", "10", 1.5, True, [1], 0, -1])
async def test_a_wrong_limit_is_the_callers_mistake(
    seed: dict[str, Any],  # noqa: F811
    limit: Any,
) -> None:
    response = await _request(_app_for(seed["tenant_a"]), "POST", EXPORT, json={"limit": limit})
    assert response.status_code == 400, response.text


async def test_an_export_needs_a_column(seed: dict[str, Any]) -> None:  # noqa: F811
    response = await _request(_app_for(seed["tenant_a"]), "POST", EXPORT, json={"columns": []})
    assert response.status_code == 400
    assert response.json()["detail"] == "Choose at least one column to export"


async def test_internal_columns_never_leave(seed: dict[str, Any]) -> None:  # noqa: F811
    app = _app_for(seed["tenant_a"])
    await _add_widget(app, "Acme")
    (row,) = _cells(await _download(app, await _export(app)))
    assert set(row) == {"name", "widget_name", "email", "phone", "status", "notes"}
    for column in ("tenant_id", "owner_id", "created_by", "version", "deleted_at", "custom"):
        refused = await _request(app, "POST", EXPORT, json={"columns": ["widget_name", column]})
        assert refused.status_code == 400, column
    chosen = await _export(app, columns=["id", "docstatus", "created_at", "widget_name"])
    (row,) = _cells(await _download(app, chosen))
    assert row["widget_name"] == "Acme"
