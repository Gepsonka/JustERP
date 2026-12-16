"""Reference-data fixtures: idempotent per-tenant seeding.

``ensure_fixtures`` loads the ISO 4217 currencies, the ISO 3166
countries and the standard unit set shipped under ``data/`` into one
tenant. It is safe to run any number of times: existing rows (matched on
their business keys — currency code, unit symbol, country alpha-2) are
left untouched, so tenant edits are never clobbered. Run it after
enabling ``masterdata`` for a tenant::

    await ensure_fixtures(connection, tenant_id=tenant_id)

The fixture sources are plain ISO knowledge transcribed into this
module's ``data/`` directory — no dataset or package dependency.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from importlib import resources
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import yaml
from erp_core.sdk import Table, insert_many

if TYPE_CHECKING:
    import asyncpg

__all__ = ["ensure_fixtures", "load_fixture_data"]

_STAMP_COLUMNS = ("owner_id", "created_by", "modified_by", "created_at", "modified_at")

CURRENCY = Table(
    "masterdata.currency",
    columns=(
        "name",
        "code",
        "currency_name",
        "symbol",
        "decimal_places",
        "rounding",
        "active",
        *_STAMP_COLUMNS,
        "version",
        "modified_at",
    ),
)
UOM = Table(
    "masterdata.uom",
    columns=(
        "name",
        "uom_name",
        "symbol",
        "category",
        "active",
        *_STAMP_COLUMNS,
        "version",
        "modified_at",
    ),
)
COUNTRY = Table(
    "masterdata.country",
    columns=(
        "name",
        "alpha2",
        "alpha3",
        "country_name",
        "numeric_code",
        "calling_code",
        "currency",
        "active",
        *_STAMP_COLUMNS,
        "version",
        "modified_at",
    ),
)
UOM_CONVERSION = Table(
    "masterdata.uom_conversion",
    columns=("name", "from_uom", "to_uom", "factor", *_STAMP_COLUMNS, "version", "modified_at"),
)


def _stamp(user_id: UUID | None, now: datetime) -> dict[str, Any]:
    """The ownership and audit columns every seeded row carries."""
    return {
        "owner_id": user_id,
        "created_by": user_id,
        "modified_by": user_id,
        "created_at": now,
        "modified_at": now,
    }


def _read_yaml(package: str, name: str) -> dict[str, Any]:
    """Read one ``data/*.yaml`` fixture file from this package."""
    text = resources.files(package).joinpath(f"data/{name}").read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    if not isinstance(data, dict):
        raise ValueError(f"Fixture {name} must be a mapping at the top level.")
    return data


def load_fixture_data() -> dict[str, list[dict[str, Any]]]:
    """Load every fixture table (currencies, countries, units, conversions).

    Returns ``{"currencies": [...], "countries": [...], "units": [...],
    "conversions": [...]}`` with raw YAML rows. Pure and offline — tests
    assert on the shipped data without a database.
    """
    package = __name__.rsplit(".", 1)[0]
    currencies = _read_yaml(package, "currencies.yaml").get("currencies", [])
    countries = _read_yaml(package, "countries.yaml").get("countries", [])
    uoms = _read_yaml(package, "uoms.yaml")
    units = uoms.get("units", [])
    conversions = uoms.get("conversions", [])
    for key, rows in (
        ("currencies", currencies),
        ("countries", countries),
        ("units", units),
        ("conversions", conversions),
    ):
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError(f"Fixture {key} must be a list of mappings.")
    return {
        "currencies": list(currencies),
        "countries": list(countries),
        "units": list(units),
        "conversions": list(conversions),
    }


async def _existing(
    connection: asyncpg.Connection, table: str, key_column: str, tenant_id: UUID
) -> dict[str, UUID]:
    """Live ``{business key: id}`` rows of one fixture table for the tenant."""
    rows = await connection.fetch(
        f"select id, {key_column} from masterdata.{table}"
        " where tenant_id = $1 and deleted_at is null",
        tenant_id,
    )
    return {str(row[key_column]): UUID(str(row["id"])) for row in rows}


async def ensure_fixtures(
    connection: asyncpg.Connection, *, tenant_id: UUID, user_id: UUID | None = None
) -> dict[str, int]:
    """Seed the tenant's reference data; returns rows inserted per table.

    Insert-only and idempotent: a repeat run (or a fixture added by a
    later module version) inserts only what is missing. Existing rows are
    never updated, so tenant renames and deactivations survive reseeding.
    """
    data = load_fixture_data()
    now = datetime.now(UTC)
    inserted: dict[str, int] = {"currency": 0, "uom": 0, "country": 0, "uom_conversion": 0}

    have_currencies = await _existing(connection, "currency", "code", tenant_id)
    currencies: list[dict[str, Any]] = []
    for row in data["currencies"]:
        if row["code"] in have_currencies:
            continue
        new_id = uuid4()
        currencies.append(
            {
                "id": new_id,
                "name": f"CURR-{row['code']}",
                "code": row["code"],
                "currency_name": row["name"],
                "symbol": row.get("symbol"),
                "decimal_places": int(row.get("decimal_places", 2)),
                "rounding": "half_up",
                "active": True,
                **_stamp(user_id, now),
            }
        )
        have_currencies[row["code"]] = new_id
    await insert_many(connection, CURRENCY, currencies, tenant_id=tenant_id)
    inserted["currency"] = len(currencies)

    have_uoms = await _existing(connection, "uom", "symbol", tenant_id)
    uoms: list[dict[str, Any]] = []
    for row in data["units"]:
        if row["symbol"] in have_uoms:
            continue
        new_id = uuid4()
        uoms.append(
            {
                "id": new_id,
                "name": f"UOM-{row['symbol']}",
                "uom_name": row["name"],
                "symbol": row["symbol"],
                "category": row["category"],
                "active": True,
                **_stamp(user_id, now),
            }
        )
        have_uoms[row["symbol"]] = new_id
    await insert_many(connection, UOM, uoms, tenant_id=tenant_id)
    inserted["uom"] = len(uoms)

    have_countries = await _existing(connection, "country", "alpha2", tenant_id)
    countries: list[dict[str, Any]] = []
    for row in data["countries"]:
        if row["alpha2"] in have_countries:
            continue
        currency_code = row.get("currency")
        currency_id = have_currencies.get(str(currency_code)) if currency_code else None
        new_id = uuid4()
        countries.append(
            {
                "id": new_id,
                "name": f"CTRY-{row['alpha2']}",
                "alpha2": row["alpha2"],
                "alpha3": row["alpha3"],
                "country_name": row["name"],
                "numeric_code": row.get("numeric"),
                "calling_code": row.get("calling"),
                "currency": currency_id,
                "active": True,
                **_stamp(user_id, now),
            }
        )
        have_countries[row["alpha2"]] = new_id
    await insert_many(connection, COUNTRY, countries, tenant_id=tenant_id)
    inserted["country"] = len(countries)

    existing_pairs = {
        (str(row["from_uom"]), str(row["to_uom"]))
        for row in await connection.fetch(
            "select from_uom, to_uom from masterdata.uom_conversion"
            " where tenant_id = $1 and deleted_at is null",
            tenant_id,
        )
    }
    conversions: list[dict[str, Any]] = []
    for row in data["conversions"]:
        from_id = have_uoms.get(str(row["from"]))
        to_id = have_uoms.get(str(row["to"]))
        if from_id is None or to_id is None:
            continue
        if (str(from_id), str(to_id)) in existing_pairs:
            continue
        conversions.append(
            {
                "id": uuid4(),
                "name": f"UOMC-{row['from']}-{row['to']}",
                "from_uom": from_id,
                "to_uom": to_id,
                "factor": Decimal(str(row["factor"])),
                **_stamp(user_id, now),
            }
        )
    await insert_many(connection, UOM_CONVERSION, conversions, tenant_id=tenant_id)
    inserted["uom_conversion"] = len(conversions)
    return inserted
