"""No route may finish its transaction after its response started (issue #409).

FastAPI runs the code after a dependency's ``yield`` once the response has
been sent, unless the dependency is declared with ``scope="function"``. This
guard walks the dependencies of every route the real app serves, installed
modules included, so a new endpoint cannot bring the problem back.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import AsyncIterator, Callable, Iterable, Iterator
from pathlib import Path
from typing import Annotated, Any

import pytest
from erp_api.main import create_app
from erp_core.db import EngineTransaction
from erp_core.deps import TransactionContext, get_request_transaction
from fastapi import APIRouter, Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.responses import StreamingResponse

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


def _streams(route: Any) -> bool:
    """Whether the endpoint's body is produced after the endpoint returned."""
    endpoint = route.dependant.call
    returned = inspect.signature(endpoint, eval_str=True).return_annotation
    return _is_generator(endpoint) or any(
        isinstance(kind, type) and issubclass(kind, StreamingResponse)
        for kind in (getattr(route, "response_class", None), returned)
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
        if _streams(route) and any(
            dependency.call is get_request_transaction for dependency in dependencies
        ):
            problems.add(f"{route.path}: streams its body after the transaction has closed")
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


@pytest.mark.parametrize(
    ("endpoint", "problem"),
    [
        (_plain_transaction, 'get_request_transaction needs Depends(..., scope="function")'),
        (_late_dependency, '_late_resource needs Depends(..., scope="function")'),
        (_through_a_dependency, 'get_request_transaction needs Depends(..., scope="function")'),
        (_generator_endpoint, "streams its body after the transaction has closed"),
        (_streaming_endpoint, "streams its body after the transaction has closed"),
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
