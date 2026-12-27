"""Why a report file was not made, kept so that everybody reads it in their own language.

A run keeps a code and its values, never a finished text: the person may change
their language, and an administrator may have another one.
"""

from __future__ import annotations

import json
from typing import Any, Final

import asyncpg
from erp_core import errors
from erp_core.i18n.catalog import LocalizedText
from erp_core.sdk.language import explain

from erp_reporting.groups import report_text

__all__ = ["FAILED", "failure_of", "failure_text"]

#: Said when there is nothing a person could do about it.
FAILED: Final = "reporting.files.failed"


def failure_of(exc: Exception, language: str) -> dict[str, Any]:
    """``{"code", "params"}`` for what a run ended with.

    Only a refusal says more than that it failed: every other error has words
    for developers, statements and addresses included. A refused definition says
    what is wrong with it if it has a code; missing rights and records are named
    in plain words, without the names of record types. ``language`` is for the
    values that are texts themselves.
    """
    if isinstance(exc, asyncpg.QueryCanceledError):
        return {"code": "reporting.files.too_long"}
    if isinstance(exc, errors.PermissionDenied):
        return {"code": "reporting.files.no_access"}
    if isinstance(exc, errors.NotFound):
        return {"code": "reporting.files.missing"}
    if not isinstance(exc, errors.ValidationError):
        return {"code": FAILED}
    if not exc.code:
        return {"code": "reporting.files.unfit"}
    return {
        "code": exc.code,
        "params": {name: _plain(value, language) for name, value in exc.params.items()},
    }


def _plain(value: Any, language: str) -> Any:
    if isinstance(value, bool | int | float | str):
        return value
    return value.text(language) if isinstance(value, LocalizedText) else str(value)


def failure_text(stored: str | None, language: str) -> str:
    """A stored failure in ``language``."""
    failure: dict[str, Any] = json.loads(stored) if stored else {"code": FAILED}
    told = errors.DomainError("", code=failure["code"], params=failure.get("params"))
    # Without a text: the module that had it is gone.
    return explain(told, language=language)[0]["message"] or report_text(FAILED, language)
