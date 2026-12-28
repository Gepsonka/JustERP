"""Component table access, declared and enforced by the data layer (issue #362).

Postgres has one application role; the separation the ``erp_engine``,
``erp_worker`` and ``erp_auth`` grants used to give is
:mod:`erp_core.data.components`. Each test fails when its rule is removed:

- no Python component reaches the sign-in service's ``identity`` schema;
- the worker's own connections reach no business data (company, customer,
  memberships, module tables), only the queues, the outbox, the audit log
  and the catalogue rows its maintenance reads;
- the engine may send to a queue but never reads the archives or the queue
  registry, and never touches the index registry or the migration ledgers;
- a refused statement or write raises before anything reaches Postgres.
"""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from erp_core.data import (
    Component,
    ComponentAccessError,
    Table,
    TenantConnection,
    acting_as,
    current_component,
    insert,
    raw_write,
)
from erp_core.data.components import (
    COMPONENT_ACCESS,
    check_component_access,
    check_queue_operation,
    component_of,
)

ENGINE = COMPONENT_ACCESS[Component.ENGINE]
WORKER = COMPONENT_ACCESS[Component.WORKER]
PLATFORM = COMPONENT_ACCESS[Component.PLATFORM]
CLI = COMPONENT_ACCESS[Component.CLI]


@pytest.mark.parametrize("component", list(Component))
@pytest.mark.parametrize("table", ["identity.user", "identity.session", "identity.account"])
def test_no_component_reaches_the_sign_in_services_data(component: Component, table: str) -> None:
    assert not COMPONENT_ACCESS[component].allows(table)


@pytest.mark.parametrize(
    "table",
    [
        "core.company",
        "core.user_role",
        "core.tenant_member",
        "core.invitation",
        "crm.customer",
        "sales.sales_order",
        "meta.view",
    ],
)
def test_worker_reaches_no_business_data(table: str) -> None:
    assert not WORKER.allows(table)


@pytest.mark.parametrize(
    "table",
    [
        "events.outbox",
        "events.dead_letters",
        "queue.q_default",
        "queue.a_default",
        "queue.queues",
        "audit.change_log",
        "core.managed_index",
        "core.tenant",
    ],
)
def test_worker_reaches_its_own_tables(table: str) -> None:
    assert WORKER.allows(table)


@pytest.mark.parametrize(
    "table",
    [
        "queue.a_default",
        "queue.a_webhooks",
        "queue.queues",
        "core.managed_index",
        "core.custom_field_index_quota",
        "core.custom_field_index_proposal",
        "meta.module_migrations",
        "migrations.platform_migrations",
        "core.platform_job",
    ],
)
def test_engine_refuses_worker_and_platform_tables(table: str) -> None:
    assert not ENGINE.allows(table)


@pytest.mark.parametrize(
    "table",
    ["queue.q_default", "queue.q_webhooks", "core.company", "crm.customer", "audit.change_log"],
)
def test_engine_reaches_business_data_and_sends_to_queues(table: str) -> None:
    assert ENGINE.allows(table)


def test_platform_and_cli_reach_everything_but_identity() -> None:
    for access in (PLATFORM, CLI):
        assert access.allows("core.managed_index")
        assert access.allows("meta.module_migrations")
        assert access.allows("sales.sales_order")
    assert CLI.allows("migrations.platform_migrations")


def test_system_catalogues_and_bare_names_are_always_reachable() -> None:
    for access in COMPONENT_ACCESS.values():
        assert access.allows("pg_catalog.pg_class")
        assert access.allows("information_schema.tables")
        assert access.allows("moved")  # a CTE


def test_component_of_maps_code_to_components() -> None:
    assert component_of("apps/worker/src/erp_worker/dispatcher.py") is Component.WORKER
    assert component_of("apps/worker/src/erp_worker/ledger.py") is Component.ENGINE
    assert component_of("apps/api/src/erp_api/platform.py") is Component.PLATFORM
    assert component_of("apps/api/src/erp_api/users.py") is Component.ENGINE
    assert component_of("tools/erp-cli/src/erp_cli/tenant.py") is Component.CLI
    assert component_of("modules/crm/src/erp_crm/api.py") is Component.ENGINE
    assert component_of("modules/config_as_code/src/erp_config_as_code/cli.py") is Component.CLI


# ---------------------------------------------------------------------------
# Run-time enforcement
# ---------------------------------------------------------------------------
class _Unreachable:
    """A connection that fails the test if any statement reaches it."""

    async def fetch(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("the statement reached Postgres")

    execute = fetchrow = fetchval = fetch


def test_acting_as_sets_and_restores_the_component() -> None:
    assert current_component() is None
    with acting_as(Component.WORKER):
        assert current_component() is Component.WORKER
        with acting_as(Component.ENGINE):
            assert current_component() is Component.ENGINE
        assert current_component() is Component.WORKER
    assert current_component() is None


def test_no_declared_component_checks_nothing() -> None:
    check_component_access(["identity.user"])  # library code, tests: unchecked


async def test_tenant_connection_is_the_engine_by_default() -> None:
    tenant = uuid4()
    connection = TenantConnection(_Unreachable(), tenant)
    refused = r"engine component may not reach queue\.a_default"
    with pytest.raises(ComponentAccessError, match=refused):
        await connection.fetch("SELECT message FROM queue.a_default")
    with pytest.raises(ComponentAccessError, match=r"identity\.user"):
        await connection.fetchval('SELECT email FROM identity."user" WHERE id = $1', tenant)


async def test_tenant_connection_follows_the_declared_component() -> None:
    tenant = uuid4()
    connection = TenantConnection(_Unreachable(), tenant)
    with (
        acting_as(Component.WORKER),
        pytest.raises(ComponentAccessError, match=r"worker component may not reach crm\.customer"),
    ):
        await connection.fetch("SELECT id FROM crm.customer WHERE tenant_id = $1", tenant)


async def test_writes_are_refused_before_reaching_postgres() -> None:
    company = Table("core.company", columns=("name", "company_name"), register=False)
    with (
        acting_as(Component.WORKER),
        pytest.raises(ComponentAccessError, match=r"worker component may not reach core\.company"),
    ):
        await insert(_Unreachable(), company, {"name": "x"}, tenant_id=uuid4())
    archive = Table(
        "queue.a_t362", columns=("message",), key=("msg_id",), tenant_column=None, register=False
    )
    with pytest.raises(ComponentAccessError, match=r"engine component may not reach queue\.a_t362"):
        await raw_write(
            TenantConnection(_Unreachable(), uuid4()),
            archive,
            "DELETE FROM queue.a_t362",
            op="delete",
        )


@pytest.mark.parametrize("operation", ["read", "release", "archive", "delete", "pop", "create"])
def test_engine_only_sends_to_queues(operation: str) -> None:
    check_queue_operation("send", Component.ENGINE)
    with pytest.raises(ComponentAccessError):
        check_queue_operation(operation, Component.ENGINE)


def test_engine_sends_only_to_its_declared_queues() -> None:
    assert ENGINE.allows("queue.q_default")
    assert ENGINE.allows("queue.q_webhooks")
    assert ENGINE.allows("queue.q_long")
    assert not ENGINE.allows("queue.q_events")
    # Whose turn it is belongs to the worker.
    assert not ENGINE.allows("queue.turns")


@pytest.mark.parametrize("operation", ["send", "read", "release", "archive", "delete", "pop"])
def test_worker_consumes_queues(operation: str) -> None:
    check_queue_operation(operation, Component.WORKER)


@pytest.mark.parametrize("component", [Component.ENGINE, Component.WORKER])
def test_only_the_owner_creates_queues(component: Component) -> None:
    with pytest.raises(ComponentAccessError):
        check_queue_operation("create", component)
    check_queue_operation("create", Component.CLI)
    check_queue_operation("create", Component.PLATFORM)
    check_queue_operation("create", None)
