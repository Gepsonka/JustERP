"""The API app as the module SDK's engine (issue #347).

The SDK finds this adapter through the ``erp.sdk`` entry points; these pin
that wiring and the pure building blocks it forwards. Document operations
through the adapter are covered end to end by the module suites (CRM lead
conversion, import dry runs, reporting builders) on a live database.
"""

from __future__ import annotations

import json

import pytest
from erp_api.main import create_app
from erp_api.sdk_backend import ApiEngineBackend
from erp_core import errors, testing
from erp_core.sdk import backend, http, query


def test_entry_point_resolves_to_the_api_adapter() -> None:
    assert isinstance(backend.engine_backend(), ApiEngineBackend)
    assert backend.engine_backend() is backend.engine_backend()


def test_documents_default_to_the_engine() -> None:
    assert backend.document_backend() is backend.engine_backend()


def test_query_blocks_forward_to_the_engine() -> None:
    assert query.split_table("crm.customer") == ("crm", "customer")
    assert query.offset_placeholders("a = $1 AND b = $2", 3) == "a = $4 AND b = $5"
    assert query.check_identifier("column", "customer_name") == "customer_name"
    with pytest.raises(errors.IntegrationError):
        query.check_identifier("column", 'x"; DROP')
    assert {"id", "name", "version"} <= query.readable_standard_fields()
    assert query.aggregate_sql("count", None) == ("COUNT(*)", "COUNT(*)", None)


def test_problem_response_is_problem_json() -> None:
    response = http.problem_response(409, "about:blank", "Conflict", detail="stale")

    assert response.status_code == 409
    assert response.media_type == "application/problem+json"
    assert json.loads(bytes(response.body)) == {
        "type": "about:blank",
        "title": "Conflict",
        "status": 409,
        "detail": "stale",
    }


def test_testing_host_builds_the_app() -> None:
    app = testing.create_app(module_routers=())

    assert app.title == create_app(module_routers=()).title
    testing.clear_module_enabled_cache()
