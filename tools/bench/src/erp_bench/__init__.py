"""Seed data generator and performance benchmarks (issue #14, ARCH §6.5/§24).

Runs only against a scratch database (``erp_bench`` by default) and is
never wired into CI: the ``seed``/``run`` commands take minutes and need
~1M rows. Pure helpers (deterministic generation, percentile maths) have
unit tests under ``tests/``; everything that touches the database lives
behind explicit subcommands.
"""

from erp_bench.config import BenchConfig, TenantPlan, default_tenants

__all__ = ["BenchConfig", "TenantPlan", "default_tenants"]
