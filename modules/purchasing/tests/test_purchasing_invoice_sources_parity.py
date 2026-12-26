"""Sales and Purchasing ship two copies of the ``invoice_sources`` contract (issue #348).

Invoicing calls both through one code path, so the copies must not drift:
the same public methods with the same parameters, and the same fields on
the returned headers and lines. A malformed stored order link is a 400 in
both, as it was when Invoicing parsed it itself.
"""

from __future__ import annotations

import dataclasses
import inspect
from typing import Any
from uuid import uuid4

import pytest
from erp_core import errors
from erp_purchasing import invoice_sources as purchasing
from erp_sales import invoice_sources as sales


def _methods(service: type) -> dict[str, list[tuple[str, Any, Any]]]:
    return {
        name: [
            (param.name, param.kind, param.default)
            for param in inspect.signature(member).parameters.values()
        ]
        for name, member in inspect.getmembers(service, inspect.iscoroutinefunction)
        if not name.startswith("_")
    }


def test_both_services_expose_the_same_methods_and_parameters() -> None:
    assert _methods(sales.InvoiceSourcesService) == _methods(purchasing.InvoiceSourcesService)
    assert set(_methods(sales.InvoiceSourcesService)) == {
        "headers",
        "lines",
        "lines_of",
        "lock_lines",
        "document_lines_for",
        "party_names",
    }


@pytest.mark.parametrize("name", ["SourceHeader", "SourceLine"])
def test_both_services_return_the_same_shapes(name: str) -> None:
    def fields(module: Any) -> list[tuple[str, str]]:
        return [(f.name, str(f.type)) for f in dataclasses.fields(getattr(module, name))]

    assert fields(sales) == fields(purchasing)


@pytest.mark.parametrize(
    ("module", "field"), [(sales, "sales_order_line"), (purchasing, "purchase_order_line")]
)
def test_a_malformed_order_link_is_a_400(module: Any, field: str) -> None:
    row = {
        "id": uuid4(),
        "parent_id": uuid4(),
        "item": uuid4(),
        "qty": "1",
        "rate": None,
        "discount_percent": None,
        "tax_rate": None,
        "tax_amount": None,
        "order_line": "not-a-uuid",
    }
    with pytest.raises(errors.ValidationError) as raised:
        module._line(row)
    assert raised.value.field_errors == [{"field": field, "message": "is not a valid id"}]
