"""Texts in the language of a person: labels and refusals (since SDK 1.17.0).

A route or a job that writes text for somebody (a file, a notice, the errors of
an import) asks here for their language and for what their screens call things.
A module's own texts come from its catalogs with
:func:`erp_core.i18n.module_translate`. Part of the module SDK
(:mod:`erp_core.sdk`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from erp_core import errors
from erp_core.engine import EngineHandle
from erp_core.sdk.backend import engine_backend

if TYPE_CHECKING:
    from erp_core.db import EngineConnection

__all__ = ["choice_labels", "explain", "reader_language"]


async def reader_language(
    connection: EngineConnection,
    *,
    tenant_id: UUID,
    user_id: UUID,
    accept_language: str | None = None,
) -> str:
    """The person's own choice, else the tenant's, else what the browser asks for.

    The order the screens use. A job has no browser and leaves the header out.
    """
    return await engine_backend().reader_language(
        connection, tenant_id=tenant_id, user_id=user_id, accept_language=accept_language
    )


async def choice_labels(
    engine: EngineHandle, entity_key: str, *, language: str
) -> dict[str, dict[str, str]]:
    """What the choices of each select field are called: ``{field: {value: label}}``.

    The names the tenant gave them itself are included.
    """
    return await engine_backend().choice_labels(engine, entity_key, language=language)


def explain(exc: errors.DomainError, *, language: str) -> list[dict[str, str]]:
    """A refusal as ``{"field", "message"}`` entries, as an API answer would word it.

    ``field`` is empty for what is about the whole record. A refusal without a
    translation (no ``code``) keeps its English text.
    """
    return engine_backend().explain(exc, language=language)
