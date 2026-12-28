"""Rows of a child type follow their parent document (issue #415).

Two real child types from different modules (``sales.SalesOrderLine`` and
``purchasing.PurchaseOrderLine``) are read and written through every generic
path, by a user an access rule keeps away from one of two orders: a User
Permission, a record rule, an owner-only grant and a document share. Each path
must show the row of the visible order and nothing of the hidden one, exactly
like the order itself; a user without restrictions sees both, a member of
another tenant neither.

``PATHS`` and ``COVERED_ROUTES`` are the guard for new read paths: a route that
takes an entity key and is not listed fails ``test_every_entity_route_is_covered``.
Nested and shared child types, hidden table fields and soft-deleted parents run
on scratch entities (``t415``) in ``test_row_access_shapes.py``.
"""

# ruff: noqa: S608 - table names come from the constants below, values are bound.
from __future__ import annotations

import json
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any
from uuid import UUID

import asyncpg
import httpx
import pytest
import pytest_asyncio
from erp_api.module_routers import clear_module_enabled_cache
from erp_api.realtime import _check_subscribe_permissions
from erp_api.resource.attachments import attachment_store
from erp_core import errors
from erp_core.controllers import ControllerRegistry
from erp_core.db import engine_transaction_for
from erp_core.deps import RequestContext
from erp_core.hooks import HookRegistry
from erp_core.metadata.compiler import invalidate_all_cached
from erp_core.modules.features import invalidate_feature_cache
from erp_core.registries import EngineRegistries
from erp_core.sdk import EngineHandle, list_documents, read_document
from erp_core.services import get_service_registry
from erp_core.storage import S3Settings
from fastapi import FastAPI
from pilot_fixture import (
    ADMIN_DSN,
    api_request,
    app_for,
    app_for_role,
    create,
    pilot_tenant,
)

pytestmark = pytest.mark.db

OWNER_ROLE = "Row Owner 415"
#: Exports the rows its holder reads by another role (the shipped users may not, #492).
EXPORT_ROLE = "Row Exporter 492"
#: Exports its own documents, but by its grant on them every row.
ROWS_ROLE = "Row Lines 512"
#: Exports only its own rows, of documents it exports all of.
OWN_ROWS_ROLE = "Row Own Lines 512"
RULES = ("user_permission", "record_rule", "owner_rule", "share")


@dataclass(frozen=True, slots=True)
class ChildType:
    """One child type under test, its parent and the link the rules use."""

    child: str
    parent: str
    link: str
    target: str
    role: str
    party_name: str

    @property
    def table(self) -> str:
        module = self.child.partition(".")[0]
        return {"sales": "sales.sales_order_line"}.get(module, "purchasing.purchase_order_line")

    @property
    def parent_table(self) -> str:
        return self.table.removesuffix("_line")


SALES = ChildType(
    "sales.SalesOrderLine",
    "sales.SalesOrder",
    "customer",
    "crm.Customer",
    "Sales User",
    "customer_name",
)
PURCHASING = ChildType(
    "purchasing.PurchaseOrderLine",
    "purchasing.PurchaseOrder",
    "supplier",
    "purchasing.Supplier",
    "Purchase User",
    "supplier_name",
)
CHILD_TYPES = pytest.mark.parametrize("kind", [SALES, PURCHASING], ids=["sales", "purchasing"])


@dataclass(slots=True)
class Case:
    """Two orders, A and B, with one row each, and the caller under test."""

    kind: ChildType
    app: FastAPI
    admin: asyncpg.Connection
    tenant_id: UUID
    user: dict[str, UUID]
    roles: tuple[str, ...]
    parties: dict[str, str]
    documents: dict[str, str]
    rows: dict[str, str]
    tag: str
    format_id: str

    def as_user(self, user: dict[str, UUID], roles: tuple[str, ...]) -> Case:
        """The same orders read by somebody else."""
        return Case(
            kind=self.kind,
            app=_app(user, roles),
            admin=self.admin,
            tenant_id=self.tenant_id,
            user=user,
            roles=roles,
            parties=self.parties,
            documents=self.documents,
            rows=self.rows,
            tag=self.tag,
            format_id=self.format_id,
        )

    async def call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        return await api_request(self.app, method, path, **kwargs)

    def url(self, mark: str, suffix: str = "") -> str:
        return f"/api/v1/resource/{self.kind.child}/{self.rows[mark]}{suffix}"

    def marks(self, ids: set[str]) -> set[str]:
        """Which of A and B appear in ``ids``."""
        return {mark for mark, row_id in self.rows.items() if row_id in ids}


class _FakeS3:
    """Presigns only: the uploads under test never reach storage."""

    def generate_presigned_url(self, operation: str, Params: dict[str, Any], ExpiresIn: int) -> str:
        return f"https://fake-s3.test/{operation}/{Params['Key']}?exp={ExpiresIn}"


def _forget_catalog() -> None:
    """Read modules, features and permissions afresh after a direct catalog write."""
    clear_module_enabled_cache()
    invalidate_feature_cache()
    invalidate_all_cached()


def _app(user: dict[str, UUID], roles: tuple[str, ...]) -> FastAPI:
    app = app_for(user, roles)
    settings = S3Settings(
        endpoint_url="https://fake-s3.test", access_key="t", secret_key="t", bucket="t"
    )
    app.dependency_overrides[attachment_store] = lambda: (_FakeS3(), settings)
    return app


@pytest.fixture(autouse=True)
def _render_available(monkeypatch: pytest.MonkeyPatch) -> None:
    """Queueing a print needs no PDF backend here."""
    printing_api = import_module("erp_printing.api")

    async def available(tx: Any) -> None:
        del tx

    monkeypatch.setattr(printing_api, "_require_render_available", available)


@pytest_asyncio.fixture
async def pilot() -> AsyncIterator[dict[str, Any]]:
    async with pilot_tenant("rows") as data:
        admin = await asyncpg.connect(ADMIN_DSN)
        tenants = [data["tenant_id"], data["other"]["tenant_id"]]
        try:
            for tenant_id in tenants:
                for module in ("reporting", "printing", "import_export"):
                    await admin.execute(
                        "INSERT INTO meta.tenant_module (tenant_id, module, state)"
                        " VALUES ($1, $2, 'enabled')",
                        tenant_id,
                        module,
                    )
            for entity, module in (
                (SALES.parent, "sales"),
                (SALES.child, "sales"),
                (PURCHASING.parent, "purchasing"),
                (PURCHASING.child, "purchasing"),
                ("inventory.Item", "inventory"),
            ):
                # Owner-only on both, as a module would ship it: the row's own
                # owner must not matter, only the order's. Items are read freely.
                await admin.execute(
                    "INSERT INTO meta.permission (entity_key, role, permlevel, if_owner, module,"
                    " can_read, can_write, can_export, can_print)"
                    " VALUES ($1, $2, 0, $4, $3, TRUE, TRUE, TRUE, TRUE)",
                    entity,
                    OWNER_ROLE,
                    module,
                    module != "inventory",
                )
            for entity, module in (
                (SALES.parent, "sales"),
                (SALES.child, "sales"),
                (PURCHASING.parent, "purchasing"),
                (PURCHASING.child, "purchasing"),
            ):
                await admin.execute(
                    "INSERT INTO meta.permission (entity_key, role, permlevel, module, can_export)"
                    " VALUES ($1, $2, 0, $3, TRUE)",
                    entity,
                    EXPORT_ROLE,
                    module,
                )
                await admin.execute(
                    "INSERT INTO meta.permission (entity_key, role, permlevel, if_owner, module,"
                    " can_read, can_export) VALUES ($1, $2, 0, $4, $3, TRUE, TRUE)",
                    entity,
                    ROWS_ROLE,
                    module,
                    entity in (SALES.parent, PURCHASING.parent),
                )
            _forget_catalog()
            yield {**data, "admin": admin}
        finally:
            await admin.execute(
                "DELETE FROM meta.permission WHERE role = ANY($1)",
                [OWNER_ROLE, EXPORT_ROLE, ROWS_ROLE, OWN_ROWS_ROLE],
            )
            for table in (
                "core.user_permission",
                "core.doc_share",
                "core.comment",
                "core.attachment",
                "meta.customization",
                "printing.print_log",
                "printing.print_batch",
                "printing.print_job",
                "printing.print_format_version",
                "printing.print_format",
                "import_export.transfer_job",
            ):
                if await admin.fetchval("SELECT to_regclass($1)", table) is None:
                    continue
                await admin.execute(f"DELETE FROM {table} WHERE tenant_id = ANY($1)", tenants)
            invalidate_all_cached()
            await admin.close()


async def _seed(data: dict[str, Any], kind: ChildType) -> Case:
    """Two orders with a comment, a file and a print format on the row."""
    admin: asyncpg.Connection = data["admin"]
    tenant_id: UUID = data["tenant_id"]
    boss = app_for_role(data["users"], "Tenant Admin")
    tag = uuid.uuid4().hex[:8]
    parties: dict[str, str] = {}
    documents: dict[str, str] = {}
    rows: dict[str, str] = {}
    for mark, qty in (("A", "2"), ("B", "3")):
        party = await create(boss, kind.target, {kind.party_name: f"Party {mark} {tag}"})
        order = await create(
            boss,
            kind.parent,
            {
                kind.link: party["id"],
                "order_date": "2026-03-01",
                "lines": [{"item": data["masters"]["item_b"]["id"], "qty": qty, "rate": "7"}],
            },
        )
        parties[mark], documents[mark] = party["id"], order["id"]
        rows[mark] = order["lines"][0]["id"]
        # Rows have no name of their own: give them one so search can match.
        await admin.execute(
            f"UPDATE {kind.table} SET name = $2 WHERE id = $1",
            UUID(rows[mark]),
            f"ROW-{tag}-{mark}",
        )
        comment = await api_request(
            boss,
            "POST",
            f"/api/v1/resource/{kind.child}/{rows[mark]}/comments",
            json={"body": f"note {tag} {mark}"},
        )
        assert comment.status_code == 201, comment.text
        await admin.execute(
            "INSERT INTO core.attachment (tenant_id, parent_entity, parent_id, filename,"
            " content_type, size_bytes, storage_key, status, uploaded_by, attached_at)"
            " VALUES ($1, $2, $3, 'a.txt', 'text/plain', 1, $4, 'attached', $5, now())",
            tenant_id,
            kind.child,
            UUID(rows[mark]),
            f"{tag}/{mark}",
            data["users"]["Tenant Admin"]["user_id"],
        )
    made = await api_request(
        boss,
        "POST",
        "/api/v1/m/printing/formats",
        json={"entity": kind.child, "title": f"Row {tag}", "template": "<p>{{ doc.id }}</p>"},
    )
    assert made.status_code == 201, made.text
    roles = (kind.role, "Stock User", "All", EXPORT_ROLE)
    user = data["users"][kind.role]
    return Case(
        kind=kind,
        app=_app(user, roles),
        admin=admin,
        tenant_id=tenant_id,
        user=user,
        roles=roles,
        parties=parties,
        documents=documents,
        rows=rows,
        tag=tag,
        format_id=made.json()["id"],
    )


async def _permit(case: Case, party_id: str | UUID) -> None:
    await case.admin.execute(
        "INSERT INTO core.user_permission (tenant_id, user_id, entity_key, value)"
        " VALUES ($1, $2, $3, $4)",
        case.tenant_id,
        case.user["user_id"],
        case.kind.target,
        UUID(str(party_id)),
    )


async def _share(case: Case, mark: str, *, can_write: bool = False) -> None:
    await case.admin.execute(
        "INSERT INTO core.doc_share"
        " (tenant_id, entity_key, document_id, shared_with_user_id, can_write)"
        " VALUES ($1, $2, $3, $4, $5)",
        case.tenant_id,
        case.kind.parent,
        UUID(case.documents[mark]),
        case.user["user_id"],
        can_write,
    )


async def _own(case: Case, mark: str) -> None:
    """Hand order ``mark`` (not its row) to the caller."""
    await case.admin.execute(
        f"UPDATE {case.kind.parent_table} SET owner_id = $2 WHERE id = $1",
        UUID(case.documents[mark]),
        case.user["user_id"],
    )


async def _apply(rule: str, case: Case) -> Case:
    """Hide order B from the caller with ``rule``; order A stays visible."""
    if rule == "user_permission":
        await _permit(case, case.parties["A"])
    elif rule == "record_rule":
        await case.admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, $2, 'record_rule', $3::jsonb)",
            case.tenant_id,
            case.kind.parent,
            json.dumps(
                {
                    "entity": case.kind.parent,
                    "roles": [case.kind.role],
                    "apply_to": ["read", "write"],
                    "filter": {"field": case.kind.link, "op": "=", "value": case.parties["A"]},
                }
            ),
        )
        invalidate_all_cached()
    elif rule == "owner_rule":
        await _own(case, "A")
        # The caller added the hidden order's row: that opens nothing.
        await case.admin.execute(
            f"UPDATE {case.kind.table} SET owner_id = $2 WHERE id = $1",
            UUID(case.rows["B"]),
            case.user["user_id"],
        )
        return case.as_user(case.user, (OWNER_ROLE, "All"))
    else:
        # Restricted to a party without orders; A is reachable by share alone.
        await _permit(case, uuid.uuid4())
        await _share(case, "A")
    return case


# ---------------------------------------------------------------------------
# Every way to read a row: each returns which of the rows A and B it reveals
# ---------------------------------------------------------------------------
type ReadPath = Callable[[Case], Awaitable[set[str]]]


async def _list(case: Case, **params: str) -> set[str]:
    response = await case.call(
        "GET", f"/api/v1/resource/{case.kind.child}", params={"limit": "200", **params}
    )
    if response.status_code == 403:
        return set()
    assert response.status_code == 200, response.text
    return case.marks({item["id"] for item in response.json()["items"]})


async def _list_by_parent(case: Case) -> set[str]:
    seen: set[str] = set()
    for document_id in case.documents.values():
        node = {"field": "parent_id", "op": "=", "value": document_id}
        seen |= await _list(case, filters=json.dumps(node))
    return seen


async def _list_by_link(case: Case) -> set[str]:
    node = {"field": "item.uom", "op": "=", "value": "pc"}
    return await _list(case, filters=json.dumps(node), order_by="item.item_code")


async def _each(case: Case, method: str, suffix: str = "", **kwargs: Any) -> set[str]:
    """One request per row; a hidden row must answer 404 (403 without any grant)."""
    seen: set[str] = set()
    for mark in case.rows:
        response = await case.call(method, case.url(mark, suffix), **kwargs)
        assert response.status_code in (200, 201, 403, 404), response.text
        if response.status_code < 300:
            seen.add(mark)
    return seen


async def _attachment_download(case: Case) -> set[str]:
    seen: set[str] = set()
    for mark, row_id in case.rows.items():
        file_id = await case.admin.fetchval(
            "SELECT id FROM core.attachment WHERE parent_id = $1 AND status = 'attached'",
            UUID(row_id),
        )
        response = await case.call(
            "GET", f"/api/v1/resource/{case.kind.child}/attachments/{file_id}"
        )
        assert response.status_code in (200, 307, 403, 404), response.text
        if response.status_code < 400:
            seen.add(mark)
    return seen


async def _search(case: Case) -> set[str]:
    response = await case.call(
        "GET", f"/api/v1/resource/{case.kind.child}/search", params={"q": case.tag}
    )
    if response.status_code == 403:
        return set()
    assert response.status_code == 200, response.text
    return case.marks({item["id"] for item in response.json()["items"]})


def _marks_of_total(total: float) -> set[str]:
    """Row A holds quantity 2 and row B quantity 3, so a sum names its rows."""
    return {0: set(), 2: {"A"}, 3: {"B"}, 5: {"A", "B"}}[int(total)]


async def _aggregate(case: Case) -> set[str]:
    response = await case.call(
        "GET",
        f"/api/v1/resource/{case.kind.child}/aggregate",
        params={"group_by": "item", "measure": "sum", "field": "qty"},
    )
    if response.status_code == 403:
        return set()
    assert response.status_code == 200, response.text
    body = response.json()
    assert sum(group["value"] for group in body["groups"]) == body["total"]
    return _marks_of_total(body["total"])


async def _builder(case: Case, definition: dict[str, Any]) -> dict[str, Any] | None:
    response = await case.call(
        "POST",
        "/api/v1/reporting/run/builder",
        json={"entity": case.kind.child, "definition": definition},
    )
    if response.status_code == 403:
        return None
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def _report_table(case: Case) -> set[str]:
    body = await _builder(case, {"fields": ["id", "qty", "item.item_code"]})
    return case.marks({row["id"] for row in body["rows"]}) if body else set()


async def _report_grouped(case: Case) -> set[str]:
    body = await _builder(
        case,
        {
            "fields": ["item"],
            "group_by": "item",
            "measures": [{"measure": "sum", "field": "qty"}],
        },
    )
    if body is None:
        return set()
    return _marks_of_total(sum(float(group["values"][0]) for group in body["groups"]))


async def _export(case: Case) -> set[str]:
    base = f"/api/v1/import_export/export/{case.kind.child}"
    started = await case.call("POST", base, json={"columns": ["id", "qty"]})
    if started.status_code == 403:
        return set()
    assert started.status_code == 201, started.text
    download = await case.call("GET", f"{base}/{started.json()['job_id']}/download")
    assert download.status_code == 200, download.text
    return {mark for mark, row_id in case.rows.items() if row_id in download.text}


async def _print_preview(case: Case) -> set[str]:
    seen: set[str] = set()
    for mark, row_id in case.rows.items():
        response = await case.call(
            "POST",
            f"/api/v1/m/printing/formats/{case.format_id}/preview",
            json={"entity": case.kind.child, "document_id": row_id},
        )
        assert response.status_code in (200, 400, 403, 404), response.text
        if response.status_code == 200:
            assert row_id in response.json()["html"]
            seen.add(mark)
    return seen


async def _print_list(case: Case) -> set[str]:
    """Needs the ``print`` right, which the owner role and the admin hold."""
    response = await case.call(
        "POST",
        "/api/v1/m/printing/lists/render",
        json={"entity": case.kind.child, "columns": ["id"]},
    )
    if response.status_code == 403:
        return set()
    assert response.status_code == 202, response.text
    pinned = await case.admin.fetchval(
        "SELECT content::text FROM printing.print_input WHERE print_id = $1",
        UUID(response.json()["batch_id"]),
    )
    return {mark for mark, row_id in case.rows.items() if row_id in pinned}


def _registries() -> EngineRegistries:
    """Reads fire no hooks, so empty registries do (as for worker report runs)."""
    return EngineRegistries(
        controllers=ControllerRegistry(), hooks=HookRegistry(), services=get_service_registry()
    )


def _engine(case: Case, tx: Any) -> EngineHandle:
    return EngineHandle(
        tx=tx,
        registries=_registries(),
        tenant_id=case.user["tenant_id"],
        user_id=case.user["user_id"],
        roles=case.roles,
    )


async def _module_sdk(case: Case) -> set[str]:
    """The document operations modules and worker jobs call with the user's identity."""
    async with engine_transaction_for(
        user_id=str(case.user["user_id"]),
        tenant_id=str(case.user["tenant_id"]),
        principal_type="user",
    ) as tx:
        engine = _engine(case, tx)
        try:
            page = await list_documents(engine, case.kind.child, limit=200)
        except errors.PermissionDenied:
            return set()
        listed = case.marks({item["id"] for item in page["items"]})
        read: set[str] = set()
        for mark, row_id in case.rows.items():
            try:
                await read_document(engine, case.kind.child, UUID(row_id))
            except errors.NotFound:
                continue
            read.add(mark)
    assert listed == read
    return listed


PATHS: dict[str, ReadPath] = {
    "list": _list,
    "list filtered by parent_id": _list_by_parent,
    "list filtered and sorted across a link": _list_by_link,
    "get": lambda case: _each(case, "GET"),
    "rights": lambda case: _each(case, "GET", "/rights"),
    "timeline": lambda case: _each(case, "GET", "/timeline"),
    "comments": lambda case: _each(case, "GET", "/comments"),
    "add a comment": lambda case: _each(case, "POST", "/comments", json={"body": "hello"}),
    "mentionable": lambda case: _each(case, "GET", "/mentionable"),
    "attachments": lambda case: _each(case, "GET", "/attachments"),
    "attachment download": _attachment_download,
    "search": _search,
    "aggregate": _aggregate,
    "report builder table": _report_table,
    "report builder groups (charts, dashboards)": _report_grouped,
    "export": _export,
    "print preview": _print_preview,
    "module SDK": _module_sdk,
}


async def _seen(case: Case, paths: dict[str, ReadPath] | None = None) -> dict[str, set[str]]:
    return {name: await path(case) for name, path in (paths or PATHS).items()}


def _expect(seen: dict[str, set[str]], expected: set[str]) -> None:
    wrong = {name: sorted(marks) for name, marks in seen.items() if marks != expected}
    assert not wrong, f"expected rows {sorted(expected)}, but: {wrong}"


@CHILD_TYPES
@pytest.mark.parametrize("rule", RULES)
async def test_rows_are_visible_exactly_when_the_document_is(
    pilot: dict[str, Any], kind: ChildType, rule: str
) -> None:
    case = await _apply(rule, await _seed(pilot, kind))
    for mark, expected in (("A", 200), ("B", 404)):
        parent = await case.call("GET", f"/api/v1/resource/{kind.parent}/{case.documents[mark]}")
        assert parent.status_code == expected, (mark, parent.text)
    _expect(await _seen(case), {"A"})
    if rule == "owner_rule":
        assert await _print_list(case) == {"A"}


@CHILD_TYPES
async def test_an_export_right_on_own_documents_does_not_open_the_rows_of_others(
    pilot: dict[str, Any], kind: ChildType
) -> None:
    """Reads every row by one role, exports its own documents' by another: no file."""
    case = await _seed(pilot, kind)
    await _own(case, "A")
    for role in (OWNER_ROLE, ROWS_ROLE):
        both = case.as_user(case.user, (kind.role, role))
        assert await _list(both) == {"A", "B"}
        assert await _export(both) == set()
        assert not await _orders_a_report_file(both)

    # Who reads no other documents may take the rows, but not in a report,
    # which has no way to stop at them.
    own = case.as_user(case.user, (ROWS_ROLE,))
    assert await _list(own) == await _export(own) == {"A"}
    assert not await _orders_a_report_file(own)
    # A share opens rows of a document that is not their own.
    await _share(case, "B")
    assert await _list(own) == {"A", "B"}
    assert await _export(own) == set()


@CHILD_TYPES
@pytest.mark.parametrize("reads_own", [True, False], ids=["read own", "read all"])
async def test_an_export_right_on_own_rows_ends_at_own_documents(
    pilot: dict[str, Any], kind: ChildType, reads_own: bool
) -> None:
    """The documents are open to them, so they read rows of others: no file of any kind."""
    case = await _seed(pilot, kind)
    await _own(case, "A")
    module = kind.child.split(".")[0]
    for entity, rights, own in (
        (kind.parent, ("can_read", "can_export"), False),
        (kind.child, ("can_read",), reads_own),
        (kind.child, ("can_export",), True),
    ):
        await case.admin.execute(
            f"INSERT INTO meta.permission (entity_key, role, permlevel, if_owner, module,"
            f" {', '.join(rights)}) VALUES ($1, $2, 0, $4, $3, {', '.join('TRUE' for _ in rights)})"
            f" ON CONFLICT (module, entity_key, role, permlevel, if_owner)"
            f" DO UPDATE SET {', '.join(f'{right} = TRUE' for right in rights)}",
            entity,
            OWN_ROWS_ROLE,
            module,
            own,
        )
    _forget_catalog()
    person = case.as_user(case.user, (OWN_ROWS_ROLE,))
    assert await _list(person) == {"A", "B"}
    assert await _export(person) == set()
    assert not await _orders_a_report_file(person)


async def _orders_a_report_file(case: Case) -> bool:
    ordered = await case.call(
        "POST",
        "/api/v1/reporting/runs",
        json={
            "kind": "export",
            "format": "csv",
            "entity_key": case.kind.child,
            "definition": {"fields": ["qty"]},
        },
    )
    assert ordered.status_code in (202, 403), ordered.text
    return ordered.status_code == 202


@CHILD_TYPES
async def test_unrestricted_users_see_every_row_and_other_tenants_none(
    pilot: dict[str, Any], kind: ChildType
) -> None:
    case = await _seed(pilot, kind)
    _expect(await _seen(case), {"A", "B"})
    assert await _orders_a_report_file(case)
    boss = case.as_user(pilot["users"]["Tenant Admin"], ("Tenant Admin",))
    _expect(await _seen(boss, {**PATHS, "print list": _print_list}), {"A", "B"})
    stranger = case.as_user(pilot["other"]["users"]["Tenant Admin"], ("Tenant Admin",))
    readable = {name: path for name, path in PATHS.items() if name != "add a comment"}
    _expect(await _seen(stranger, {**readable, "print list": _print_list}), set())


@CHILD_TYPES
async def test_a_share_opens_rows_to_a_user_without_any_role(
    pilot: dict[str, Any], kind: ChildType
) -> None:
    """Outside the roles: the rows of the shared order with item and quantity, no others."""
    case = await _seed(pilot, kind)
    await _share(case, "A")
    guest = case.as_user(case.user, ("Visitor",))
    assert await _list(guest) == {"A"}
    assert await _each(guest, "GET") == {"A"}
    assert await _search(guest) == {"A"}
    row = (await guest.call("GET", guest.url("A"))).json()
    order = (
        await guest.call("GET", f"/api/v1/resource/{kind.parent}/{case.documents['A']}")
    ).json()
    assert row == order["lines"][0]
    assert (row["item"], row["qty"]) == (pilot["masters"]["item_b"]["id"], "2")
    # Filters may use what the rows show, and still find no other order's rows.
    any_quantity = json.dumps({"field": "qty", "op": ">", "value": 1})
    assert await _list(guest, filters=any_quantity) == {"A"}


@CHILD_TYPES
async def test_a_blocked_module_hides_its_rows(pilot: dict[str, Any], kind: ChildType) -> None:
    """Order and rows share a module; for a parent elsewhere see ``test_row_access_shapes.py``."""
    case = await _seed(pilot, kind)
    profile = await case.admin.fetchval(
        "INSERT INTO core.module_profile (tenant_id, name, blocked_modules)"
        " VALUES ($1, 'No orders', $2) RETURNING id",
        case.tenant_id,
        [kind.parent.partition(".")[0]],
    )
    await case.admin.execute(
        "INSERT INTO core.user_module_profile (tenant_id, user_id, profile_id) VALUES ($1, $2, $3)",
        case.tenant_id,
        case.user["user_id"],
        profile,
    )
    try:
        assert await _list(case) == set()
        assert await _each(case, "GET") == set()
    finally:
        await case.admin.execute(
            "DELETE FROM core.user_module_profile WHERE tenant_id = $1", case.tenant_id
        )
        await case.admin.execute(
            "DELETE FROM core.module_profile WHERE tenant_id = $1", case.tenant_id
        )


@CHILD_TYPES
async def test_mentions_judge_the_mentioned_user(pilot: dict[str, Any], kind: ChildType) -> None:
    """The one check made for somebody else: their rules decide, not the author's."""
    case = await _apply("user_permission", await _seed(pilot, kind))
    boss = case.as_user(pilot["users"]["Tenant Admin"], ("Tenant Admin",))
    offered: dict[str, bool] = {}
    for mark in case.rows:
        response = await boss.call("GET", boss.url(mark, "/mentionable"))
        assert response.status_code == 200, response.text
        people = {item["id"] for item in response.json()["items"]}
        offered[mark] = str(case.user["user_id"]) in people
    assert offered == {"A": True, "B": False}


# ---------------------------------------------------------------------------
# Changing a row, or something attached to it
# ---------------------------------------------------------------------------
_UPLOAD = {"filename": "x.txt", "size": 1, "content_type": "text/plain"}


@CHILD_TYPES
async def test_files_change_only_with_write_on_the_document(
    pilot: dict[str, Any], kind: ChildType
) -> None:
    """The order's owner may attach to a row; adding a row to someone's order gives nothing."""
    case = await _apply("owner_rule", await _seed(pilot, kind))
    assert await _each(case, "POST", "/attachments/uploads", json=_UPLOAD) == {"A"}
    # The module's own role reads both orders but writes only its own.
    seller = case.as_user(case.user, (kind.role,))
    assert await _each(seller, "POST", "/attachments/uploads", json=_UPLOAD) == {"A"}
    assert await _delete_files(seller) == {"A"}


async def _delete_files(case: Case) -> set[str]:
    seen: set[str] = set()
    for mark, row_id in case.rows.items():
        file_id = await case.admin.fetchval(
            "SELECT id FROM core.attachment WHERE parent_id = $1 AND status = 'attached'",
            UUID(row_id),
        )
        response = await case.call(
            "DELETE", f"/api/v1/resource/{case.kind.child}/attachments/{file_id}"
        )
        assert response.status_code in (204, 403, 404), response.text
        if response.status_code == 204:
            seen.add(mark)
    return seen


@CHILD_TYPES
async def test_a_read_share_never_lets_a_row_change(pilot: dict[str, Any], kind: ChildType) -> None:
    """Two shares, one writable: write follows each share's own flag."""
    case = await _seed(pilot, kind)
    await _permit(case, uuid.uuid4())
    await _share(case, "A", can_write=True)
    await _share(case, "B")
    _expect(await _seen(case), {"A", "B"})
    assert await _each(case, "POST", "/attachments/uploads", json=_UPLOAD) == {"A"}


async def test_a_write_share_lets_a_guest_edit_the_rows(pilot: dict[str, Any]) -> None:
    """Rows go back as they were read, though the item they name is not open to the guest.

    Sales orders only: a purchase order's workflow lets named roles edit it.
    """
    kind = SALES
    case = await _seed(pilot, kind)
    await _share(case, "A", can_write=True)
    guest = case.as_user(case.user, ("Visitor",))
    path = f"/api/v1/resource/{kind.parent}/{case.documents['A']}"

    async def save(**changes: Any) -> httpx.Response:
        order = (await guest.call("GET", path)).json()
        lines = [{**order["lines"][0], **changes}]
        return await guest.call("PATCH", path, json={"version": order["version"], "lines": lines})

    same = await save()
    assert same.status_code == 200, same.text
    edited = await save(qty="4")
    assert edited.status_code == 200, edited.text
    assert (edited.json()["lines"][0]["id"], edited.json()["lines"][0]["qty"]) == (
        case.rows["A"],
        "4",
    )
    # A new link still needs a target the guest may read.
    other_item = await save(item=pilot["masters"]["item_a"]["id"])
    assert other_item.status_code == 400, other_item.text


@CHILD_TYPES
async def test_direct_writes_stay_refused_without_telling_rows_apart(
    pilot: dict[str, Any], kind: ChildType
) -> None:
    case = await _apply("user_permission", await _seed(pilot, kind))
    base = f"/api/v1/resource/{kind.child}"
    line = {"item": pilot["masters"]["item_b"]["id"], "qty": "1"}
    for mark, document_id in case.documents.items():
        answers = [
            await case.call("POST", base, json={**line, "parent_id": document_id}),
            await case.call("PATCH", case.url(mark), json={"version": 1, "qty": "9"}),
            await case.call(
                "POST",
                f"{base}/bulk",
                json={"mode": "update", "items": [{"id": case.rows[mark], "version": 1}]},
            ),
        ]
        # Refused before the row is looked up: the same answer for both rows.
        assert [answer.status_code for answer in answers] == [400, 400, 400], (mark, answers)
        for answer in (
            await case.call("DELETE", case.url(mark), params={"version": "1"}),
            await case.call("POST", case.url(mark, "/actions/submit"), json={"version": 1}),
        ):
            assert answer.status_code in (400, 403), answer.text
    quantities = await case.admin.fetch(
        f"SELECT qty FROM {kind.table} WHERE tenant_id = $1 ORDER BY qty", case.tenant_id
    )
    assert [int(row["qty"]) for row in quantities] == [2, 3]


@CHILD_TYPES
async def test_comments_on_a_hidden_row_are_out_of_reach(
    pilot: dict[str, Any], kind: ChildType
) -> None:
    """Not even the author's own, once the order is hidden from them."""
    case = await _seed(pilot, kind)
    comments = {}
    for mark in case.rows:
        added = await case.call("POST", case.url(mark, "/comments"), json={"body": "mine"})
        assert added.status_code == 201, added.text
        comments[mark] = added.json()["id"]
    case = await _apply("user_permission", case)
    for mark, expected in (("A", {200, 204}), ("B", {404})):
        url = case.url(mark, f"/comments/{comments[mark]}")
        edited = await case.call("PATCH", url, json={"body": "changed"})
        assert edited.status_code in expected, (mark, edited.text)
        removed = await case.call("DELETE", url)
        assert removed.status_code in expected, (mark, removed.text)


@CHILD_TYPES
async def test_rows_are_not_imported_on_their_own(pilot: dict[str, Any], kind: ChildType) -> None:
    """An import goes through the same writes: it adds no row, and says so for each line."""
    case = await _seed(pilot, kind)
    url = f"/api/v1/import_export/import/{kind.child}"
    before = await case.admin.fetchval(f"SELECT count(*) FROM {kind.table}")
    file = f"item,qty\n{pilot['masters']['item_b']['id']},1\n"
    preview = await case.call("POST", url, files={"file": ("rows.csv", file, "text/csv")})
    if preview.status_code == 201:
        run = await case.call(
            "POST",
            f"{url}/{preview.json()['job']['id']}/run",
            json={"column_mapping": {"item": "item", "qty": "qty"}},
        )
        assert run.status_code in (200, 400), run.text
        if run.status_code == 200:
            assert run.json()["summary"]["created"] == 0, run.text
            assert run.json()["summary"]["failed"] == 1, run.text
    else:
        assert preview.status_code == 400, preview.text
    assert await case.admin.fetchval(f"SELECT count(*) FROM {kind.table}") == before


@CHILD_TYPES
async def test_a_row_cannot_be_shared(pilot: dict[str, Any], kind: ChildType) -> None:
    case = await _seed(pilot, kind)
    await case.admin.execute(
        "INSERT INTO meta.permission (entity_key, role, permlevel, module, can_read, can_share)"
        " VALUES ($1, $3, 0, 'sales', TRUE, TRUE), ($2, $3, 0, 'sales', TRUE, TRUE)"
        " ON CONFLICT DO NOTHING",
        kind.parent,
        kind.child,
        OWNER_ROLE,
    )
    invalidate_all_cached()
    sharer = case.as_user(case.user, (OWNER_ROLE,))
    refused = await sharer.call(
        "POST",
        "/api/v1/shares",
        json={"entity_key": kind.child, "document_id": case.rows["A"]},
    )
    assert refused.status_code == 400, refused.text
    # A stored share of a row opens nothing either.
    await _permit(case, uuid.uuid4())
    await case.admin.execute(
        "INSERT INTO core.doc_share (tenant_id, entity_key, document_id, shared_with_user_id)"
        " VALUES ($1, $2, $3, $4)",
        case.tenant_id,
        kind.child,
        UUID(case.rows["B"]),
        case.user["user_id"],
    )
    assert await _list(case) == set()
    assert await _each(case, "GET") == set()


# ---------------------------------------------------------------------------
# Paths that answer about access rather than rows
# ---------------------------------------------------------------------------
@CHILD_TYPES
@pytest.mark.parametrize("rule", RULES)
async def test_the_inspector_explains_rows_like_the_api(
    pilot: dict[str, Any], kind: ChildType, rule: str
) -> None:
    case = await _apply(rule, await _seed(pilot, kind))
    # The inspector reads the member's stored roles.
    if rule == "owner_rule":
        role_id = await case.admin.fetchval(
            "INSERT INTO core.role (tenant_id, name) VALUES ($1, $2) RETURNING id",
            case.tenant_id,
            OWNER_ROLE,
        )
        await case.admin.execute(
            "DELETE FROM core.user_role WHERE user_id = $1", case.user["user_id"]
        )
        await case.admin.execute(
            "INSERT INTO core.user_role (tenant_id, user_id, role_id) VALUES ($1, $2, $3)",
            case.tenant_id,
            case.user["user_id"],
            role_id,
        )
    boss = case.as_user(pilot["users"]["Tenant Admin"], ("Tenant Admin",))
    verdicts = {}
    for mark, row_id in case.rows.items():
        response = await boss.call(
            "GET",
            "/api/v1/permissions/inspect",
            params={
                "user_id": str(case.user["user_id"]),
                "entity_key": kind.child,
                "right": "read",
                "document_id": row_id,
            },
        )
        assert response.status_code == 200, response.text
        verdicts[mark] = response.json()["allowed"]
    assert verdicts == {"A": True, "B": False}


@CHILD_TYPES
async def test_realtime_needs_a_readable_parent(pilot: dict[str, Any], kind: ChildType) -> None:
    """Hints carry no values and rows publish none; the subscribe gate still asks the parent."""
    case = await _seed(pilot, kind)
    await case.admin.execute(
        "UPDATE meta.permission SET is_active = FALSE WHERE entity_key = $1 AND role = $2",
        kind.parent,
        OWNER_ROLE,
    )
    invalidate_all_cached()

    async def subscribe(roles: tuple[str, ...]) -> None:
        ctx = RequestContext(
            user_id=str(case.user["user_id"]),
            tenant_id=str(case.tenant_id),
            roles=roles,
            platform_admin=False,
            principal_type="user",
            scopes=(),
        )
        async with engine_transaction_for(
            user_id=ctx.user_id, tenant_id=ctx.tenant_id, principal_type="user"
        ) as tx:
            await _check_subscribe_permissions(tx, _registries(), ctx, [kind.child])

    await subscribe((kind.role,))
    with pytest.raises(errors.PermissionDenied):
        await subscribe((OWNER_ROLE,))
    hints = await case.admin.fetchval(
        "SELECT count(*) FROM events.outbox WHERE tenant_id = $1 AND entity_key = $2"
        " AND event_type NOT LIKE '%comment%'",
        case.tenant_id,
        kind.child,
    )
    assert hints == 0


@CHILD_TYPES
@pytest.mark.parametrize("rule", RULES)
async def test_aggregate_query_reports_refuse_users_with_hidden_documents(
    pilot: dict[str, Any], kind: ChildType, rule: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Hand-written SQL cannot carry the filter, so it runs only when nothing is hidden."""
    query_reports = import_module("erp_reporting.query_reports")

    schema, _, name = kind.table.partition(".")
    report = query_reports.QueryReport(
        name="total",
        module="t415",
        title="Total",
        entity=kind.child,
        sql=f"SELECT sum(qty) AS total FROM {kind.table} WHERE tenant_id = :tenant_id",
        columns=("total",),
        scope="aggregate",
        reads=(kind.child,),
        resolved_tables=((schema, name),),
        allowed_roles=(kind.role, OWNER_ROLE),
    )
    monkeypatch.setattr(query_reports, "load_query_report", lambda key, **kwargs: report)
    case = await _seed(pilot, kind)
    url = "/api/v1/reporting/run/query/t415.total"
    allowed = await case.call("POST", url, json={"params": {}})
    assert allowed.status_code == 200, allowed.text
    assert float(allowed.json()["rows"][0]["total"]) == 5
    restricted = await _apply(rule, case)
    refused = await restricted.call("POST", url, json={"params": {}})
    assert refused.status_code == 403, refused.text


# ---------------------------------------------------------------------------
# Guard: a new route that takes an entity key must be judged here
# ---------------------------------------------------------------------------
_RESOURCE = "/api/v1/resource/{entity}"
_ROW = f"{_RESOURCE}/{{document_id}}"
_IMPORT = "/api/v1/import_export/import/{entity}"
_EXPORT = "/api/v1/import_export/export/{entity}"

#: Route -> the ``PATHS`` entry, or the test, that covers it for child types.
COVERED_ROUTES: dict[str, str] = {
    f"GET {_RESOURCE}": "list",
    f"GET {_RESOURCE}/search": "search",
    f"GET {_RESOURCE}/aggregate": "aggregate",
    f"GET {_ROW}": "get",
    f"GET {_ROW}/rights": "rights",
    f"GET {_ROW}/timeline": "timeline",
    f"GET {_ROW}/comments": "comments",
    f"POST {_ROW}/comments": "add a comment",
    f"PATCH {_ROW}/comments/{{comment_id}}": "test_comments_on_a_hidden_row_are_out_of_reach",
    f"DELETE {_ROW}/comments/{{comment_id}}": "test_comments_on_a_hidden_row_are_out_of_reach",
    f"GET {_ROW}/mentionable": "mentionable",
    f"GET {_ROW}/attachments": "attachments",
    f"GET {_RESOURCE}/attachments/{{attachment_id}}": "attachment download",
    f"DELETE {_RESOURCE}/attachments/{{attachment_id}}": (
        "test_files_change_only_with_write_on_the_document"
    ),
    f"POST {_ROW}/attachments/uploads": "test_files_change_only_with_write_on_the_document",
    f"POST {_RESOURCE}/attachments/{{attachment_id}}/finalize": (
        "test_ids_of_hidden_files_and_shares_answer_like_unknown_ids"
    ),
    f"POST {_RESOURCE}": "test_direct_writes_stay_refused_without_telling_rows_apart",
    f"POST {_RESOURCE}/bulk": "test_direct_writes_stay_refused_without_telling_rows_apart",
    f"PATCH {_ROW}": "test_direct_writes_stay_refused_without_telling_rows_apart",
    f"DELETE {_ROW}": "test_direct_writes_stay_refused_without_telling_rows_apart",
    f"POST {_ROW}/actions/{{action}}": (
        "test_direct_writes_stay_refused_without_telling_rows_apart"
    ),
    f"POST {_IMPORT}": "test_rows_are_not_imported_on_their_own",
    f"POST {_IMPORT}/{{job_id}}/run": "test_rows_are_not_imported_on_their_own",
    f"POST {_EXPORT}": "export",
    f"GET {_EXPORT}/{{job_id}}": "export",
    f"GET {_EXPORT}/{{job_id}}/download": "export",
}
#: Route -> why it can show no row.
NO_ROWS: dict[str, str] = {
    f"POST {_RESOURCE}/attachments/uploads": "names no row",
    f"GET {_ROW}/children": "tree types only, and a child type is never a tree",
    f"GET {_ROW}/ancestors": "tree types only, and a child type is never a tree",
    "GET /api/v1/settings/{entity}": "singletons only, and a singleton is never a child type",
    "PATCH /api/v1/settings/{entity}": "singletons only, and a singleton is never a child type",
    f"GET {_IMPORT}/{{job_id}}": "the caller's own upload",
    f"GET {_IMPORT}/{{job_id}}/errors": "the caller's own upload",
    f"POST {_IMPORT}/{{job_id}}/preview": "the caller's own upload",
}


def test_every_entity_route_is_covered() -> None:
    """A route taking an entity key fails here until its access to rows is decided."""
    from erp_api.main import create_app

    routes = {
        f"{method.upper()} {path}"
        for path, item in create_app().openapi()["paths"].items()
        # /meta serves entity definitions and view settings, never documents.
        if re.search(r"\{entity(_key)?\}", path) and not path.startswith("/api/v1/meta/")
        for method in item
    }
    missing = sorted(routes - set(COVERED_ROUTES) - set(NO_ROWS))
    assert not missing, f"decide how these routes treat child rows (issue #415): {missing}"
    assert not sorted((set(COVERED_ROUTES) | set(NO_ROWS)) - routes)
    assert not set(COVERED_ROUTES) & set(NO_ROWS)


def test_the_covered_routes_name_what_exists() -> None:
    """Each value is a path of ``PATHS`` or a test in one of the access test files."""
    here = Path(__file__).parent
    tests: set[str] = set()
    for file in (Path(__file__), here / "test_access_table.py", here / "test_access_sharing.py"):
        tests |= set(re.findall(r"^async def (test_\w+)\(", file.read_text(), re.MULTILINE))
    unknown = sorted(set(COVERED_ROUTES.values()) - set(PATHS) - tests)
    assert not unknown, f"no such path or test: {unknown}"
