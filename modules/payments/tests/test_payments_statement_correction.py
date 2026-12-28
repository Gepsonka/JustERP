"""A bank statement that was imported wrongly can be replaced or deleted (issue #590).

Not while a line of it has a payment, and never by halves: a refusal leaves the
statement and all of its lines as they were.
"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from erp_core import errors
from erp_core.data import WriteEvent, write_hooks
from erp_payments import statements
from payments_helpers import (
    api_request,
    app_for,
    configure_advance,
    connect_admin,
    create_bank_account,
    create_payment,
    enable_modules,
    submit_doc,
)

pytestmark = pytest.mark.db

LINE = "payments.BankStatementLine"
STATEMENT = "payments.BankStatement"
PAYMENT = "payments.PaymentEntry"
IMPORT = "/api/v1/payments/statements/import"
MAPPING = {"date": "Date", "description": "Description", "amount": "Amount"}
#: Nothing in it shows whether the day or the month comes first.
OPEN_FILE = "Date;Description;Amount\n03.04.2026;A;5,00\n05.04.2026;B;7,00\n"
#: No other way to read it.
ONE_WAY = "Date;Description;Amount\n2026-04-03;A;5,00\n2026-04-05;B;7,00\n"
PAYMENT_WORKFLOW = {
    "workflow": "Payment approval",
    "states": [{"name": "New", "docstatus": 0}, {"name": "Posted", "docstatus": 1}],
    "transitions": [{"name": "Post", "from": "New", "to": "Posted", "roles": ["Tenant Admin"]}],
}


class Books:
    """One bank account and the requests that its person makes."""

    def __init__(self, app: Any, bank: str) -> None:
        self.app = app
        self.bank = bank

    async def send(self, text: str = OPEN_FILE, *, language: str = "en", **settings: Any) -> Any:
        body = {
            "bank_account": self.bank,
            "statement_date": "2026-05-31",
            "closing_balance": "12",
            "csv_text": text,
            "mapping": MAPPING,
        }
        return await api_request(
            self.app,
            "POST",
            IMPORT,
            json={**body, **settings},
            headers={"Accept-Language": language},
        )

    async def imported(self, text: str = OPEN_FILE, **settings: Any) -> dict[str, Any]:
        """The statement of an import that made one."""
        answer = await self.send(text, **settings)
        assert answer.status_code == 200, answer.text
        assert answer.json()["created"] is True
        statement: dict[str, Any] = answer.json()["statement"]
        return statement

    async def lines(self) -> list[dict[str, Any]]:
        listed = await api_request(
            self.app, "GET", f"/api/v1/resource/{LINE}?order_by=line_date&limit=100"
        )
        found: list[dict[str, Any]] = listed.json()["items"]
        return [line for line in found if line["bank_account"] == self.bank]

    async def dates(self) -> list[str]:
        return [line["line_date"] for line in await self.lines()]

    async def delete(self, statement: dict[str, Any], language: str = "en") -> Any:
        return await api_request(
            self.app,
            "DELETE",
            f"/api/v1/resource/{STATEMENT}/{statement['id']}",
            json={"version": statement["version"]},
            headers={"Accept-Language": language},
        )


async def _books(tenants: dict[str, Any], *, user: str = "admin", account: str = "6700") -> Books:
    role = {"admin": "Tenant Admin", "reconciler": "Bank Reconciliation"}[user]
    owner = app_for(tenants["users"]["admin"], ("Tenant Admin",))
    bank = await create_bank_account(
        owner, account=tenants["accounts"][account], bank_name=f"Bank {uuid4().hex[:8]}"
    )
    return Books(app_for(tenants["users"][user], (role,)), bank["id"])


async def test_a_statement_with_the_wrong_dates_is_replaced(
    payments_tenants: dict[str, Any],
) -> None:
    books = await _books(payments_tenants, user="reconciler")
    wrong = await books.imported(date_order="mdy")
    wrong_lines = [line["id"] for line in await books.lines()]
    assert await books.dates() == ["2026-03-04", "2026-05-04"]

    again = (await books.send(date_order="dmy")).json()
    assert (again["created"], again["lines_with_payment"]) == (False, 0)
    assert again["statement"]["id"] == wrong["id"]
    assert await books.dates() == ["2026-03-04", "2026-05-04"], "nothing without the question"

    right = await books.imported(date_order="dmy", replaces=wrong["id"])
    assert right["id"] != wrong["id"]
    assert await books.dates() == ["2026-04-03", "2026-04-05"]
    assert {line["statement"] for line in await books.lines()} == {right["id"]}

    # A second click, or somebody else: the file is there already, nothing is deleted.
    second = await books.send(date_order="dmy", replaces=wrong["id"])
    assert (second.status_code, second.json()["created"]) == (200, False)
    assert len(await books.lines()) == 2

    admin = await connect_admin()
    try:
        logged = await admin.fetch(
            "SELECT document_id FROM audit.change_log WHERE tenant_id = $1 AND action = 'delete'",
            payments_tenants["tenant_id"],
        )
    finally:
        await admin.close()
    assert {str(row["document_id"]) for row in logged} == {wrong["id"], *wrong_lines}


async def test_a_corrected_file_takes_the_place_of_the_wrong_one(
    payments_tenants: dict[str, Any],
) -> None:
    books = await _books(payments_tenants)
    wrong = await books.imported("Date;Description;Amount\n2026-04-03;A;50,0\n")
    right = await books.imported(
        "Date;Description;Amount\n2026-04-03;A;5,00\n", replaces=wrong["id"]
    )
    [line] = await books.lines()
    assert (Decimal(line["amount"]), line["statement"]) == (Decimal(5), right["id"])


@pytest.mark.parametrize(
    ("language", "undecided", "two_ways"),
    [
        ("en", "Nothing was imported. “03.04.2026” in row 2", "The file writes its dates in two"),
        ("hu", "Semmi sem került be. A(z) 2. sorban a(z) „03.04.2026”", "A fájl kétféleképpen"),
    ],
)
async def test_a_refused_replacement_leaves_the_statement(
    payments_tenants: dict[str, Any], language: str, undecided: str, two_ways: str
) -> None:
    """One file that can't be decided, and one that contradicts itself."""
    books = await _books(payments_tenants)
    wrong = await books.imported(date_order="mdy")
    kept = await books.lines()
    contradiction = "Date;Description;Amount\n13.04.2026;A;5,00\n04.14.2026;B;7,00\n"
    for text, said in ((OPEN_FILE, undecided), (contradiction, two_ways)):
        refused = await books.send(text, replaces=wrong["id"], language=language)
        assert refused.status_code == 400, refused.text
        assert said in refused.json()["detail"]
    assert await books.lines() == kept


async def test_only_a_statement_of_this_bank_account_is_replaced(
    payments_tenants: dict[str, Any],
) -> None:
    books = await _books(payments_tenants)
    other = await _books(payments_tenants, account="6701")
    theirs = await other.imported(date_order="dmy")
    foreign = await books.send(date_order="dmy", replaces=theirs["id"])
    assert foreign.status_code == 400, foreign.text
    assert len(await other.lines()) == 2
    for language, said in (("en", "The statement is gone"), ("hu", "A kivonat már nincs meg")):
        gone = await books.send(date_order="dmy", replaces=str(uuid4()), language=language)
        assert gone.status_code == 404, gone.text
        assert gone.json()["detail"].startswith(said)
    assert await books.lines() == []


async def test_a_deleted_statement_takes_its_lines_along(
    payments_tenants: dict[str, Any],
) -> None:
    """The way out for a file that went into the wrong bank account."""
    books = await _books(payments_tenants, user="reconciler")
    other = await _books(payments_tenants, account="6701")
    kept = await other.imported(date_order="dmy")
    statement = await books.imported(date_order="dmy")
    clerk = app_for(payments_tenants["users"]["clerk"], ("Payments User",))
    denied = await Books(clerk, books.bank).delete(statement)
    assert denied.status_code == 403, denied.text
    assert len(await books.lines()) == 2

    gone = await books.delete(statement)
    assert gone.status_code == 204, gone.text
    assert await books.lines() == []
    assert {line["statement"] for line in await other.lines()} == {kept["id"]}
    assert (await books.imported(date_order="dmy"))["id"] != statement["id"]


async def test_the_lines_need_the_right_as_well(
    payments_tenants: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under an access rule, lines can differ, so each of them is asked about."""
    books = await _books(payments_tenants)
    statement = await books.imported(date_order="dmy")
    asked: list[tuple[str, str]] = []

    async def under_a_rule(_engine: Any, _entity: str) -> bool:
        return False

    async def deny_the_second(_engine: Any, entity: str, right: str, _line: Any) -> None:
        asked.append((entity, right))
        if len(asked) > 1:
            raise errors.PermissionDenied("no")

    monkeypatch.setattr(statements, "sees_every_row", under_a_rule)
    monkeypatch.setattr(statements, "ensure_document_right", deny_the_second)
    refused = await books.delete(statement)
    assert refused.status_code == 403, refused.text
    assert asked == [(LINE, "delete")] * 2
    assert len(await books.lines()) == 2


async def test_a_statement_with_a_matched_line_stays(payments_tenants: dict[str, Any]) -> None:
    books = await _books(payments_tenants)
    await configure_advance(books.app, payments_tenants["accounts"]["6800"])
    statement = await books.imported(date_order="dmy")
    [line, _] = await books.lines()
    payment = await create_payment(
        books.app,
        payment_account=payments_tenants["accounts"]["6700"],
        bank_account=books.bank,
        amount="5.00",
    )
    paid = (await submit_doc(books.app, "payments.PaymentEntry", payment)).json()
    path = f"/api/v1/payments/statement-lines/{line['id']}"
    matched = await api_request(
        books.app, "POST", f"{path}/match", json={"payment_entry": paid["id"]}
    )
    assert matched.status_code == 200, matched.text
    kept = await books.lines()

    again = (await books.send(date_order="mdy")).json()
    assert (again["created"], again["lines_with_payment"]) == (False, 1)
    for language, said in (
        ("en", "because 1 line of it has a payment. Undo the match first."),
        ("hu", "mert 1 sorához fizetés tartozik. Előbb szüntesse meg az egyeztetést."),
    ):
        for refused in (
            await books.send(date_order="mdy", replaces=statement["id"], language=language),
            await books.delete(statement, language),
        ):
            assert refused.status_code == 409, refused.text
            assert said in refused.json()["detail"]
    assert await books.lines() == kept

    # The payment was not made from the line, so it is free without the match.
    await api_request(books.app, "POST", f"{path}/unmatch")
    assert (await books.delete(statement)).status_code == 204


async def test_a_payment_made_from_a_line_keeps_the_statement(
    payments_tenants: dict[str, Any],
) -> None:
    """Else a second import offers the line again, and it is paid twice."""
    books = await _books(payments_tenants)
    await configure_advance(books.app, payments_tenants["accounts"]["6800"])
    statement = await books.imported(date_order="dmy")
    [line, _] = await books.lines()
    admin = await connect_admin()
    try:
        await admin.execute(
            "INSERT INTO meta.customization (tenant_id, target, kind, payload)"
            " VALUES ($1, 'payments.PaymentEntry', 'workflow', $2::jsonb)",
            payments_tenants["tenant_id"],
            json.dumps(PAYMENT_WORKFLOW),
        )
        made = await api_request(
            books.app,
            "POST",
            f"/api/v1/payments/statement-lines/{line['id']}/create-payment",
            json={"party": "ACME"},
        )
        payment = made.json()["payment"]
        assert (payment["docstatus"], made.json()["line"]["status"]) == (0, "Unmatched")
        assert (await books.delete(statement)).status_code == 409
        dropped = await api_request(
            books.app,
            "DELETE",
            f"/api/v1/resource/payments.PaymentEntry/{payment['id']}",
            json={"version": payment["version"]},
        )
        assert dropped.status_code == 204, dropped.text
        assert (await books.delete(statement)).status_code == 204
    finally:
        await admin.execute(
            "DELETE FROM meta.customization WHERE tenant_id = $1", payments_tenants["tenant_id"]
        )
        await admin.close()


async def test_deleting_waits_for_a_line_that_is_being_matched(
    payments_tenants: dict[str, Any],
) -> None:
    books = await _books(payments_tenants)
    await configure_advance(books.app, payments_tenants["accounts"]["6800"])
    statement = await books.imported(date_order="dmy")
    [line, _] = await books.lines()
    payment = await create_payment(
        books.app,
        payment_account=payments_tenants["accounts"]["6700"],
        bank_account=books.bank,
        amount="5.00",
    )
    admin = await connect_admin()
    try:
        async with admin.transaction():
            await admin.execute(
                "UPDATE payments.bank_statement_line SET payment_entry = $2, status = 'Matched',"
                " matched_amount = 5 WHERE id = $1",
                UUID(line["id"]),
                UUID(payment["id"]),
            )
            deleting = asyncio.create_task(books.delete(statement))
            done, _ = await asyncio.wait([deleting], timeout=1)
            assert not done, "it waits for the line"
        refused = await asyncio.wait_for(deleting, timeout=30)
        assert refused.status_code == 409, refused.text
        assert len(await books.lines()) == 2
    finally:
        await admin.close()


async def test_an_import_waits_for_a_statement_that_is_being_deleted(
    payments_tenants: dict[str, Any],
) -> None:
    """Else it skips a line that both files have, and the line is in neither."""
    books = await _books(payments_tenants)
    await books.imported(date_order="dmy")
    admin = await connect_admin()
    try:
        async with admin.transaction():
            await admin.execute(
                "DELETE FROM payments.bank_statement_line WHERE bank_account = $1",
                UUID(books.bank),
            )
            importing = asyncio.create_task(
                books.send(OPEN_FILE + "06.04.2026;C;9,00\n", date_order="dmy")
            )
            done, _ = await asyncio.wait([importing], timeout=1)
            assert not done, "it waits for the lines"
        answer = await asyncio.wait_for(importing, timeout=30)
        assert (answer.status_code, answer.json()["line_count"]) == (200, 3), answer.text
    finally:
        await admin.close()


async def test_a_long_statement_is_deleted_in_one_statement(
    payments_tenants: dict[str, Any],
) -> None:
    books = await _books(payments_tenants)
    rows = "".join(f"2026-04-03;Line {index};{index + 1}\n" for index in range(200))
    statement = await books.imported("Date;Description;Amount\n" + rows)
    events: list[tuple[str, int]] = []

    async def record(event: WriteEvent) -> None:
        events.append((event.op, len(event.changes)))

    registration = write_hooks.register("payments.bank_statement_line", record, when="after")
    try:
        assert (await books.delete(statement)).status_code == 204
    finally:
        registration.remove()
    assert events == [("delete", 200)]


async def test_a_line_is_the_same_with_and_without_a_zero_at_the_end(
    payments_tenants: dict[str, Any],
) -> None:
    books = await _books(payments_tenants)
    await books.imported("Date;Description;Amount\n2026-04-03;A;2000,5\n2026-04-04;B;300\n")
    later = await books.send(
        "Date;Description;Amount\n2026-04-03;A;2000.50\n2026-04-04;B;300.00\n2026-04-05;C;1.00\n"
    )
    assert later.json()["line_count"] == 1, later.text
    assert await books.dates() == ["2026-04-03", "2026-04-04", "2026-04-05"]


async def test_an_import_says_how_it_read_the_file(payments_tenants: dict[str, Any]) -> None:
    """One mistyped date, 04.13.2026, proves the wrong order for all the others."""
    books = await _books(payments_tenants)
    typo = "Date;Description;Amount\n03.04.2026;A;1.234\n04.13.2026;B;7,00\n"
    said = (await books.send(typo)).json()["read_as"]
    assert said == [
        {"field": "date", "row": 2, "written": "03.04.2026", "value": "2026-03-04"},
        {"field": "amount", "row": 2, "written": "1.234", "value": "1234"},
    ]
    clear = await books.send("Date;Description;Amount\n2026-04-03;A;5,00\n")
    assert clear.json()["read_as"] == []


async def _pay(books: Books, line: dict[str, Any]) -> Any:
    return await api_request(
        books.app,
        "POST",
        f"/api/v1/payments/statement-lines/{line['id']}/create-payment",
        json={"party": "ACME"},
    )


async def _unmatch(books: Books, line: dict[str, Any]) -> None:
    undone = await api_request(
        books.app, "POST", f"/api/v1/payments/statement-lines/{line['id']}/unmatch"
    )
    assert undone.status_code == 200, undone.text


async def _act(books: Books, payment: dict[str, Any], action: str, language: str = "en") -> Any:
    return await api_request(
        books.app,
        "POST",
        f"/api/v1/resource/{PAYMENT}/{payment['id']}/actions/{action}",
        json={"version": payment["version"]},
        headers={"Accept-Language": language},
    )


async def _payable(tenants: dict[str, Any]) -> tuple[Books, dict[str, Any], dict[str, Any]]:
    """Books with an imported statement, and the line of 5.00 on it."""
    books = await _books(tenants)
    await configure_advance(books.app, tenants["accounts"]["6800"])
    statement = await books.imported(ONE_WAY)
    [line, _] = await books.lines()
    return books, statement, line


async def _standing(books: Books) -> list[str]:
    """The submitted and draft payments of the bank account."""
    listed = await api_request(books.app, "GET", f"/api/v1/resource/{PAYMENT}?limit=100")
    return [
        payment["name"]
        for payment in listed.json()["items"]
        if payment["bank_account"] == books.bank and payment["docstatus"] < 2
    ]


@pytest.mark.parametrize("way", ["replace", "delete"])
async def test_a_line_that_comes_back_is_paid_once(
    payments_tenants: dict[str, Any], way: str
) -> None:
    """A cancelled payment of the old line and the new line can't both be paid."""
    books, statement, line = await _payable(payments_tenants)
    first = (await _pay(books, line)).json()["payment"]
    await _unmatch(books, line)
    cancelled = (await _act(books, first, "cancel")).json()
    if way == "replace":
        await books.imported(ONE_WAY, replaces=statement["id"])
    else:
        assert (await books.delete(statement)).status_code == 204
        await books.imported(ONE_WAY)
    [back, _] = await books.lines()
    assert back["id"] != line["id"]

    second = await _pay(books, back)
    assert second.status_code == 200, second.text
    refused = await _act(books, cancelled, "amend")
    assert refused.status_code == 409, refused.text
    name = second.json()["payment"]["name"]
    assert name in refused.json()["detail"]
    assert await _standing(books) == [name]

    # Without the second payment, the amendment pays the line that came back.
    await _unmatch(books, back)
    assert (await _act(books, second.json()["payment"], "cancel")).status_code == 200
    amended = await _act(books, cancelled, "amend")
    assert amended.status_code == 200, amended.text
    assert amended.json()["statement_line"] == back["id"]
    assert (await _pay(books, back)).status_code == 409


async def test_a_payment_that_another_line_had_is_still_the_payment_of_its_own(
    payments_tenants: dict[str, Any],
) -> None:
    books, statement, line = await _payable(payments_tenants)
    first = (await _pay(books, line)).json()["payment"]
    await _unmatch(books, line)
    await books.imported("Date;Description;Amount\n2026-04-20;Other;5,00\n")
    [other] = [item for item in await books.lines() if item["description"] == "Other"]
    matched = await api_request(
        books.app,
        "POST",
        f"/api/v1/payments/statement-lines/{other['id']}/match",
        json={"payment_entry": first["id"]},
    )
    assert matched.status_code == 200, matched.text
    assert (await books.delete(statement)).status_code == 204
    await books.imported(ONE_WAY)
    await _unmatch(books, other)

    [back] = [item for item in await books.lines() if item["description"] == "A"]
    refused = await _pay(books, back)
    assert refused.status_code == 409, refused.text
    assert first["name"] in refused.json()["detail"]
    assert await _standing(books) == [first["name"]]


@pytest.mark.parametrize(
    ("language", "said"),
    [
        ("en", "can't be amended, because the bank statement line it was made from is no longer"),
        ("hu", "nem módosítható, mert már nincs meg az a kivonatsor, amelyből létrejött"),
    ],
)
async def test_a_payment_is_not_amended_when_its_line_was_read_in_another_way(
    payments_tenants: dict[str, Any], language: str, said: str
) -> None:
    """Nothing shows that the corrected line and the payment are about the same money."""
    books = await _books(payments_tenants)
    await configure_advance(books.app, payments_tenants["accounts"]["6800"])
    wrong = await books.imported(date_order="mdy")
    [line, _] = await books.lines()
    first = (await _pay(books, line)).json()["payment"]
    await _unmatch(books, line)
    cancelled = (await _act(books, first, "cancel")).json()
    await books.imported(date_order="dmy", replaces=wrong["id"])
    refused = await _act(books, cancelled, "amend", language)
    assert refused.status_code == 409, refused.text
    assert first["name"] in refused.json()["detail"]
    assert said in refused.json()["detail"]
    assert await _standing(books) == []


async def test_a_line_with_a_payment_is_not_deleted_on_its_own(
    payments_tenants: dict[str, Any],
) -> None:
    """Else its statement could go next, and the line come back unpaid."""
    books, statement, line = await _payable(payments_tenants)
    payment = (await _pay(books, line)).json()["payment"]
    await _unmatch(books, line)

    async def delete_line(language: str = "en") -> Any:
        [now] = [item for item in await books.lines() if item["id"] == line["id"]]
        return await api_request(
            books.app,
            "DELETE",
            f"/api/v1/resource/{LINE}/{line['id']}",
            json={"version": now["version"]},
            headers={"Accept-Language": language},
        )

    for language, said in (
        ("en", "Cancel the payment first, or delete it if it is a draft."),
        ("hu", "Előbb sztornózza a fizetést, vagy ha piszkozat, törölje."),
    ):
        refused = await delete_line(language)
        assert refused.status_code == 409, refused.text
        assert payment["name"] in refused.json()["detail"]
        assert said in refused.json()["detail"]
    assert (await books.delete(statement)).status_code == 409
    assert (await _pay(books, line)).status_code == 409
    assert await _standing(books) == [payment["name"]]

    assert (await _act(books, payment, "cancel")).status_code == 200
    assert (await delete_line()).status_code == 204


async def test_deleting_a_line_waits_for_the_payment_being_made_from_it(
    payments_tenants: dict[str, Any],
) -> None:
    books, _, line = await _payable(payments_tenants)
    paid, deleted = await asyncio.gather(
        _pay(books, line),
        api_request(
            books.app,
            "DELETE",
            f"/api/v1/resource/{LINE}/{line['id']}",
            json={"version": line["version"]},
        ),
    )
    # Whoever came first; never a payment whose line is gone.
    left = [item["id"] for item in await books.lines()]
    if paid.status_code == 200:
        assert deleted.status_code in {400, 409}, deleted.text
        assert line["id"] in left
    else:
        assert (paid.status_code, deleted.status_code) == (404, 204), paid.text
        assert await _standing(books) == []


@pytest.mark.parametrize("person", ["admin", "reconciler"])
async def test_nobody_changes_what_tells_a_line_from_others(
    payments_tenants: dict[str, Any], person: str
) -> None:
    """With another fingerprint, the line would look unpaid and could be paid again."""
    books, _, line = await _payable(payments_tenants)
    payment = (await _pay(books, line)).json()["payment"]
    await _unmatch(books, line)
    [line, _] = await books.lines()
    role = {"admin": "Tenant Admin", "reconciler": "Bank Reconciliation"}[person]
    app = app_for(payments_tenants["users"][person], (role,))
    path = f"/api/v1/resource/{LINE}"
    change = {"version": line["version"], "fingerprint": "changed"}

    patched = await api_request(app, "PATCH", f"{path}/{line['id']}", json=change)
    assert patched.status_code == 400, patched.text
    assert [error["field"] for error in patched.json()["errors"]] == ["fingerprint"]
    bulk = {"mode": "update", "items": [{"id": line["id"], **change}]}
    assert (await api_request(app, "POST", f"{path}/bulk", json=bulk)).status_code == 400
    new = {
        **{key: line[key] for key in ("bank_account", "statement", "line_date", "amount")},
        "description": "By hand",
        "fingerprint": "chosen",
    }
    assert (await api_request(app, "POST", path, json=new)).status_code == 400
    # So the form shows it, but offers no input.
    meta = (await api_request(app, "GET", f"/api/v1/meta/{LINE}")).json()
    assert [f["read_only"] for f in meta["fields"] if f["name"] == "fingerprint"] == [True]

    assert await books.lines() == [line, (await books.lines())[1]]
    assert (await _pay(books, line)).status_code == 409
    assert await _standing(books) == [payment["name"]]


async def test_a_file_import_does_not_change_it_either(payments_tenants: dict[str, Any]) -> None:
    admin = await connect_admin()
    try:
        await enable_modules(admin, payments_tenants["tenant_id"], ("import_export",))
    finally:
        await admin.close()
    books, _, line = await _payable(payments_tenants)
    route = f"/api/v1/import_export/import/{LINE}"
    file = b"Text,Reference,Mark\nA,R-1,changed\n"
    uploaded = await api_request(
        books.app, "POST", route, files={"file": ("lines.csv", file, "text/csv")}
    )
    assert uploaded.status_code == 201, uploaded.text
    offered = {field["name"] for field in uploaded.json()["fields"]}
    assert "description" in offered
    assert "fingerprint" not in offered
    columns = {"Text": "description", "Reference": "reference"}
    for mapping, status in (({**columns, "Mark": "fingerprint"}, 400), (columns, 200)):
        ran = await api_request(
            books.app,
            "POST",
            f"{route}/{uploaded.json()['job']['id']}/run",
            json={"mode": "update", "key_field": "description", "column_mapping": mapping},
        )
        assert ran.status_code == status, ran.text
        assert ("non-writable field(s) fingerprint" in ran.text) == (status == 400)
    [now, _] = await books.lines()
    assert (now["reference"], now["fingerprint"]) == ("R-1", line["fingerprint"])


async def test_a_line_entered_by_hand_is_the_one_of_the_file(
    payments_tenants: dict[str, Any],
) -> None:
    books = await _books(payments_tenants)
    statement = await books.imported("Date;Description;Amount\n2026-04-05;B;7,00\n")
    by_hand = await api_request(
        books.app,
        "POST",
        f"/api/v1/resource/{LINE}",
        json={
            "bank_account": books.bank,
            "statement": statement["id"],
            "line_date": "2026-04-03",
            "description": " A ",
            "amount": "5.0",
        },
    )
    assert by_hand.status_code == 201, by_hand.text
    assert (await books.send(ONE_WAY)).json()["line_count"] == 0


@pytest.mark.parametrize(
    ("language", "said"),
    [
        ("en", "the bank statement line it was made from is matched with {} now"),
        ("hu", "a kivonatsort, amelyből létrejött, már a(z) {} fizetéssel egyeztették"),
    ],
)
async def test_a_payment_is_not_amended_when_another_one_is_matched_to_its_line(
    payments_tenants: dict[str, Any], language: str, said: str
) -> None:
    """One that somebody entered by hand; it does not know the line it pays."""
    books, _, line = await _payable(payments_tenants)
    first = (await _pay(books, line)).json()["payment"]
    await _unmatch(books, line)
    cancelled = (await _act(books, first, "cancel")).json()
    draft = await create_payment(
        books.app,
        payment_account=payments_tenants["accounts"]["6700"],
        bank_account=books.bank,
        amount="5.00",
    )
    other = (await submit_doc(books.app, PAYMENT, draft)).json()
    match = await api_request(
        books.app,
        "POST",
        f"/api/v1/payments/statement-lines/{line['id']}/match",
        json={"payment_entry": other["id"]},
    )
    assert match.status_code == 200, match.text

    refused = await _act(books, cancelled, "amend", language)
    assert refused.status_code == 409, refused.text
    assert first["name"] in refused.json()["detail"]
    assert said.format(other["name"]) in refused.json()["detail"]
    assert await _standing(books) == [other["name"]]

    await _unmatch(books, line)
    assert (await _act(books, cancelled, "amend")).status_code == 200


async def test_a_line_that_moved_to_another_bank_account_is_found(
    payments_tenants: dict[str, Any],
) -> None:
    books, _, line = await _payable(payments_tenants)
    other = await _books(payments_tenants, account="6701")
    first = (await _pay(books, line)).json()["payment"]
    await _unmatch(books, line)
    cancelled = (await _act(books, first, "cancel")).json()
    [line, _] = await books.lines()
    moved = await api_request(
        books.app,
        "PATCH",
        f"/api/v1/resource/{LINE}/{line['id']}",
        json={"version": line["version"], "bank_account": other.bank},
    )
    assert moved.status_code == 200, moved.text
    amended = await _act(books, cancelled, "amend")
    assert amended.status_code == 200, amended.text
    assert amended.json()["statement_line"] == line["id"]
