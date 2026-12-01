"""HTTP-level coded-error localization (issue #64)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from erp_api.main import create_app
from erp_core import errors
from fastapi import FastAPI


def _app() -> FastAPI:
    app = create_app()

    @app.get("/__test/error/{name}")
    async def raise_error(name: str) -> Any:
        if name == "accounting":
            raise errors.ValidationError(
                "Invalid voucher: closed period",
                field_errors=[
                    {
                        "field": "posting_date",
                        "code": "accounting.error.closed_period",
                        "message": "falls in a closed period",
                    }
                ],
                code="accounting.error.closed_period",
                params={"date": "2026-01-31"},
            )
        if name == "accounting_no_params":
            raise errors.ValidationError(
                "Invalid voucher: closed period",
                field_errors=[
                    {
                        "field": "posting_date",
                        "code": "accounting.error.closed_period",
                        "message": "falls in a closed period",
                    }
                ],
                code="accounting.error.closed_period",
            )
        if name == "accounting_brace":
            raise errors.ValidationError(
                "Invalid voucher: closed period",
                field_errors=[
                    {
                        "field": "posting_date",
                        "code": "accounting.error.closed_period",
                        "message": "falls in a closed period",
                    }
                ],
                code="accounting.error.closed_period",
                params={"date": "{weird}"},
            )
        if name == "invoicing":
            raise errors.ValidationError(
                "Invalid invoice: unknown currency",
                field_errors=[
                    {
                        "field": "currency_code",
                        "code": "invoicing.error.unknown_currency",
                        "message": "no active master data currency",
                    }
                ],
                code="invoicing.error.unknown_currency",
                params={"currency": "XYZ"},
            )
        if name == "payments":
            raise errors.ValidationError(
                "Invalid match",
                field_errors=[
                    {
                        "field": "payment_entry",
                        "code": "payments.error.direction_mismatch",
                        "message": "choose a Receive payment",
                    }
                ],
                code="payments.error.direction_mismatch",
            )
        if name == "tax":
            raise errors.ValidationError(
                "Unknown tax category",
                field_errors=[
                    {
                        "field": "lines[0].tax_category",
                        "code": "tax_hu.error.unknown_category",
                        "message": "unknown tax category",
                    }
                ],
                code="tax_hu.error.unknown_category",
            )
        if name == "unprocessable":
            raise errors.UnprocessableError(
                "Invalid request shape",
                field_errors=[
                    {
                        "field": "posting_date",
                        "code": "accounting.error.closed_period",
                        "message": "closed",
                    }
                ],
                code="accounting.error.closed_period",
                params={"date": "2026-01-31"},
            )
        if name == "conflict":
            raise errors.ConflictError(
                "Conflict",
                field_errors=[
                    {
                        "field": "posting_date",
                        "code": "accounting.error.closed_period",
                        "message": "closed",
                    }
                ],
                code="accounting.error.closed_period",
                params={"date": "2026-01-31"},
            )
        if name == "forged":
            raise errors.ValidationError("Source text", code="shell.nav.home")
        raise errors.ValidationError("unused")

    return app


async def _request(name: str, language: str) -> dict[str, Any]:
    transport = httpx.ASGITransport(app=_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(f"/__test/error/{name}", headers={"Accept-Language": language})
    assert response.status_code in (400, 409, 422), response.text
    assert response.headers["content-language"] == language
    return dict(response.json())


@pytest.mark.parametrize(
    ("name", "detail", "message"),
    [
        (
            "accounting",
            "The posting date 2026-01-31 falls in a closed period.",
            "The posting date 2026-01-31 falls in a closed period.",
        ),
        (
            "invoicing",
            "The currency XYZ is not active in Master data.",
            "The currency XYZ is not active in Master data.",
        ),
        (
            "payments",
            (
                "Invalid match: a deposit matches a Receive payment"
                " and a withdrawal matches a Pay payment."
            ),
            (
                "Invalid match: a deposit matches a Receive payment"
                " and a withdrawal matches a Pay payment."
            ),
        ),
        ("tax", "Unknown tax category.", "Unknown tax category."),
    ],
)
async def test_coded_errors_fill_placeholders_in_english(
    name: str, detail: str, message: str
) -> None:
    body = await _request(name, "en")
    assert body["detail"] == detail
    assert body["errors"][0]["message"] == message


@pytest.mark.parametrize(
    ("name", "detail", "message"),
    [
        (
            "accounting",
            "A könyvelési dátum (2026-01-31) lezárt időszakra esik.",
            "A könyvelési dátum (2026-01-31) lezárt időszakra esik.",
        ),
        (
            "invoicing",
            "A(z) XYZ pénznem nem aktív a törzsadatokban.",
            "A(z) XYZ pénznem nem aktív a törzsadatokban.",
        ),
        (
            "payments",
            (
                "Érvénytelen egyeztetés: a befizetés beérkező (Receive),"
                " a kifizetés kimenő (Pay) fizetéshez tartozik."
            ),
            (
                "Érvénytelen egyeztetés: a befizetés beérkező (Receive),"
                " a kifizetés kimenő (Pay) fizetéshez tartozik."
            ),
        ),
        ("tax", "Ismeretlen adókategória.", "Ismeretlen adókategória."),
    ],
)
async def test_coded_errors_fill_placeholders_in_hungarian(
    name: str, detail: str, message: str
) -> None:
    body = await _request(name, "hu")
    assert body["detail"] == detail
    assert body["errors"][0]["message"] == message


async def test_missing_params_fall_back_to_the_entry_message() -> None:
    for language in ("en", "hu"):
        body = await _request("accounting_no_params", language)
        assert "{date}" not in body["errors"][0]["message"]
        assert body["errors"][0]["message"] == "falls in a closed period"
        assert "{date}" not in body["detail"]


async def test_forged_namespace_keeps_the_source_text() -> None:
    # shell.nav.home exists in the kernel catalog; treating it as an error
    # key would localize "Home" instead of keeping the raised source text.
    body = await _request("forged", "hu")
    assert body["detail"] == "Source text"
    assert body["type"] == "validation_error"


@pytest.mark.parametrize("name", ["unprocessable", "conflict"])
async def test_unprocessable_and_conflict_handlers_localize_params(name: str) -> None:
    body = await _request(name, "hu")
    assert body["errors"][0]["message"] == (
        "A könyvelési dátum (2026-01-31) lezárt időszakra esik."
    )


async def test_param_values_containing_braces_are_not_mistaken_for_missing_args() -> None:
    body = await _request("accounting_brace", "hu")
    assert "{weird}" in body["detail"]
    assert "{weird}" in body["errors"][0]["message"]
