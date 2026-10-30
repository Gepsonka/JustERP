"""Tests for erp_core.jobs (ARCHITECTURE.md §13.3). Pure unit tests, no database."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from erp_core.jobs import (
    JobRegistry,
    JobRegistryError,
    JobSpec,
    RetryPolicy,
    ScheduleRegistry,
    ScheduleSpec,
    UnknownJobError,
    UnknownScheduleError,
    cron_next_after,
    discover_jobs,
    discover_schedules,
    job,
    parse_cron,
    retry_delay_seconds,
    scheduled,
)


def make_job_registry() -> JobRegistry:
    return JobRegistry()


def test_job_decorator_stamps_spec_and_registers() -> None:
    registry = make_job_registry()

    @job(registry=registry)
    async def rebuild(ctx: object) -> None:
        return None

    spec = rebuild.__job_spec__  # type: ignore[attr-defined]
    assert isinstance(spec, JobSpec)
    assert spec.name == "rebuild"
    assert spec.queue == "default"
    assert spec.max_attempts == 4  # retries=3 default
    assert registry.get("rebuild")[1] is rebuild


def test_job_explicit_options() -> None:
    registry = make_job_registry()

    @job(
        name="inventory.rebuild",
        queue="long",
        timeout=60.0,
        retries=1,
        backoff="constant",
        registry=registry,
    )
    async def rebuild(ctx: object) -> None:
        return None

    spec = rebuild.__job_spec__  # type: ignore[attr-defined]
    assert isinstance(spec, JobSpec)
    assert (spec.queue, spec.timeout_seconds) == ("long", 60.0)
    assert (spec.max_attempts, spec.backoff) == (2, "constant")
    assert str(spec) == "inventory.rebuild"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": "  "},
        {"queue": "nope"},
        {"timeout": 0.0},
        {"retries": -1},
        {"backoff": "eventually"},
    ],
)
def test_job_invalid_options_raise(kwargs: dict[str, Any]) -> None:
    registry = make_job_registry()
    with pytest.raises(ValueError):

        @job(registry=registry, **kwargs)
        async def broken(ctx: object) -> None:
            return None


def test_job_duplicate_name_raises() -> None:
    registry = make_job_registry()

    @job(name="dup", registry=registry)
    async def first(ctx: object) -> None:
        return None

    with pytest.raises(JobRegistryError, match="duplicate job name"):

        @job(name="dup", registry=registry)
        async def second(ctx: object) -> None:
            return None


def test_job_unknown_and_frozen() -> None:
    registry = make_job_registry()
    with pytest.raises(UnknownJobError, match="unknown job"):
        registry.get("missing")
    registry.freeze()
    with pytest.raises(JobRegistryError, match="frozen"):

        @job(name="late", registry=registry)
        async def late(ctx: object) -> None:
            return None


def test_scheduled_registers_job_and_schedule() -> None:
    jobs = make_job_registry()
    schedules = ScheduleRegistry()

    @scheduled("0 2 * * *", registry=jobs, schedule_registry=schedules)
    async def nightly(ctx: object) -> None:
        return None

    job_spec = nightly.__job_spec__  # type: ignore[attr-defined]
    schedule_spec = nightly.__schedule_spec__  # type: ignore[attr-defined]
    assert isinstance(job_spec, JobSpec)
    assert isinstance(schedule_spec, ScheduleSpec)
    assert job_spec.name == "nightly"
    assert schedule_spec.cron == "0 2 * * *"
    assert jobs.get("nightly")[1] is nightly
    assert schedules.get("nightly")[1] is nightly
    assert [spec.name for spec, _ in schedules.ordered()] == ["nightly"]


def test_scheduled_bad_cron_fails_at_import() -> None:
    with pytest.raises(ValueError, match="5 fields"):

        @scheduled(
            "0 2 * *",
            registry=make_job_registry(),
            schedule_registry=ScheduleRegistry(),
        )
        async def broken(ctx: object) -> None:
            return None


def test_scheduled_unknown_and_duplicate() -> None:
    schedules = ScheduleRegistry()
    with pytest.raises(UnknownScheduleError, match="unknown schedule"):
        schedules.get("missing")

    async def first(ctx: object) -> None:
        return None

    schedules.register(ScheduleSpec(name="dup", cron="0 1 * * *"), first, module="sales")
    with pytest.raises(JobRegistryError, match="duplicate schedule"):
        schedules.register(ScheduleSpec(name="dup", cron="0 2 * * *"), first, module="sales")


def test_parse_cron_wildcard_and_steps() -> None:
    parts = parse_cron("* * * * *")
    assert parts.minute == frozenset(range(60))
    assert parts.day_of_week == frozenset(range(7))

    parts = parse_cron("*/15 2 * * *")
    assert parts.minute == frozenset((0, 15, 30, 45))
    assert parts.hour == frozenset((2,))


def test_parse_cron_names_lists_ranges() -> None:
    parts = parse_cron("0 0 * jan mon")
    assert parts.month == frozenset((1,))
    assert parts.day_of_week == frozenset((1,))

    parts = parse_cron("0 9-17 * * mon-fri")
    assert parts.hour == frozenset(range(9, 18))
    assert parts.day_of_week == frozenset((1, 2, 3, 4, 5))

    parts = parse_cron("5 4 1,15 * *")
    assert parts.day_of_month == frozenset((1, 15))


def test_parse_cron_sunday_seven_folds_to_zero() -> None:
    assert parse_cron("0 0 * * 7").day_of_week == frozenset((0,))
    assert parse_cron("0 0 * * sun").day_of_week == frozenset((0,))


@pytest.mark.parametrize(
    "expression",
    ["* * * *", "* * * * * *", "61 * * * *", "x * * * *", "*/0 * * * *", "* * * foo *"],
)
def test_parse_cron_invalid_raise(expression: str) -> None:
    with pytest.raises(ValueError):
        parse_cron(expression)


def test_cron_next_after_every_minute() -> None:
    parts = parse_cron("* * * * *")
    assert cron_next_after(parts, datetime(2026, 1, 5, 0, 0, tzinfo=UTC)) == datetime(
        2026, 1, 5, 0, 1, tzinfo=UTC
    )


def test_cron_next_after_daily() -> None:
    parts = parse_cron("0 2 * * *")
    assert cron_next_after(parts, datetime(2026, 1, 5, 1, 0, tzinfo=UTC)) == datetime(
        2026, 1, 5, 2, 0, tzinfo=UTC
    )
    assert cron_next_after(parts, datetime(2026, 1, 5, 3, 0, tzinfo=UTC)) == datetime(
        2026, 1, 6, 2, 0, tzinfo=UTC
    )


def test_cron_next_after_weekly() -> None:
    # 2026-01-05 is a Monday.
    parts = parse_cron("0 0 * * mon")
    assert cron_next_after(parts, datetime(2026, 1, 5, 12, 0, tzinfo=UTC)) == datetime(
        2026, 1, 12, 0, 0, tzinfo=UTC
    )


def test_cron_next_after_day_or_semantics() -> None:
    # Fires on the 1st of the month OR on Sundays.
    parts = parse_cron("0 0 1 * sun")
    # 2026-01-03 is a Saturday: next fire is Sunday 2026-01-04 (dow matches).
    assert cron_next_after(parts, datetime(2026, 1, 3, 12, 0, tzinfo=UTC)) == datetime(
        2026, 1, 4, 0, 0, tzinfo=UTC
    )


def test_cron_next_after_impossible_schedule_raises() -> None:
    with pytest.raises(ValueError, match="never fires"):
        cron_next_after(parse_cron("0 0 30 2 *"), datetime(2026, 1, 1, tzinfo=UTC))


def test_retry_delay_bounds_exponential() -> None:
    policy = RetryPolicy(max_attempts=4, base_delay_seconds=10.0)
    for _ in range(25):
        assert 0 <= retry_delay_seconds(policy, 1) <= 10.0
        assert 0 <= retry_delay_seconds(policy, 3) <= 40.0


def test_retry_delay_kinds_and_cap() -> None:
    linear = RetryPolicy(max_attempts=4, base_delay_seconds=10.0, backoff="linear")
    constant = RetryPolicy(max_attempts=4, base_delay_seconds=10.0, backoff="constant")
    capped = RetryPolicy(max_attempts=9, base_delay_seconds=1000.0, max_delay_seconds=50.0)
    for _ in range(25):
        assert 0 <= retry_delay_seconds(linear, 3) <= 30.0
        assert 0 <= retry_delay_seconds(constant, 7) <= 10.0
        assert 0 <= retry_delay_seconds(capped, 8) <= 50.0
    with pytest.raises(ValueError, match="1-based"):
        retry_delay_seconds(linear, 0)


def test_discover_finds_decorated_functions() -> None:
    namespace: dict[str, object] = {}

    @job(name="found-job", registry=make_job_registry())
    async def my_job(ctx: object) -> None:
        return None

    @scheduled(
        "0 3 * * *",
        name="found-schedule",
        registry=make_job_registry(),
        schedule_registry=ScheduleRegistry(),
    )
    async def my_schedule(ctx: object) -> None:
        return None

    async def plain(ctx: object) -> None:
        return None

    namespace.update(my_job=my_job, my_schedule=my_schedule, plain=plain)
    module = type("jobs", (), {})()
    module.__dict__.update(namespace)

    assert [spec.name for spec, _ in discover_jobs(module)] == [
        "found-job",
        "found-schedule",
    ]
    assert [spec.name for spec, _ in discover_schedules(module)] == ["found-schedule"]
    assert discover_jobs(object()) == []
