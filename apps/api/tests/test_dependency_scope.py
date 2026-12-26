"""No route may finish its transaction after its response started (issue #409).

FastAPI runs the code after a dependency's ``yield`` once the response has
been sent, unless the dependency is declared with ``scope="function"``. This
guard walks the dependencies of every route the real app serves, installed
modules included, so a new endpoint cannot bring the problem back.
"""

from __future__ import annotations

import functools
import inspect
import typing
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from pathlib import Path
from types import CodeType, FunctionType
from typing import Annotated, Any

import pytest
from erp_api.main import create_app
from erp_core.db import EngineTransaction
from erp_core.deps import TransactionContext, get_request_transaction
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Response
from fastapi.dependencies.models import Dependant
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

#: A stream or background task has no transaction left to work in.
LATE_WORK = "streams or runs a background task after the transaction has closed"

MODULES_DIR = Path(__file__).resolve().parents[3] / "modules"


def _routes(routes: Iterable[Any]) -> Iterator[Any]:
    """Every route with dependencies, expanding included routers and mounts."""
    for route in routes:
        expand = getattr(route, "effective_candidates", None)
        nested = expand() if callable(expand) else getattr(route, "routes", None)
        if nested is not None:
            yield from _routes(nested)
        elif getattr(route, "dependant", None) is not None:
            yield route


def _dependencies(dependant: Dependant) -> Iterator[Dependant]:
    for dependency in dependant.dependencies:
        yield dependency
        yield from _dependencies(dependency)


def _is_generator(call: Callable[..., Any] | None) -> bool:
    """Whether calling this gives a generator (also partials, wrappers and callable objects)."""
    while isinstance(call, functools.partial):
        call = call.func
    if call is None:
        return False
    candidates = (inspect.unwrap(call), inspect.unwrap(getattr(call, "__call__", call)))  # noqa: B004 - the method itself is inspected
    return any(
        inspect.isgeneratorfunction(candidate) or inspect.isasyncgenfunction(candidate)
        for candidate in candidates
    )


#: Names that mean "runs after the endpoint returned", in the code or as a type.
LATE_NAMES = frozenset(
    {"StreamingResponse", "EventSourceResponse", "BackgroundTask", "BackgroundTasks"}
)
LATE_TYPES = (StreamingResponse, BackgroundTask)


def _is_late(value: object) -> bool:
    """A type (or a union containing one) whose work runs after the endpoint returned."""
    if isinstance(value, type):
        return issubclass(value, LATE_TYPES)
    return any(_is_late(member) for member in typing.get_args(value))


def _code_objects(code: CodeType) -> Iterator[CodeType]:
    yield code
    for constant in code.co_consts:
        if isinstance(constant, CodeType):
            yield from _code_objects(constant)


def _functions(value: object) -> Iterator[FunctionType]:
    """The functions behind a global: itself, or the methods of a class."""
    if isinstance(value, FunctionType):
        yield value
    elif isinstance(value, type):
        yield from (item for item in vars(value).values() if isinstance(item, FunctionType))


def _reaches_late_work(endpoint: Callable[..., Any]) -> bool:
    """Whether the endpoint, or a function of ours it reaches, builds a stream or background task.

    Follows the global names the code uses, so it needs no annotations. It
    does not follow calls on objects (``self.helper()``, a service).
    """
    pending = list(_functions(inspect.unwrap(endpoint)))
    seen: set[FunctionType] = set()
    while pending:
        function = pending.pop()
        if function in seen:
            continue
        seen.add(function)
        for code in _code_objects(function.__code__):
            for name in code.co_names:
                value = function.__globals__.get(name)
                if name in LATE_NAMES or _is_late(value):
                    return True
                if str(getattr(value, "__module__", "")).startswith(("erp_", __name__)):
                    pending.extend(_functions(value))
    return False


def _works_after_returning(route: Any, dependencies: Iterable[Dependant]) -> bool:
    """Whether part of the endpoint's work runs after the endpoint returned."""
    endpoint = route.dependant.call
    returned = inspect.signature(endpoint, eval_str=True).return_annotation
    return (
        _is_generator(endpoint)
        or _is_late(getattr(route, "response_class", None))
        or _is_late(returned)
        or any(item.background_tasks_param_name for item in (route.dependant, *dependencies))
        or _reaches_late_work(endpoint)
    )


def late_cleanups(app: FastAPI) -> list[str]:
    """What still runs, or still needs the transaction, once a response has started."""
    problems = set()
    for route in _routes(app.routes):
        dependencies = list(_dependencies(route.dependant))
        for dependency in dependencies:
            if _is_generator(dependency.call) and dependency.scope != "function":
                name = getattr(dependency.call, "__qualname__", repr(dependency.call))
                problems.add(f'{route.path}: {name} needs Depends(..., scope="function")')
        if any(
            dependency.call is get_request_transaction for dependency in dependencies
        ) and _works_after_returning(route, dependencies):
            problems.add(f"{route.path}: {LATE_WORK}")
    return sorted(problems)


def test_no_route_cleans_up_after_its_response_started() -> None:
    app = create_app()
    mounted = {registration.module for registration in app.state.module_routers}
    with_routes = {path.parents[2].name for path in MODULES_DIR.glob("*/src/*/api.py")}
    assert with_routes, "no module routers found: the check would miss them"
    assert with_routes <= mounted, "every module must be installed for this check"
    assert late_cleanups(app) == []


async def _late_resource() -> AsyncIterator[int]:
    yield 1


async def _nested(tx: Annotated[EngineTransaction, Depends(get_request_transaction)]) -> None:
    del tx


async def _plain_transaction(
    tx: Annotated[EngineTransaction, Depends(get_request_transaction)],
) -> None:
    del tx


async def _late_dependency(value: Annotated[int, Depends(_late_resource)]) -> None:
    del value


async def _through_a_dependency(value: Annotated[None, Depends(_nested)]) -> None:
    del value


async def _generator_endpoint(tx: TransactionContext) -> AsyncIterator[int]:
    del tx
    yield 1


async def _streaming_endpoint(tx: TransactionContext) -> StreamingResponse:
    del tx
    return StreamingResponse(iter(()))


async def _union_endpoint(tx: TransactionContext) -> StreamingResponse | JSONResponse:
    del tx
    return JSONResponse({})


async def _hidden_stream_endpoint(tx: TransactionContext) -> Response:
    del tx
    return _build_response()


def _build_response() -> Response:
    return StreamingResponse(iter(()))


async def _unannotated_endpoint(tx: TransactionContext):  # type: ignore[no-untyped-def]  # noqa: ANN202 - the case under test
    del tx
    return StreamingResponse(iter(()))


async def _background_endpoint(tx: TransactionContext, tasks: BackgroundTasks) -> None:
    del tx, tasks


async def _response_background_endpoint(tx: TransactionContext) -> Response:
    del tx
    return JSONResponse({}, background=BackgroundTask(print))


@pytest.mark.parametrize(
    ("endpoint", "problem"),
    [
        (_plain_transaction, 'get_request_transaction needs Depends(..., scope="function")'),
        (_late_dependency, '_late_resource needs Depends(..., scope="function")'),
        (_through_a_dependency, 'get_request_transaction needs Depends(..., scope="function")'),
        (_generator_endpoint, LATE_WORK),
        (_streaming_endpoint, LATE_WORK),
        (_union_endpoint, LATE_WORK),
        (_hidden_stream_endpoint, LATE_WORK),
        (_unannotated_endpoint, LATE_WORK),
        (_background_endpoint, LATE_WORK),
        (_response_background_endpoint, LATE_WORK),
    ],
)
def test_the_guard_finds_a_late_cleanup(endpoint: Callable[..., Any], problem: str) -> None:
    app = FastAPI()
    router = APIRouter()
    router.get("/late", response_model=None)(endpoint)
    app.include_router(router, prefix="/api")
    assert late_cleanups(app) == [f"/api/late: {problem}"]


def test_the_guard_accepts_the_transaction_alias() -> None:
    app = FastAPI()

    @app.get("/fine")
    async def fine(tx: TransactionContext) -> None:
        del tx

    assert late_cleanups(app) == []
