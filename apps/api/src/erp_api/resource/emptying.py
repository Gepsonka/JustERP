"""What ``null`` means in a write, on documents and in rows alike (issue #449).

A field that is not sent stays as it is; ``null`` empties it, whatever its
type. An emptied field stores NULL and does not get its default again. Two
things stand against that:

- a field that is required, by its module or by the tenant, is refused (422);
- a column that always holds a value cannot store NULL. If its default is the
  empty value of its type (0, off, no text), that is what empty means there;
  any other default says something nobody chose, so the field is refused too.
  The compiled metadata calls such a field ``needs_value``, for the form.

A text that holds nothing but spaces is no value for a required field, nor for
one whose default is a text: it counts as ``null`` there (issue #514). In any
other field an empty text is a text.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Final

from erp_core import errors
from erp_core.i18n.metadata_labels import FieldLabels

from erp_api.models import WriteSpec

__all__ = ["NEEDS_VALUE_RESPONSE", "emptied_fields", "empty_values", "refuse_empty", "still_empty"]


#: The 422 of :func:`refuse_empty` for the OpenAPI document. The schema is the
#: one FastAPI declares by itself on a route that says nothing about its 422.
NEEDS_VALUE_RESPONSE: Final[dict[str, Any]] = {
    "description": "A field that needs a value was sent as null",
    "content": {
        "application/json": {"schema": {"$ref": "#/components/schemas/HTTPValidationError"}}
    },
}


def emptied_fields(spec: WriteSpec, body: Mapping[str, Any]) -> frozenset[str]:
    """The fields ``body`` empties."""
    return frozenset(
        name
        for name, value in body.items()
        if name in spec.writable
        and (value is None or (name in spec.no_blank and isinstance(value, str) and _blank(value)))
    )


def _blank(text: str) -> bool:
    return not text.strip()


def empty_values(spec: WriteSpec, emptied: Iterable[str]) -> dict[str, Any]:
    """What each emptied field stores: ``None``, or 0, off or no text if it must hold a value."""
    values: dict[str, Any] = {}
    for name in emptied:
        default = spec.model.model_fields[name].default
        # A field without a default has a sentinel here, which is not falsy.
        values[name] = default if name in spec.not_null and not default else None
    return values


def still_empty(spec: WriteSpec, values: Mapping[str, Any], names: Iterable[str]) -> list[str]:
    """Those of ``names`` that have no value, though their column needs one.

    An update asks for the fields it empties. A new document or row asks for
    all of them, because one that was left out may have no default either.
    """
    return [name for name in names if name in spec.not_null and values.get(name) is None]


def refuse_empty(spec: WriteSpec, names: Iterable[str]) -> None:
    """422 with the label of every field in ``names``; nothing if there is none."""
    lacking = sorted(names)
    if not lacking:
        return
    labels = FieldLabels(
        entity_key=spec.entity_key, fields=tuple((name, spec.labels[name]) for name in lacking)
    )
    raise errors.UnprocessableError(
        f"Must not be empty: {labels}",
        field_errors=[
            {"field": name, "code": "required", "message": "must not be empty"} for name in lacking
        ],
        code="must_not_be_empty",
        params={"fields": labels},
    )
