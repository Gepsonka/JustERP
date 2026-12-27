"""Attacks on the configuration routes (``isolation_kit``, issue #458).

A document names what it configures, so a company's export and plan must show
nothing of another company. Some values in it are ids: a link in a settings
record, the default of a link field, the company of a theme.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from accounting_attacks import chart
from crm_attacks import customer
from isolation_kit import Attack, Call, Company, Ids, Known, NoIds, Prepared

API = "/api/v1/config"
SETTINGS = "invoicing.InvoiceSettings"
#: Ticket #571: links in settings are taken without a look at the record.
NOT_CHECKED = 571


def _document(c: Company) -> str:
    """A custom field labelled with the company's marker."""
    field = {"name": "x_marked", "type": "data", "label": c.marker}
    customization = {"target": "crm.Customer", "kind": "custom_field", "payload": field}
    return json.dumps({"format_version": 1, "kinds": {"customizations": [customization]}})


async def _configured(c: Company) -> str:
    text = _document(c)
    await c.ok("POST", f"{API}/apply", content=text)
    return text


async def _export(c: Company) -> Prepared:
    await c.once(_configured)
    return Prepared(call=lambda _i: Call())


async def _send(c: Company) -> Prepared:
    text = await c.once(_configured)
    return Prepared(call=lambda _i: Call(content=text))


def _applied(body: Any) -> bool:
    return bool(body["ok"])


def _file(**kinds: list[dict[str, Any]]) -> str:
    return json.dumps({"format_version": 1, "kinds": kinds})


def _settings(values: dict[str, Any]) -> str:
    return _file(settings=[{"entity": SETTINGS, "values": values}])


async def _account(c: Company) -> str:
    accounts = await c.once(chart)
    return str(accounts["income"])


async def _income_account(c: Company) -> Prepared:
    return Prepared(
        ids={"account": await c.once(_account)},
        call=lambda i: Call(content=_settings({"income_account": i["account"]})),
    )


async def _custom_link(c: Company) -> str:
    """A link field of the company's own on the invoice settings."""
    field = {"name": "x_buyer", "type": "link", "target": "crm.Customer", "label": "Buyer"}
    added = {"target": SETTINGS, "kind": "custom_field", "payload": field}
    await c.ok("POST", f"{API}/apply", content=_file(customizations=[added]))
    return str(field["name"])


async def _custom_setting(c: Company) -> Prepared:
    name = await c.once(_custom_link)
    record = await c.once(customer)
    return Prepared(
        ids={"customer": record["id"]},
        call=lambda i: Call(content=_settings({"custom": {name: i["customer"]}})),
    )


async def _made_fields(_c: Company) -> list[str]:
    return []


async def _default_of_a_link(c: Company) -> Prepared:
    """A new field each time: a default is only taken with the field."""
    record = await c.once(customer)
    made = await c.once(_made_fields)

    async def call(i: Ids) -> Call:
        # The plan of the next request would list the field of this one.
        while made:
            await c.send("DELETE", f"/api/v1/meta/{SETTINGS}/custom-fields/{made.pop()}")
        name = f"x_to_{uuid.uuid4().hex[:8]}"
        made.append(name)
        field = {
            "name": name,
            "type": "link",
            "target": "crm.Customer",
            "label": "Sold to",
            "default": i["customer"],
        }
        added = {"target": SETTINGS, "kind": "custom_field", "payload": field}
        return Call(content=_file(customizations=[added]), varies=name)

    return Prepared(ids={"customer": record["id"]}, call=call)


async def _company(c: Company) -> str:
    made = await c.create("core.Company", {"company_name": c.unique("company-")})
    return str(made["id"])


async def _company_theme(c: Company) -> Prepared:
    theme = {
        "id": "test",
        "name": "Test",
        "extends": "justerp",
        "colors": {"primary": {"light": "#1d4f91", "dark": "#7fb0f0"}},
    }
    return Prepared(
        ids={"company": await c.once(_company)},
        call=lambda i: Call(
            content=_file(
                customizations=[
                    {
                        "target": f"theme/company/{i['company']}",
                        "kind": "theme",
                        "payload": theme,
                    }
                ]
            )
        ),
    )


_HOLDS = (
    "content.kinds.settings[].values.income_account",
    "content.kinds.settings[].values.custom.x_buyer",
    "content.kinds.customizations[].payload.default",
    "content.kinds.customizations[].target",
)
#: What the walk finds until #571 is done.
_STORED_SETTING = Known(NOT_CHECKED, r"A's row in invoicing\.invoice_settings names B's")
_STORED_DEFAULT = Known(NOT_CHECKED, r"A's row in meta\.\w+ names B's")
_NO_CHECK = Known(NOT_CHECKED, r"apply with B's account: 500 ")

ROUTES = [
    NoIds(f"GET {API}/export", "everything the company configured", _export),
    Attack(f"POST {API}/plan", _income_account, holds=_HOLDS),
    Attack(f"POST {API}/plan", _custom_setting),
    Attack(f"POST {API}/plan", _default_of_a_link),
    Attack(f"POST {API}/plan", _company_theme),
    Attack(f"POST {API}/apply", _income_account, done=_applied, holds=_HOLDS, known=_NO_CHECK),
    Attack(f"POST {API}/apply", _custom_setting, done=_applied, known=_STORED_SETTING),
    Attack(f"POST {API}/apply", _default_of_a_link, done=_applied, known=_STORED_DEFAULT),
    Attack(f"POST {API}/apply", _company_theme, done=_applied),
]
