"""Kernel document validation is independent of the module hook registry (#63)."""

from __future__ import annotations

import pytest
from erp_core import errors
from erp_core.kernel.validation import validate_kernel_document, validate_tax_settings
from erp_core.modules.registration import register_modules


@pytest.mark.asyncio
async def test_minimal_boot_has_no_hooks_but_runs_kernel_validation() -> None:
    result = await register_modules({})
    assert list(result.hooks.all_functions()) == []

    await validate_kernel_document(
        "core.TaxSettings",
        {"provider": "simple"},
        services=result.services,
        features=result.features,
    )
    with pytest.raises(errors.ValidationError) as missing:
        await validate_tax_settings(
            {"provider": "not-a-pack"},
            services=result.services,
            features=result.features,
        )
    assert missing.value.field_errors[0]["field"] == "provider"
    assert list(result.hooks.all_functions()) == []
