"""The CI component table guard (issue #362): clean on the repository, loud on a violation."""

from __future__ import annotations

import sys
from pathlib import Path

from erp_core.data import Component

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "ci"))

import check_component_tables as guard  # noqa: E402


def _refused(source: str, component: Component) -> list[str]:
    return [finding.table for finding in guard.check_source(source, "x.py", component)]


def test_repository_passes_the_guard() -> None:
    assert guard.main(["--root", str(ROOT)]) == 0


def test_sql_literal_reaching_identity_is_refused_everywhere() -> None:
    source = "async def f(c):\n    return await c.fetch('SELECT email FROM identity.\"user\"')\n"
    for component in Component:
        assert _refused(source, component) == ["identity.user"]


def test_worker_code_reading_business_data_is_refused() -> None:
    source = (
        "async def f(c, t):\n"
        '    await c.fetch("SELECT c.id FROM crm.customer c"\n'
        '                  " JOIN core.company k ON k.id = c.company_id"\n'
        '                  " WHERE c.tenant_id = $1", t)\n'
        '    await c.fetch("SELECT id FROM events.outbox")\n'
    )
    assert _refused(source, Component.WORKER) == ["core.company", "crm.customer"]
    assert _refused(source, Component.ENGINE) == []


def test_engine_code_reading_queue_archives_is_refused() -> None:
    source = (
        'ARCHIVE = "queue.a_default"\n'
        "async def f(c):\n"
        '    await c.fetch(f"SELECT message FROM {ARCHIVE}")\n'
        '    await c.execute("INSERT INTO queue.q_default (vt, message) VALUES (now(), $1)")\n'
    )
    assert _refused(source, Component.ENGINE) == ["queue.a_default"]
    assert _refused(source, Component.WORKER) == []


def test_table_declarations_are_checked() -> None:
    source = 'REGISTRY = Table("core.managed_index", columns=("kind",))\n'
    assert _refused(source, Component.ENGINE) == ["core.managed_index"]
    assert _refused(source, Component.PLATFORM) == []


def test_test_helpers_are_outside_every_component() -> None:
    paths = {relative for relative, _, _ in guard.sources(ROOT)}
    assert "packages/erp-core/src/erp_core/testing/identity.py" not in paths
    assert "apps/worker/src/erp_worker/dispatcher.py" in paths
