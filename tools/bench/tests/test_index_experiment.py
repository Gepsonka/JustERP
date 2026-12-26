"""The index experiment runs from seed to cleanup (issue #474).

It once called SQL functions that no longer existed, and nothing noticed. A
few rows are enough here: the test asks whether it runs, not how fast.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import replace

import asyncpg
import pytest
from erp_bench import index_experiment, seed
from erp_bench.config import BenchConfig

pytestmark = pytest.mark.db

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:55433/justerp"
)


@pytest.mark.asyncio
async def test_index_experiment_measures_every_arm_and_cleans_up() -> None:
    config = replace(
        # A seed of its own: runs sharing the database must not share tenants.
        BenchConfig(admin_dsn=DATABASE_URL, engine_dsn=DATABASE_URL, seed=uuid.uuid4().int >> 96),
        list_iterations=1,
    ).with_total(200)
    try:
        await seed.require_crm_installed(config)
    except (OSError, asyncpg.PostgresError, RuntimeError) as exc:
        pytest.skip(f"no live database with the crm module: {exc}")
    try:
        await seed.seed_all(config)
        report = await index_experiment.run(config)
        assert {"before", "stats_only", "after"} <= report.keys()
        admin = await asyncpg.connect(DATABASE_URL)
        try:
            left = await admin.fetchval(
                "SELECT to_regclass($1) IS NOT NULL OR EXISTS"
                " (SELECT 1 FROM core.managed_index WHERE short_name = $2)",
                f"crm.{report['index']}",
                report["index"],
            )
        finally:
            await admin.close()
        assert not left
    finally:
        await seed.cleanup(config)
