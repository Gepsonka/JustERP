"""Background jobs and schedules: ``@job`` and ``@scheduled``.

``ARCHITECTURE.md`` §13.3: slow work (imports, PDFs, month-end) runs in the
worker, not in requests. Modules declare jobs with decorators in their
``jobs`` entry; the module loader discovers them through
:meth:`erp_core.modules.registration.BoundJobs.load`, and the worker
process finds them in the default registries after importing the same
modules::

    from erp_core.jobs import job, scheduled

    @job(queue="long", timeout=600)
    async def rebuild_stock_balances(ctx, warehouse_id: str): ...

    @scheduled(cron="0 2 * * *")          # ticked by the worker scheduler, run by a worker
    async def nightly_reorder_check(ctx): ...

Job names are namespaced by module (``inventory.nightly_reorder_check``);
the loader records the owning module, the runner looks jobs up by name.

Retry policy: every spec carries ``retries`` (extra attempts after the
first failure), a backoff kind, and delay bounds. The runner waits
:func:`retry_delay_seconds` between attempts (full jitter) and dead-letters
the message when attempts run out. Cron expressions are five-field
(``minute hour day-of-month month day-of-week``) ``pg_cron`` style, parsed
without third-party dependencies.
"""

from __future__ import annotations

import random
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Final, Literal, TypeVar, cast

__all__ = [
    "DAY_NAMES",
    "JOB_QUEUES",
    "MONTH_NAMES",
    "BackoffKind",
    "CronParts",
    "JobRegistry",
    "JobRegistryError",
    "JobSpec",
    "RetryPolicy",
    "ScheduleRegistry",
    "ScheduleSpec",
    "UnknownJobError",
    "UnknownScheduleError",
    "cron_next_after",
    "discover_jobs",
    "discover_schedules",
    "freeze_jobs",
    "freeze_schedules",
    "get_job_registry",
    "get_jobs",
    "get_schedule_registry",
    "get_schedules",
    "job",
    "parse_cron",
    "register_job",
    "register_schedule",
    "retry_delay_seconds",
    "scheduled",
]

#: Queues jobs may be enqueued to (``ARCHITECTURE.md`` §13.3).
JOB_QUEUES: Final[tuple[str, ...]] = ("default", "long", "events", "webhooks")

#: How the retry delay grows between attempts.
BackoffKind = Literal["exponential", "linear", "constant"]

BACKOFF_KINDS: Final[tuple[str, ...]] = ("exponential", "linear", "constant")

MONTH_NAMES: Final[Mapping[str, int]] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

DAY_NAMES: Final[Mapping[str, int]] = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}

F = TypeVar("F", bound=Callable[..., Awaitable[object]])


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """How a failed job or handler is retried.

    ``max_attempts`` counts the first try, so ``retries=3`` means
    ``max_attempts=4``. Delays come from :func:`retry_delay_seconds`.
    """

    max_attempts: int
    base_delay_seconds: float = 5.0
    max_delay_seconds: float = 3600.0
    backoff: BackoffKind = "exponential"


@dataclass(frozen=True, slots=True)
class JobSpec:
    """What ``@job`` stamps onto the function (``__job_spec__``).

    ``str(spec)`` is the job name, so module loading that only needs the
    name keeps working unchanged. ``transaction=False`` runs the job outside
    a database transaction (see :func:`job`).
    """

    name: str
    queue: str = "default"
    timeout_seconds: float = 600.0
    max_attempts: int = 4
    base_delay_seconds: float = 5.0
    max_delay_seconds: float = 3600.0
    backoff: BackoffKind = "exponential"
    transaction: bool = True
    bulk: bool = False

    def __str__(self) -> str:
        return self.name

    @property
    def retry_policy(self) -> RetryPolicy:
        """The retry behavior derived from this spec."""
        return RetryPolicy(
            max_attempts=self.max_attempts,
            base_delay_seconds=self.base_delay_seconds,
            max_delay_seconds=self.max_delay_seconds,
            backoff=self.backoff,
        )


@dataclass(frozen=True, slots=True)
class CronParts:
    """A parsed five-field cron expression (pg_cron style)."""

    minute: frozenset[int]
    hour: frozenset[int]
    day_of_month: frozenset[int]
    month: frozenset[int]
    day_of_week: frozenset[int]

    @property
    def day_of_month_restricted(self) -> bool:
        """Whether the day-of-month field is narrower than ``*``."""
        return len(self.day_of_month) < 31

    @property
    def day_of_week_restricted(self) -> bool:
        """Whether the day-of-week field is narrower than ``*``."""
        return len(self.day_of_week) < 7


@dataclass(frozen=True, slots=True)
class ScheduleSpec:
    """What ``@scheduled`` stamps onto the function (``__schedule_spec__``)."""

    name: str
    cron: str
    queue: str = "default"
    timeout_seconds: float = 600.0
    max_attempts: int = 2
    base_delay_seconds: float = 30.0
    max_delay_seconds: float = 3600.0
    backoff: BackoffKind = "exponential"
    while_suspended: bool = False
    parts: CronParts | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.parts is None:
            object.__setattr__(self, "parts", parse_cron(self.cron))

    @property
    def resolved_parts(self) -> CronParts:
        """The parsed cron, filled in by ``__post_init__`` when omitted."""
        if self.parts is None:  # only reachable via manual field assignment
            return parse_cron(self.cron)
        return self.parts

    def __str__(self) -> str:
        return self.name

    @property
    def retry_policy(self) -> RetryPolicy:
        """The retry behavior derived from this spec."""
        return RetryPolicy(
            max_attempts=self.max_attempts,
            base_delay_seconds=self.base_delay_seconds,
            max_delay_seconds=self.max_delay_seconds,
            backoff=self.backoff,
        )


class JobRegistryError(Exception):
    """A job or schedule cannot be registered (duplicate name, frozen)."""


class UnknownJobError(JobRegistryError):
    """No job is registered under a name the runner was asked to run."""


class UnknownScheduleError(JobRegistryError):
    """No schedule is registered under a requested name."""


def _require_valid_common(
    *,
    name: str,
    queue: str,
    timeout_seconds: float,
    retries: int,
    backoff: str,
) -> BackoffKind:
    if not name or not name.strip():
        raise ValueError("job name must not be blank")
    if queue not in JOB_QUEUES:
        raise ValueError(f"unknown queue {queue!r}: expected one of {JOB_QUEUES}")
    if timeout_seconds <= 0:
        raise ValueError(f"timeout_seconds must be positive, got {timeout_seconds}")
    if retries < 0:
        raise ValueError(f"retries must be >= 0, got {retries}")
    if backoff not in BACKOFF_KINDS:
        raise ValueError(f"unknown backoff {backoff!r}: expected one of {BACKOFF_KINDS}")
    return backoff  # type: ignore[return-value]


def job(
    *,
    name: str | None = None,
    queue: str = "default",
    timeout: float = 600.0,
    retries: int = 3,
    base_delay_seconds: float = 5.0,
    max_delay_seconds: float = 3600.0,
    backoff: BackoffKind = "exponential",
    transaction: bool = True,
    bulk: bool = False,
    registry: JobRegistry | None = None,
) -> Callable[[F], F]:
    """Declare a background job (``ARCHITECTURE.md`` §13.3).

    The decorated function keeps its behavior when called directly; the
    worker runs it as ``await fn(ctx, **args)`` inside the job's tenant
    context. Names are namespaced by module
    (``inventory.rebuild_stock_balances``).

    A job normally runs inside one engine transaction (``ctx.connection``).
    One that waits for another server declares ``transaction=False``: it then
    holds no connection, and opens short transactions of its own with ``async
    with ctx.transaction() as tx`` (``tx`` is the usual context, with
    ``connection``, ``features`` and ``services``). What it committed stays
    when it fails later and is retried, so it must be idempotent.

    The ``long`` queue runs several jobs at once, one of each name for a tenant.
    ``bulk=True`` says that this one may take many minutes: such jobs together
    leave a place for those a person waits for, and the other way round. A
    scheduled job is always one, because nobody waits for it.
    """

    def decorate(target: F) -> F:
        resolved_backoff = _require_valid_common(
            name=name or target.__name__,
            queue=queue,
            timeout_seconds=timeout,
            retries=retries,
            backoff=backoff,
        )
        spec = JobSpec(
            name=name or target.__name__,
            queue=queue,
            timeout_seconds=timeout,
            max_attempts=retries + 1,
            base_delay_seconds=base_delay_seconds,
            max_delay_seconds=max_delay_seconds,
            backoff=resolved_backoff,
            transaction=transaction,
            bulk=bulk,
        )
        target.__job_spec__ = spec  # type: ignore[attr-defined]
        (registry if registry is not None else _default_jobs).register(spec, target)
        return target

    return decorate


def scheduled(
    cron: str,
    *,
    name: str | None = None,
    queue: str = "default",
    timeout: float = 600.0,
    retries: int = 1,
    base_delay_seconds: float = 30.0,
    max_delay_seconds: float = 3600.0,
    backoff: BackoffKind = "exponential",
    transaction: bool = True,
    while_suspended: bool = False,
    registry: JobRegistry | None = None,
    schedule_registry: ScheduleRegistry | None = None,
) -> Callable[[F], F]:
    """Declare a recurring job run on a five-field ``cron`` schedule.

    The function is also registered as a plain job under the same name, so
    the scheduler fans out one job message per active tenant and the runner
    executes it through the normal path. The expression is parsed eagerly:
    a typo fails at import, not at 2am. ``transaction`` is the one of
    :func:`job`.

    A suspended tenant's schedules are skipped. ``while_suspended=True`` is for
    those that only delete what has expired: they run all the same.
    """

    def decorate(target: F) -> F:
        resolved_backoff = _require_valid_common(
            name=name or target.__name__,
            queue=queue,
            timeout_seconds=timeout,
            retries=retries,
            backoff=backoff,
        )
        parts = parse_cron(cron)  # fail fast on typos
        job_spec = JobSpec(
            name=name or target.__name__,
            queue=queue,
            timeout_seconds=timeout,
            max_attempts=retries + 1,
            base_delay_seconds=base_delay_seconds,
            max_delay_seconds=max_delay_seconds,
            backoff=resolved_backoff,
            transaction=transaction,
            bulk=True,
        )
        target.__job_spec__ = job_spec  # type: ignore[attr-defined]
        schedule_spec = ScheduleSpec(
            name=job_spec.name,
            cron=" ".join(cron.split()),
            queue=queue,
            timeout_seconds=timeout,
            max_attempts=retries + 1,
            base_delay_seconds=base_delay_seconds,
            max_delay_seconds=max_delay_seconds,
            backoff=resolved_backoff,
            while_suspended=while_suspended,
            parts=parts,
        )
        target.__schedule_spec__ = schedule_spec  # type: ignore[attr-defined]
        (registry if registry is not None else _default_jobs).register(job_spec, target)
        (schedule_registry if schedule_registry is not None else _default_schedules).register(
            schedule_spec,
            target,
        )
        return target

    return decorate


def _parse_cron_field(
    raw: str, *, minimum: int, maximum: int, names: Mapping[str, int] | None
) -> frozenset[int]:
    values: set[int] = set()
    for chunk in raw.split(","):
        chunk = chunk.strip().lower()
        if not chunk:
            raise ValueError(f"blank entry in cron field {raw!r}")
        step = 1
        if "/" in chunk:
            chunk, _, step_raw = chunk.partition("/")
            try:
                step = int(step_raw)
            except ValueError as exc:
                raise ValueError(f"bad step {step_raw!r} in cron field {raw!r}") from exc
            if step < 1:
                raise ValueError(f"step must be >= 1 in cron field {raw!r}")
        if chunk == "*":
            low, high = minimum, maximum
        elif "-" in chunk:
            low_raw, _, high_raw = chunk.partition("-")
            low = _cron_value(low_raw, names, raw)
            high = _cron_value(high_raw, names, raw)
        else:
            low = high = _cron_value(chunk, names, raw)
        if low < minimum or high > maximum or low > high:
            raise ValueError(f"range {low}-{high} out of bounds in cron field {raw!r}")
        values.update(range(low, high + 1, step))
    if not values:
        raise ValueError(f"cron field {raw!r} selects no values")
    return frozenset(values)


def _cron_value(raw: str, names: Mapping[str, int] | None, field_raw: str) -> int:
    text = raw.strip().lower()
    if names is not None and text in names:
        return names[text]
    try:
        return int(text)
    except ValueError as exc:
        raise ValueError(f"bad value {raw!r} in cron field {field_raw!r}") from exc


def parse_cron(expression: str) -> CronParts:
    """Parse a five-field cron expression, raising :exc:`ValueError` on typos.

    Fields are ``minute hour day-of-month month day-of-week`` with ``*``,
    ``*/step``, ``a-b``, ``a-b/step`` and comma lists. Month and weekday
    accept English names (``jan``, ``mon``); weekday ``7`` folds to Sunday.
    """
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError(f"cron expression must have 5 fields, got {len(fields)}: {expression!r}")
    minute = _parse_cron_field(fields[0], minimum=0, maximum=59, names=None)
    hour = _parse_cron_field(fields[1], minimum=0, maximum=23, names=None)
    day_of_month = _parse_cron_field(fields[2], minimum=1, maximum=31, names=None)
    month = _parse_cron_field(fields[3], minimum=1, maximum=12, names=MONTH_NAMES)
    day_of_week = _parse_cron_field(fields[4], minimum=0, maximum=7, names=DAY_NAMES)
    normalized = frozenset(0 if value == 7 else value for value in day_of_week)
    return CronParts(
        minute=minute,
        hour=hour,
        day_of_month=day_of_month,
        month=month,
        day_of_week=normalized,
    )


def cron_next_after(parts: CronParts, after: datetime) -> datetime:
    """The first scheduled time strictly after ``after`` (same tzinfo).

    Day-of-month and day-of-week follow standard cron: when both are
    restricted a day matching either one runs; otherwise the restricted one
    (or every day when neither is) must match. Searches at most five years
    ahead; a schedule that never fires (for example February 30th) raises
    :exc:`ValueError`.
    """
    candidate = (after + timedelta(minutes=1)).replace(second=0, microsecond=0)
    for _ in range(5 * 366 + 2):  # one day-level pass per iteration bound
        if candidate.month in parts.month and _day_matches(parts, candidate):
            day_end = candidate.replace(hour=0, minute=0) + timedelta(days=1)
            while candidate < day_end:
                if candidate.minute in parts.minute and candidate.hour in parts.hour:
                    return candidate
                candidate += timedelta(minutes=1)
            continue  # crossed midnight without a match: re-check the new day
        candidate = _next_day(candidate)
    raise ValueError("cron schedule never fires within five years")


def _day_matches(parts: CronParts, candidate: datetime) -> bool:
    """Whether ``candidate``'s day satisfies the day-of-month/week fields."""
    dom_restricted = parts.day_of_month_restricted
    dow_restricted = parts.day_of_week_restricted
    if dom_restricted and not dow_restricted:
        return candidate.day in parts.day_of_month
    if dow_restricted and not dom_restricted:
        return (candidate.weekday() + 1) % 7 in parts.day_of_week
    if not dom_restricted and not dow_restricted:
        return True
    return candidate.day in parts.day_of_month or (candidate.weekday() + 1) % 7 in parts.day_of_week


def _next_day(value: datetime) -> datetime:
    return (value + timedelta(days=1)).replace(hour=0, minute=0)


def retry_delay_seconds(policy: RetryPolicy, failed_attempt: int) -> float:
    """Seconds to wait before the next try after ``failed_attempt`` failures.

    Full jitter: uniform in ``[0, ceiling]`` where the ceiling grows with
    ``backoff`` and is capped at ``max_delay_seconds``. ``failed_attempt``
    is 1-based (1 = the first failure).
    """
    if failed_attempt < 1:
        raise ValueError(f"failed_attempt is 1-based, got {failed_attempt}")
    if policy.backoff == "exponential":
        ceiling = policy.base_delay_seconds * (2.0 ** (failed_attempt - 1))
    elif policy.backoff == "linear":
        ceiling = policy.base_delay_seconds * failed_attempt
    else:
        ceiling = policy.base_delay_seconds
    ceiling = min(ceiling, policy.max_delay_seconds)
    return random.uniform(0, ceiling)  # noqa: S311 retry jitter, not a secret


@dataclass(frozen=True, slots=True)
class _JobEntry:
    spec: JobSpec
    fn: Callable[..., Awaitable[object]]
    module: str | None


@dataclass(frozen=True, slots=True)
class _ScheduleEntry:
    spec: ScheduleSpec
    fn: Callable[..., Awaitable[object]]
    module: str | None


class JobRegistry:
    """Name -> (spec, function) for background jobs.

    Lookup is by name, so unlike hooks there is no module-order sorting;
    :meth:`freeze` only locks the registry. Duplicate names fail fast.
    """

    def __init__(self) -> None:
        self._jobs: dict[str, _JobEntry] = {}
        self._frozen = False

    @property
    def names(self) -> list[str]:
        """Registered job names, sorted."""
        return sorted(self._jobs)

    def register(
        self,
        spec: JobSpec,
        fn: Callable[..., Awaitable[object]],
        *,
        module: str | None = None,
    ) -> Callable[..., Awaitable[object]]:
        """Record ``fn`` under ``spec.name``; duplicates raise."""
        if self._frozen:
            raise JobRegistryError("JobRegistry is frozen: register jobs before freeze().")
        if spec.name in self._jobs:
            raise JobRegistryError(f"duplicate job name {spec.name!r}")
        self._jobs[spec.name] = _JobEntry(spec, fn, module)
        return fn

    def get(self, name: str) -> tuple[JobSpec, Callable[..., Awaitable[object]]]:
        """The spec and function for ``name``; unknown names raise."""
        try:
            entry = self._jobs[name]
        except KeyError as exc:
            raise UnknownJobError(f"unknown job {name!r}") from exc
        return entry.spec, entry.fn

    def freeze(self) -> None:
        """Lock the registry: no more jobs can be registered."""
        self._frozen = True


class ScheduleRegistry:
    """Name -> (spec, function) for recurring schedules."""

    def __init__(self) -> None:
        self._schedules: dict[str, _ScheduleEntry] = {}
        self._frozen = False

    @property
    def names(self) -> list[str]:
        """Registered schedule names, sorted."""
        return sorted(self._schedules)

    def register(
        self,
        spec: ScheduleSpec,
        fn: Callable[..., Awaitable[object]],
        *,
        module: str | None = None,
    ) -> Callable[..., Awaitable[object]]:
        """Record ``fn`` under ``spec.name``; duplicates raise."""
        if self._frozen:
            raise JobRegistryError(
                "ScheduleRegistry is frozen: register schedules before freeze()."
            )
        if spec.name in self._schedules:
            raise JobRegistryError(f"duplicate schedule name {spec.name!r}")
        self._schedules[spec.name] = _ScheduleEntry(spec, fn, module)
        return fn

    def get(self, name: str) -> tuple[ScheduleSpec, Callable[..., Awaitable[object]]]:
        """The spec and function for ``name``; unknown names raise."""
        try:
            entry = self._schedules[name]
        except KeyError as exc:
            raise UnknownScheduleError(f"unknown schedule {name!r}") from exc
        return entry.spec, entry.fn

    def ordered(self) -> list[tuple[ScheduleSpec, Callable[..., Awaitable[object]]]]:
        """Every schedule in registration order (deterministic ticks)."""
        return [(entry.spec, entry.fn) for entry in self._schedules.values()]

    def freeze(self) -> None:
        """Lock the registry: no more schedules can be registered."""
        self._frozen = True


_default_jobs = JobRegistry()
_default_schedules = ScheduleRegistry()


def get_job_registry() -> JobRegistry:
    """The process-wide job registry populated by ``@job`` / ``@scheduled``."""
    return _default_jobs


def get_schedule_registry() -> ScheduleRegistry:
    """The process-wide schedule registry populated by ``@scheduled``."""
    return _default_schedules


def get_jobs() -> JobRegistry:
    """Alias of :func:`get_job_registry` (mirrors ``hooks.get_hooks``)."""
    return _default_jobs


def get_schedules() -> ScheduleRegistry:
    """Alias of :func:`get_schedule_registry`."""
    return _default_schedules


def register_job(
    spec: JobSpec, fn: Callable[..., Awaitable[object]], *, module: str | None = None
) -> Callable[..., Awaitable[object]]:
    """Register ``fn`` on the default job registry (usable as a decorator)."""
    return _default_jobs.register(spec, fn, module=module)


def register_schedule(
    spec: ScheduleSpec, fn: Callable[..., Awaitable[object]], *, module: str | None = None
) -> Callable[..., Awaitable[object]]:
    """Register ``fn`` on the default schedule registry."""
    return _default_schedules.register(spec, fn, module=module)


def freeze_jobs() -> None:
    """Lock the default job registry."""
    _default_jobs.freeze()


def freeze_schedules() -> None:
    """Lock the default schedule registry."""
    _default_schedules.freeze()


def discover_jobs(source: object) -> list[tuple[JobSpec, Callable[..., Awaitable[object]]]]:
    """Every ``@job`` / ``@scheduled`` function defined in ``source`` module."""
    found: list[tuple[JobSpec, Callable[..., Awaitable[object]]]] = []
    try:
        namespace = vars(source)
    except TypeError:
        return found
    for member in namespace.values():
        spec = getattr(member, "__job_spec__", None)
        if isinstance(spec, JobSpec) and callable(member):
            found.append((spec, cast("Callable[..., Awaitable[object]]", member)))
    return found


def discover_schedules(
    source: object,
) -> list[tuple[ScheduleSpec, Callable[..., Awaitable[object]]]]:
    """Every ``@scheduled`` function defined in ``source`` module."""
    found: list[tuple[ScheduleSpec, Callable[..., Awaitable[object]]]] = []
    try:
        namespace = vars(source)
    except TypeError:
        return found
    for member in namespace.values():
        spec = getattr(member, "__schedule_spec__", None)
        if isinstance(spec, ScheduleSpec) and callable(member):
            found.append((spec, cast("Callable[..., Awaitable[object]]", member)))
    return found
