"""Texts in the language of a person, for modules (``erp_core.sdk.language``, issue #524)."""

from __future__ import annotations

import uuid
from typing import cast

import asyncpg
import pytest
from erp_core import errors
from erp_core.db import EngineConnection
from erp_core.sdk.language import explain, reader_language
from test_my_files import ADMIN_DSN, Desk
from test_my_files import desk as desk  # noqa: PLC0414 a fixture


@pytest.mark.db
async def test_the_person_decides_before_the_tenant_and_the_browser(desk: Desk) -> None:
    connection = await asyncpg.connect(ADMIN_DSN)
    try:

        async def _language(accept_language: str | None = None) -> str:
            return await reader_language(
                cast("EngineConnection", connection),
                tenant_id=desk.tenant_id,
                user_id=desk.user_id,
                accept_language=accept_language,
            )

        assert await _language() == "en"
        await connection.execute(
            "UPDATE core.tenant SET default_language = 'hu' WHERE id = $1", desk.tenant_id
        )
        assert await _language() == "hu"
        await connection.execute(
            "INSERT INTO core.tenant_member (tenant_id, user_id, language) VALUES ($1, $2, 'de')"
            " ON CONFLICT (tenant_id, user_id) DO UPDATE SET language = 'de'",
            desk.tenant_id,
            desk.user_id,
        )
        assert await _language("fr") == "de"
    finally:
        await connection.close()


def test_a_refusal_is_explained_as_an_answer_words_it() -> None:
    by_field = errors.ValidationError(
        "Missing required field: name",
        field_errors=[{"field": "name", "message": "is required", "code": "required"}],
    )
    assert explain(by_field, language="hu") == [{"field": "name", "message": "Ez a mező kötelező."}]
    whole = errors.NotFound("Unknown widget", code="not_found")
    [entry] = explain(whole, language="hu")
    assert entry["field"] == ""
    assert "Unknown widget" not in entry["message"]
    unnamed = uuid.uuid4()
    assert explain(errors.ConflictError(f"Taken by {unnamed}"), language="hu") == [
        {"field": "", "message": f"Taken by {unnamed}"}
    ]
