"""Deterministic Customer row generation (pure, unit-tested).

Same ``(seed, tenant slug, row offset)`` always yields the same rows, so a
re-seed after ``cleanup`` reproduces the table content (except surrogate
``id``/timestamps, which the database assigns). Bulk loading itself lives
in :mod:`erp_bench.seed` and deliberately skips the audit hook and the
outbox: those are per-request side effects of the write path, and firing
them for 1M bulk rows would measure the seed, not the API.
"""

from __future__ import annotations

import json
import random
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

#: Realistic name parts; several contain "son" for the LIKE-filter scenario.
FIRST_NAMES = (
    "Amara",
    "Tunde",
    "Priya",
    "Mateo",
    "Yuki",
    "Jonas",
    "Aisha",
    "Carlos",
    "Mei",
    "Olga",
    "Kwame",
    "Sofia",
    "Liam",
    "Emma",
    "Noah",
    "Olivia",
    "Lucas",
    "Mia",
    "Ethan",
    "Ava",
    "Mason",
    "Sophia",
    "Logan",
    "Isabella",
    "Jackson",
    "Charlotte",
    "Aiden",
    "Harper",
    "Elijah",
    "Evelyn",
)

LAST_NAMES = (
    "Johnson",
    "Mason",
    "Jackson",
    "Anderson",
    "Thompson",
    "Nelson",
    "Wilson",
    "Harrison",
    "Peterson",
    "Grayson",
    "Okafor",
    "Novak",
    "Garcia",
    "Kim",
    "Nguyen",
    "Silva",
    "Muller",
    "Rossi",
    "Dubois",
    "Tanaka",
    "Ali",
    "Khan",
    "Smith",
    "Brown",
    "Taylor",
    "Miller",
    "Davis",
    "Moore",
    "Clark",
    "Lewis",
)

COMPANY_SUFFIXES = ("Ltd", "GmbH", "SARL", "Inc", "Oy", "AB", "BV", "SRL")

#: Share of the customers nobody has touched for longer than all the others. They
#: are the only ``Inactive`` ones, and all of one owner: Postgres does not know
#: that a filter for them finds nothing among the newer rows (issue #499).
DORMANT_FRACTION = 0.01
DORMANT_STATUS = "Inactive"
DORMANT_OWNER = uuid.uuid5(uuid.NAMESPACE_URL, "erp-bench:dormant-owner")
OWNERS = tuple(uuid.uuid5(uuid.NAMESPACE_URL, f"erp-bench:owner:{n}") for n in range(20))

#: (status, probability) of the other customers — must sum to 1.
STATUSES: tuple[tuple[str, float], ...] = (("Active", 0.99), ("Lead", 0.01))

#: All times lie within the last two years; the dormant customers' before that.
SPAN_DAYS = 730

#: (tier, probability) for the ``custom.tier`` field — must sum to 1.
TIERS: tuple[tuple[str, float], ...] = (("gold", 0.2), ("silver", 0.3), ("bronze", 0.5))

CUSTOM_TIER_FRACTION = 0.4
EMAIL_NULL_FRACTION = 0.1
PHONE_FRACTION = 0.6
NOTES_FRACTION = 0.15

NOTE_TEMPLATES = (
    "Key account, renews in Q3.",
    "Prefers delivery on Fridays.",
    "Met at the spring trade fair.",
    "Price-sensitive, send quotes early.",
    "Uses EDI for purchase orders.",
)


@dataclass(frozen=True, slots=True)
class CustomerRow:
    """One ``crm.customer`` row in COPY column order."""

    tenant_id: str
    name: str
    customer_name: str
    email: str | None
    phone: str | None
    status: str
    notes: str | None
    custom_json: str
    created_at: datetime
    modified_at: datetime
    owner_id: uuid.UUID


def _pick(rng: random.Random, weighted: tuple[tuple[str, float], ...]) -> str:
    roll = rng.random()
    cumulative = 0.0
    for value, probability in weighted:
        cumulative += probability
        if roll < cumulative:
            return value
    return weighted[-1][0]


def _row_time(rng: random.Random, base: datetime, span_days: int) -> datetime:
    return base - timedelta(days=rng.random() * span_days, seconds=rng.random() * 86400)


def generate_rows(
    *,
    tenant_id: str,
    start: int,
    count: int,
    seed: int,
    now: datetime | None = None,
) -> Iterator[CustomerRow]:
    """Yield ``count`` deterministic rows; ``start`` offsets names and emails.

    Names follow the ``CUST-.#####`` naming series of the ``crm.Customer``
    entity (zero-padded, unique per tenant by construction). Emails embed a
    global row number so they stay unique per tenant, matching the partial
    unique index on ``(tenant_id, lower(email))``.
    """
    rng = random.Random(f"{seed}:{tenant_id}:{start}")  # noqa: S311 deterministic benchmark data, not a secret
    base = now or datetime.now(UTC)
    for offset in range(count):
        number = start + offset + 1
        first = rng.choice(FIRST_NAMES)
        last = rng.choice(LAST_NAMES)
        suffix = rng.choice(COMPANY_SUFFIXES)
        customer_name = f"{first} {last} {suffix}"
        email: str | None = None
        if rng.random() >= EMAIL_NULL_FRACTION:
            email = f"{first}.{last}.{number}@example.com".lower()
        phone: str | None = None
        if rng.random() < PHONE_FRACTION:
            phone = f"+1-555-{rng.randint(100, 999):03d}-{rng.randint(1000, 9999):04d}"
        notes: str | None = None
        if rng.random() < NOTES_FRACTION:
            notes = rng.choice(NOTE_TEMPLATES)
        custom: dict[str, Any] = {}
        if rng.random() < CUSTOM_TIER_FRACTION:
            custom["tier"] = _pick(rng, TIERS)
        dormant = rng.random() < DORMANT_FRACTION
        end = base - timedelta(days=SPAN_DAYS + 1) if dormant else base
        created = _row_time(rng, end, SPAN_DAYS)
        modified = created + timedelta(seconds=rng.random() * (end - created).total_seconds())
        yield CustomerRow(
            tenant_id=tenant_id,
            name=f"CUST-{number:06d}",
            customer_name=customer_name,
            email=email,
            phone=phone,
            status=DORMANT_STATUS if dormant else _pick(rng, STATUSES),
            notes=notes,
            custom_json=json.dumps(custom),
            created_at=created,
            modified_at=modified,
            owner_id=DORMANT_OWNER if dormant else rng.choice(OWNERS),
        )


def to_copy_records(rows: list[CustomerRow]) -> list[tuple[Any, ...]]:
    """Convert rows to tuples in COPY column order."""
    return [
        (
            row.tenant_id,
            row.name,
            row.customer_name,
            row.email,
            row.phone,
            row.status,
            row.notes,
            row.custom_json,
            row.created_at,
            row.modified_at,
            row.owner_id,
        )
        for row in rows
    ]


COPY_COLUMNS = (
    "tenant_id",
    "name",
    "customer_name",
    "email",
    "phone",
    "status",
    "notes",
    "custom",
    "created_at",
    "modified_at",
    "owner_id",
)
