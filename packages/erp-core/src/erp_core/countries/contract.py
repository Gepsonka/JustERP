"""Country pack contract test helper shared by packs (issue #64)."""

from __future__ import annotations

from erp_core.countries.registry import CountryPackError, validate_country_pack
from erp_core.countries.types import CountryPack

__all__ = ["CountryPackContractError", "assert_country_pack_contract"]


class CountryPackContractError(AssertionError):
    """A pack violates the kernel country contract (test helper failure)."""


def assert_country_pack_contract(pack: CountryPack) -> CountryPack:
    """Assert a pack satisfies the kernel contract and return it.

    Covers the mechanical rules only (code shapes, a supported language,
    non-empty formats, compilable patterns, deterministic validators);
    each pack still tests its own country rules, such as the Hungarian
    adószám checksum table.
    """
    try:
        return validate_country_pack(pack)
    except CountryPackError as exc:
        raise CountryPackContractError(str(exc)) from exc
