"""Entities made in the app for tests: what two companies call the same is different (#564)."""

from __future__ import annotations

import copy
from typing import Any

from isolation_kit import Company

DEFINITIONS = "/api/v1/entity-definitions"

#: Rows of a vehicle's document.
TRIP: dict[str, Any] = {
    "entity": "Trip",
    "label": "Trip",
    "is_child": True,
    "fields": [
        {"name": "place", "type": "data", "label": "Place", "required": True},
        {"name": "km", "type": "int", "label": "Kilometres"},
    ],
}

VEHICLE: dict[str, Any] = {
    "entity": "Vehicle",
    "label": "Vehicle",
    "submittable": True,
    "attachments": True,
    "naming": {"series": "VEH-.####"},
    "title_field": "title",
    "search_fields": ["title", "remarks"],
    "fields": [
        {"name": "title", "type": "data", "label": "Title", "required": True, "in_list_view": True},
        {"name": "plate", "type": "data", "label": "Plate", "unique": True, "in_filter": True},
        {
            "name": "kind",
            "type": "select",
            "label": "Kind",
            "in_filter": True,
            "options": {"choices": ["Car", "Van"]},
        },
        {"name": "price", "type": "decimal", "label": "Price", "in_list_view": True},
        {"name": "seats", "type": "int", "label": "Seats"},
        {"name": "bought", "type": "date", "label": "Bought", "in_filter": True},
        {"name": "seen", "type": "datetime", "label": "Seen", "in_filter": True},
        {"name": "electric", "type": "check", "label": "Electric"},
        {"name": "remarks", "type": "long_text", "label": "Remarks"},
        {"name": "company", "type": "link", "label": "Company", "target": "core.Company"},
        {"name": "replaces", "type": "link", "label": "Replaces", "target": "custom.Vehicle"},
        {"name": "secret", "type": "data", "label": "Secret", "permlevel": 1},
        {"name": "trips", "type": "table", "label": "Trips", "target": "custom.Trip"},
    ],
}


def changed(definition: dict[str, Any], **options: Any) -> dict[str, Any]:
    """A copy of a definition with other options."""
    return {**copy.deepcopy(definition), **options}


def with_field(definition: dict[str, Any], **field: Any) -> dict[str, Any]:
    """A copy with one more field, or with the options of the field of this name changed."""
    result = copy.deepcopy(definition)
    known = next((item for item in result["fields"] if item["name"] == field["name"]), None)
    if known is None:
        result["fields"].append(field)
    else:
        known.update(field)
    return result


async def apply(
    company: Company, definition: dict[str, Any], permissions: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """Make the entity, or change the one of this name, and take it into use."""
    key = f"custom.{definition['entity']}"
    body = {"definition": definition, "permissions": permissions or []}
    found = await company.send("GET", f"{DEFINITIONS}/{key}")
    if found.status_code == 404:
        draft = await company.ok("POST", DEFINITIONS, json=body)
    else:
        version = found.json()["version"]
        draft = await company.ok("PUT", f"{DEFINITIONS}/{key}", json={**body, "version": version})
    applied: dict[str, Any] = await company.ok(
        "POST", f"{DEFINITIONS}/{key}/apply", json={"version": draft["version"]}
    )
    return applied


async def make_vehicles(company: Company) -> None:
    """The document and its rows, in use."""
    await apply(company, TRIP)
    await apply(company, VEHICLE)
