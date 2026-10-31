"""Benchmark configuration: DSNs, tenant plan, scenario constants."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class TenantPlan:
    """One scratch tenant: slug, share of rows, and resolved row count."""

    slug: str
    name: str
    share: float
    rows: int


def default_tenants(total: int) -> tuple[TenantPlan, ...]:
    """Five tenants with uneven sizes (the biggest holds 40% of rows)."""
    spec = (
        ("bench-01", "Bench One", 0.40),
        ("bench-02", "Bench Two", 0.25),
        ("bench-03", "Bench Three", 0.15),
        ("bench-04", "Bench Four", 0.12),
        ("bench-05", "Bench Five", 0.08),
    )
    plans: list[TenantPlan] = []
    assigned = 0
    for index, (slug, name, share) in enumerate(spec):
        rows = round(total * share) if index < len(spec) - 1 else total - assigned
        plans.append(TenantPlan(slug=slug, name=name, share=share, rows=rows))
        assigned += rows
    return tuple(plans)


@dataclass(frozen=True, slots=True)
class BenchConfig:
    """All knobs for one seed/benchmark run."""

    admin_dsn: str = field(
        default_factory=lambda: os.environ.get(
            "DATABASE_URL", "postgresql://postgres:postgres@127.0.0.1:54322/erp_bench"
        )
    )
    engine_dsn: str = field(
        default_factory=lambda: os.environ.get(
            "ENGINE_DATABASE_URL",
            "postgresql://erp_engine:postgres@127.0.0.1:54322/erp_bench",
        )
    )
    seed: int = 42
    total_rows: int = 1_000_000
    copy_batch_rows: int = 50_000
    tenants: tuple[TenantPlan, ...] = field(default_factory=lambda: default_tenants(1_000_000))
    list_iterations: int = 200
    save_iterations: int = 100
    deep_page_size: int = 100
    deep_page_count: int = 100
    concurrency_levels: tuple[int, ...] = (1, 8, 32)
    concurrency_requests_per_client: int = 25
    repeat: int = 1

    def with_total(self, total: int) -> BenchConfig:
        """Return a copy with a different row total (tenant plan rescaled)."""
        return BenchConfig(
            admin_dsn=self.admin_dsn,
            engine_dsn=self.engine_dsn,
            seed=self.seed,
            total_rows=total,
            copy_batch_rows=self.copy_batch_rows,
            tenants=default_tenants(total),
            list_iterations=self.list_iterations,
            save_iterations=self.save_iterations,
            deep_page_size=self.deep_page_size,
            deep_page_count=self.deep_page_count,
            concurrency_levels=self.concurrency_levels,
            concurrency_requests_per_client=self.concurrency_requests_per_client,
            repeat=self.repeat,
        )

    def with_repeat(self, repeat: int) -> BenchConfig:
        """Return a copy with a different repetition count."""
        return BenchConfig(
            admin_dsn=self.admin_dsn,
            engine_dsn=self.engine_dsn,
            seed=self.seed,
            total_rows=self.total_rows,
            copy_batch_rows=self.copy_batch_rows,
            tenants=self.tenants,
            list_iterations=self.list_iterations,
            save_iterations=self.save_iterations,
            deep_page_size=self.deep_page_size,
            deep_page_count=self.deep_page_count,
            concurrency_levels=self.concurrency_levels,
            concurrency_requests_per_client=self.concurrency_requests_per_client,
            repeat=repeat,
        )
