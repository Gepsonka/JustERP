"""Unit tests for deterministic generation and tenant planning (no database)."""

import json
from datetime import datetime

from erp_bench.config import BenchConfig, default_tenants
from erp_bench.generate import (
    COPY_COLUMNS,
    DORMANT_OWNER,
    DORMANT_STATUS,
    STATUSES,
    TIERS,
    CustomerRow,
    generate_rows,
    to_copy_records,
)

NOW = datetime(2026, 1, 15, 12, 0, 0)


def _rows(
    tenant_id: str = "tenant-1",
    start: int = 0,
    count: int = 200,
    seed: int = 42,
) -> list[CustomerRow]:
    return list(generate_rows(tenant_id=tenant_id, start=start, count=count, seed=seed, now=NOW))


def test_same_seed_same_rows() -> None:
    first = _rows()
    second = _rows()
    assert [(r.name, r.customer_name, r.email) for r in first] == [
        (r.name, r.customer_name, r.email) for r in second
    ]


def test_different_seed_different_rows() -> None:
    first = _rows(seed=42)
    other = _rows(seed=43)
    assert [r.name for r in first] == [r.name for r in other]  # series is positional
    assert [r.customer_name for r in first] != [r.customer_name for r in other]


def test_start_offsets_names_and_emails() -> None:
    rows = _rows(count=3)
    assert [r.name for r in rows] == ["CUST-000001", "CUST-000002", "CUST-000003"]
    emails = [r.email for r in rows if r.email]
    assert len(emails) == len(set(emails))


def test_status_and_tier_values_come_from_weight_tables() -> None:
    rows = _rows(count=500)
    assert {r.status for r in rows} <= {value for value, _ in STATUSES} | {DORMANT_STATUS}
    tiers = {json.loads(r.custom_json)["tier"] for r in rows if "tier" in r.custom_json}
    assert tiers <= {value for value, _ in TIERS}


def test_copy_records_follow_copy_columns() -> None:
    records = to_copy_records(_rows(count=5))
    assert len(records) == 5
    assert all(len(record) == len(COPY_COLUMNS) for record in records)
    assert records[0][1] == "CUST-000001"  # name is the second COPY column


def test_tenant_plan_covers_total() -> None:
    plans = default_tenants(1_000_000)
    assert sum(plan.rows for plan in plans) == 1_000_000
    assert plans[0].share == 0.40
    assert len(plans) == 5


def test_config_with_total_rescales() -> None:
    config = BenchConfig().with_total(1000)
    assert config.total_rows == 1000
    assert sum(plan.rows for plan in config.tenants) == 1000


def test_config_with_repeat() -> None:
    assert BenchConfig().with_repeat(3).repeat == 3


def test_the_dormant_customers_are_the_oldest_and_share_status_and_owner() -> None:
    """Data spread evenly would not show a list that reads all rows (issue #499)."""
    rows = sorted(_rows(count=5000), key=lambda row: row.modified_at)
    dormant = [row for row in rows if row.status == DORMANT_STATUS]
    assert 20 < len(dormant) < 100
    assert rows[: len(dormant)] == dormant
    assert dormant == [row for row in rows if row.owner_id == DORMANT_OWNER]
