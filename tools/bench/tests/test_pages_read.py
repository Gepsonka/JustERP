"""Lists of long-unchanged documents read a few pages, not the whole tenant (issues #499, #573)."""

from __future__ import annotations

import argparse
from collections.abc import AsyncIterator
from typing import Any

import asyncpg
import pytest
from erp_api.resource import read
from erp_bench import bench, cli
from erp_bench.config import BenchConfig
from erp_bench.seed import cleanup, seed_all
from erp_core.data.pages import PagePart
from erp_core.db import close_pool

#: Enough for Postgres to prefer the walk through all rows to sorting the matches.
CONFIG = BenchConfig(seed=499).with_total(50_000)


@pytest.mark.parametrize(("pages", "code"), [(5, 0), (bench.PAGE_LIMIT + 1, 1)])
def test_the_benchmark_fails_when_a_list_reads_too_much(
    pages: int, code: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def run_all(_: BenchConfig) -> dict[str, Any]:
        return {"scenarios": {}, "explains": {}, "pages_read": {"some_list": pages}}

    monkeypatch.setattr(bench, "run_all", run_all)
    monkeypatch.setattr(cli, "_write", lambda *_: "report")
    arguments = argparse.Namespace(seed=1, total=None, repeat=None, out="report")
    assert cli._cmd_bench(arguments) == code
    assert ("some_list" in capsys.readouterr().err) is bool(code)


@pytest.fixture
async def customers() -> AsyncIterator[asyncpg.Connection]:
    connection = await asyncpg.connect(CONFIG.admin_dsn)
    try:
        await seed_all(CONFIG, cleanup_first=True)
        yield connection
    finally:
        await cleanup(CONFIG)
        await close_pool()
        await connection.close()


@pytest.mark.db
async def test_lists_of_long_unchanged_documents_read_few_pages(
    customers: asyncpg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant_id = bench.member_ids(CONFIG.seed)["tenant_id"]
    pages = await bench.pages_read(customers, tenant_id)
    assert set(pages) == {*bench.PAGE_LIMITED, bench.OWN_OR_SHARED}
    assert bench.over_the_limit(pages) == {}

    # The data shows the problem: without the two indexes the check fails.
    scenarios = {name: params for name, _, params in bench.LIST_SCENARIOS}
    dormant = ("list_filter_status_dormant", "list_own_dormant")
    queries = {name: await bench.list_query(tenant_id, scenarios[name]) for name in dormant}
    transaction = customers.transaction()
    await transaction.start()
    try:
        await customers.execute(
            "DROP INDEX crm.ix_customer_status_list, crm.ix_customer_owner_id_list"
        )
        slow = {name: await bench.page_count(customers, query) for name, query in queries.items()}
    finally:
        await transaction.rollback()
    assert set(bench.over_the_limit(slow)) == set(dormant), slow

    # Nor would the indexes help lists of several values that are read as one.
    async def as_one(*_: Any, **__: Any) -> list[PagePart]:
        return []

    monkeypatch.setattr(read, "list_parts", as_one)
    assert set(bench.over_the_limit(await bench.pages_read(customers, tenant_id))) == {
        "list_filter_status_several",
        "list_filter_status_all_but",
        bench.OWN_OR_SHARED,
    }
