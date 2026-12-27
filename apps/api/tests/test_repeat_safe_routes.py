"""Every ``POST`` of a module says whether it may be sent twice (issue #421).

A route that creates something declares ``@repeat_safe``, which shows as the
``Idempotency-Key`` header in the module's API document. The others stand here
with the reason why a second one does no harm. So a new route fails this test
until somebody has decided, and a decorator that gets lost is noticed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Final

from erp_core.definitions.loader import load_definitions, module_folders
from erp_core.testing import create_app
from pydantic import BaseModel
from test_service_account_routes import _routes

SNAPSHOTS = Path(__file__).resolve().parents[1] / "openapi" / "modules"

ENTITIES = {
    shipped.definition.key
    for manifest in SNAPSHOTS.parents[3].glob("modules/*/module.yaml")
    for shipped in load_definitions(module_folders(manifest.parent.name, manifest.parent)).entities
}

#: Repeating these makes no second document, by the reason they stand under.
WITHOUT_A_KEY: Final = {
    "only reads or tries out": {
        "compliance/anonymizations/preview",
        "config/plan",
        "import_export/import/{entity}/{job_id}/preview",
        "m/labels/preview",
        "m/labels/rows",
        "m/labels/templates/preview",
        "m/printing/formats/{format_id}/html",
        "m/printing/formats/{format_id}/preview",
        "reporting/dashboards/{dashboard_id}/run",
        "reporting/reports/validate",
        "reporting/run/builder",
        "reporting/run/query/{key}",
        "reporting/run/report/{report_id}",
    },
    "leaves the same state, or refuses the second time": {
        "accounting/periods/generate",
        "accounting/periods/{period_id}/close",
        "accounting/periods/{period_id}/reopen",
        "accounting/years/{year_id}/close",
        "accounting/years/{year_id}/reopen",
        "compliance/anonymizations/execute",
        "compliance/anonymizations/{run_id}/cancel",
        "compliance/exports/{job_id}/cancel",
        "compliance/exports/{job_id}/run",
        "config/apply",
        "import_export/import/{entity}/{job_id}/run",
        "m/printing/formats/{format_id}/render",
        "notifications/read-all",
        "notifications/{notification_id}/read",
        "payments/statement-lines/{line_id}/match",
        "payments/statement-lines/{line_id}/unmatch",
        "payments/statements/import",
        "webhooks/deliveries/{delivery_id}/redeliver",
    },
    "makes one more file or job for the person who asked, which expires": {
        "compliance/exports",
        "import_export/export/{entity}",
        "import_export/import/{entity}",
        "m/labels/jobs",
        "m/printing/batches/render",
        "m/printing/lists/render",
        "reporting/runs",
    },
    "makes one more of an administrator's own settings, seen in its list": {
        "m/labels/templates",
        "m/printing/formats",
        "m/printing/formats/{format_id}/restore",
        "webhooks/subscriptions",
        "webhooks/subscriptions/{subscription_id}/secret/rotate",
        "webhooks/subscriptions/{subscription_id}/test",
    },
}


def _takes_a_key(route: dict[str, Any]) -> bool:
    return any(item.get("name") == "Idempotency-Key" for item in route.get("parameters", []))


def test_every_module_route_that_creates_something_is_repeat_safe() -> None:
    routes = {
        path.removeprefix("/api/v1/"): _takes_a_key(methods["post"])
        for snapshot in SNAPSHOTS.glob("*.json")
        for path, methods in json.loads(snapshot.read_text())["paths"].items()
        if "post" in methods
    }
    listed = set().union(*WITHOUT_A_KEY.values())

    undecided = sorted(path for path, keyed in routes.items() if not keyed and path not in listed)
    assert undecided == [], "declare @repeat_safe, or say here why a second one does no harm"
    assert sorted(path for path in listed if routes.get(path) is not False) == []


def test_every_repeat_safe_route_names_the_records_in_its_answer() -> None:
    """A repeated request checks these for the caller's rights, so none may be left out."""
    named = {
        route.path: (route.endpoint.records, route.response_model)
        for route in _routes(create_app().routes)
        if hasattr(route.endpoint, "records")
    }
    keyed = {
        path
        for snapshot in SNAPSHOTS.glob("*.json")
        for path, methods in json.loads(snapshot.read_text())["paths"].items()
        if _takes_a_key(methods.get("post", {}))
    }
    # A module's routes are served under two prefixes; the reference has one.
    assert keyed <= named.keys()

    for path, (records, model) in named.items():
        entities = [records] if isinstance(records, str) else records.values()
        for entity in entities:
            in_path = entity.startswith("{") and entity in path
            assert in_path or entity in ENTITIES, f"{path}: {entity}"
        if isinstance(model, type) and issubclass(model, BaseModel):
            assert records.keys() == model.model_fields.keys(), path
