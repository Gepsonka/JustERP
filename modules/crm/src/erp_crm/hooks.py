"""Lifecycle hooks of the CRM documents."""

from __future__ import annotations

from typing import Any

from erp_core import errors

ADDRESS = "crm.Address"

__all__ = ["ADDRESS", "validate_address"]


async def validate_address(doc: Any, ctx: Any) -> None:
    """An address belongs to a customer or a contact: name both fields if it has neither."""
    del ctx
    if doc.get("customer") is not None or doc.get("contact") is not None:
        return
    code = "crm.error.address_owner"
    raise errors.ValidationError(
        "An address needs a customer or a contact",
        field_errors=[
            {"field": field, "code": code, "message": "choose a customer or a contact"}
            for field in ("customer", "contact")
        ],
        code=code,
    )
