"""Attacks on the configuration routes (``isolation_kit``, issue #458).

A document names what it configures and holds no id, so what is checked here
is that a company's export and plan show nothing of another company.
"""

from __future__ import annotations

import json
from typing import Any

from isolation_kit import Call, Company, NoIds, Prepared

API = "/api/v1/config"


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


ROUTES = [
    NoIds(f"GET {API}/export", "everything the company configured", _export),
    NoIds(f"POST {API}/plan", "a document of names", _send),
    NoIds(f"POST {API}/apply", "a document of names", _send, done=_applied),
]
