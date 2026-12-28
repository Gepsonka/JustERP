"""Every queue that shipped work uses is served without any setting (issue #597).

A queue that no worker takes fills up in silence, so the settings, the example
file, both Compose files and the Helm chart are held to the same list.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from erp_core.jobs import JOB_QUEUES, get_jobs, get_schedules
from erp_core.kernel.schema.queue import KERNEL_QUEUES
from erp_core.modules.discovery import discover_modules
from erp_core.modules.registration import register_modules
from erp_core.registries import module_entries
from erp_worker import main as _worker  # noqa: F401 registers the worker's own jobs
from erp_worker.dispatcher import DISPATCH_QUEUES
from erp_worker.runner import RunnerSettings

ROOT = Path(__file__).parents[3]


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch) -> set[str]:
    monkeypatch.delenv("WORKER_QUEUES", raising=False)
    return set(RunnerSettings().queues)


async def test_the_default_worker_takes_the_jobs_of_every_module(served: set[str]) -> None:
    result = await register_modules(module_entries(discover_modules()))
    uses = {
        name: registry.get(name)[0].queue
        for registry in (result.jobs_registry, result.schedules, get_jobs(), get_schedules())
        for name in registry.names
    }
    assert {"webhooks.deliver", "webhooks.prune"} <= set(uses)
    assert {name: queue for name, queue in uses.items() if queue not in served} == {}


def test_the_default_worker_takes_every_queue_a_message_can_go_to(served: set[str]) -> None:
    assert served >= {*KERNEL_QUEUES, *JOB_QUEUES, *DISPATCH_QUEUES}


def test_the_example_file_names_the_same_queues(served: set[str]) -> None:
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    lines = re.findall(r"^#? ?WORKER_QUEUES=(.*)$", text, flags=re.MULTILINE)
    assert [set(json.loads(line)) for line in lines] == [served]


def test_the_chart_has_a_pool_for_every_queue(served: set[str]) -> None:
    values = yaml.safe_load((ROOT / "deploy/helm/justerp/values.yaml").read_text(encoding="utf-8"))
    pools = [queue for pool in values["workerPools"] for queue in pool["queues"]]
    assert set(pools) == served


def test_compose_leaves_the_queues_to_the_default() -> None:
    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert "WORKER_QUEUES" not in compose["services"]["worker"]["environment"]
