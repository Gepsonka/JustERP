"""Test helpers for kernel and module test suites.

- :mod:`erp_core.testing.memory` — the in-memory double of the module SDK
  (:class:`InMemoryDocuments`, :func:`memory_engine`,
  :func:`override_documents`): module unit tests without Postgres or the
  API app (issue #347); :class:`InMemoryTables` — the in-memory double of
  the write layer (:mod:`erp_core.testing.tables`, issue #356). Module
  tests may import this package; module sources may not (CI import guard);
- :func:`create_app` / :func:`clear_module_enabled_cache` — the installed
  engine's app for module integration tests (``db`` marker), reached
  through the ``erp.sdk:host`` entry point so module tests never import
  ``erp_api``;
- :func:`hold_rows` — holds row locks so that simultaneous requests really
  overlap (issue #456);
- :func:`check_repeated_post` — a route with ``repeat_safe`` gives its answer again,
  for as long as the caller may read the records in it (issue #421);
- :data:`ID_SPELLINGS` — the other ways to write one id (issue #501);
- :func:`create_identity_user` / :func:`delete_identity_user` — identity
  users in the sign-in service's own identity database (issues #327, #362);
- :func:`logged_queries` / :func:`index_plan` — the SQL a connection really
  ran, and whether an index gives its rows in order (issue #481).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from erp_core.sdk.backend import load_entry_point
from erp_core.testing.identity import create_identity_user, delete_identity_user
from erp_core.testing.ids import ID_SPELLINGS
from erp_core.testing.locks import RowQueue, hold_rows
from erp_core.testing.memory import (
    InMemoryDocuments,
    memory_engine,
    override_documents,
)
from erp_core.testing.notifications import PublishedMessages, record_published
from erp_core.testing.queries import LoggedQuery, index_plan, logged_queries
from erp_core.testing.repeats import check_repeated_post
from erp_core.testing.tables import InMemoryTables, MemoryTransaction, NoDatabaseError

if TYPE_CHECKING:
    from fastapi import FastAPI

    from erp_core.modules.registration import RouterRegistration

__all__ = [
    "ID_SPELLINGS",
    "InMemoryDocuments",
    "InMemoryTables",
    "IntegrationHost",
    "LoggedQuery",
    "MemoryTransaction",
    "NoDatabaseError",
    "PublishedMessages",
    "RowQueue",
    "check_repeated_post",
    "clear_module_enabled_cache",
    "create_app",
    "create_identity_user",
    "delete_identity_user",
    "hold_rows",
    "index_plan",
    "logged_queries",
    "memory_engine",
    "override_documents",
    "record_published",
]


class IntegrationHost(Protocol):
    """What an engine offers module integration tests (``erp.sdk:host``)."""

    def create_app(
        self, *, module_routers: tuple[RouterRegistration, ...] | None = None
    ) -> FastAPI:
        """The full API app (installed module routers unless given)."""
        ...

    def clear_module_enabled_cache(self, *, tenant_id: UUID | str | None = None) -> None:
        """Forget cached module enablement (all tenants, or one)."""
        ...


def _host() -> IntegrationHost:
    host: IntegrationHost = load_entry_point("host")
    return host


def create_app(*, module_routers: tuple[RouterRegistration, ...] | None = None) -> FastAPI:
    """The engine's API app, for module integration tests against a live database.

    ``module_routers=()`` builds it without any module router (absence tests).
    """
    return _host().create_app(module_routers=module_routers)


def clear_module_enabled_cache(*, tenant_id: UUID | str | None = None) -> None:
    """Forget the app's cached module enablement (its module routes) after a flip."""
    _host().clear_module_enabled_cache(tenant_id=tenant_id)
