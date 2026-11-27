"""Unit tests for the language registry (issue #254 §1).

Resolution order (user language, tenant default, Accept-Language, then
English), base-language fallback (``pt-BR`` → ``pt`` → ``en``), header
parsing, and the allowed-set rules tenant admins configure. Pure: no
database needed.
"""

from __future__ import annotations

import pytest
from erp_core.i18n.registry import (
    DEFAULT_LANGUAGE,
    SUPPORTED_LANGUAGES,
    allowed_languages,
    canonical_tag,
    fallback_chain,
    find_language,
    is_supported,
    negotiate_language,
    parse_accept_language,
    resolve_language,
)


def test_wave_one_languages_are_listed() -> None:
    codes = [entry.code for entry in SUPPORTED_LANGUAGES if not entry.pseudo]
    assert codes == ["en", "es", "fr", "de", "hu", "pt-BR", "zh-Hans", "ja"]


def test_pseudo_locales_are_flagged_and_rtl_for_arabic() -> None:
    pseudo = {entry.code: entry for entry in SUPPORTED_LANGUAGES if entry.pseudo}
    assert set(pseudo) == {"en-XA", "ar-XB"}
    assert pseudo["ar-XB"].direction == "rtl"
    assert pseudo["en-XA"].direction == "ltr"


def test_endonyms_come_from_cldr() -> None:
    names = {entry.code: entry.name for entry in SUPPORTED_LANGUAGES}
    assert names["de"] == "Deutsch"
    assert names["hu"] == "magyar"
    assert names["ja"] == "日本語"
    assert names["zh-Hans"] == "简体中文"
    assert names["pt-BR"] == "Português (Brasil)"


def test_canonical_tag_normalizes_case_and_separators() -> None:
    assert canonical_tag("pt-br") == "pt-BR"
    assert canonical_tag("pt_BR") == "pt-BR"
    assert canonical_tag("zh-hans") == "zh-Hans"
    assert canonical_tag("de-AT") == "de-AT"
    assert canonical_tag("en") == "en"


def test_fallback_chain_drops_to_base_then_english() -> None:
    assert fallback_chain("pt-BR") == ["pt-BR", "pt", "en"]
    assert fallback_chain("de-AT") == ["de-AT", "de", "en"]
    assert fallback_chain("en") == ["en"]
    assert fallback_chain("") == ["en"]
    assert fallback_chain(None) == ["en"]


def test_parse_accept_language_orders_by_quality() -> None:
    assert parse_accept_language("de-AT,de;q=0.9,en;q=0.5") == ["de-AT", "de", "en"]
    assert parse_accept_language(None) == []
    assert parse_accept_language("") == []
    # Malformed entries never fail the request; they are skipped.
    assert parse_accept_language("*, de;q=bogus, fr") == ["fr"]
    assert parse_accept_language("de;q=0") == []


def test_negotiation_prefers_first_allowed_with_base_fallback() -> None:
    assert negotiate_language(["pt-BR"], allowed=["pt-BR", "en"]) == "pt-BR"
    assert negotiate_language(["de-AT"], allowed=["de", "en"]) == "de"
    assert negotiate_language(["xx"], allowed=["de", "en"]) == "en"
    # Base tags without a registry entry never resolve (the catalog layer
    # owns tag → file fallback); English covers them per key.
    assert negotiate_language(["pt-BR"], allowed=["pt"]) == "en"
    # English is appended to custom lists, so empty preferences resolve to it.
    assert negotiate_language([], allowed=["de"]) == "en"


def test_negotiation_defers_the_english_tail() -> None:
    # A tenant default must not be shadowed by an earlier preference's
    # English fallback: ja is not allowed, so fr (the default) wins.
    assert negotiate_language(["ja", "fr"], allowed=["fr", "en"]) == "fr"
    # But an explicit English preference still resolves to English.
    assert negotiate_language(["en", "fr"], allowed=["fr", "en"]) == "en"


def test_negotiation_always_returns_an_allowed_language() -> None:
    assert negotiate_language(["fr"], allowed=["de"]) == "en"
    assert negotiate_language(["fr"], allowed=["de", "fr"]) == "fr"


def test_pseudo_locales_resolve_only_when_explicitly_allowed() -> None:
    assert negotiate_language(["en-XA"], allowed=None) == "en"
    assert negotiate_language(["en-XA"], allowed=["en-XA", "en"]) == "en-XA"


def test_allowed_defaults_to_every_real_language() -> None:
    assert allowed_languages(None) == ["en", "es", "fr", "de", "hu", "pt-BR", "zh-Hans", "ja"]
    assert "en-XA" not in allowed_languages(None)


def test_allowed_custom_list_keeps_english_for_per_key_fallback() -> None:
    assert allowed_languages(["de"]) == ["de", "en"]


def test_resolve_language_follows_the_documented_order() -> None:
    # User language wins when allowed.
    assert resolve_language(user_language="de", tenant_default="fr", accept_language="ja") == "de"
    # A disallowed user language falls through to the tenant default.
    assert (
        resolve_language(
            user_language="ja", tenant_default="fr", allowed=["fr"], accept_language="de"
        )
        == "fr"
    )
    # Then Accept-Language, then English.
    assert resolve_language(accept_language="de-DE,de;q=0.9") == "de"
    assert resolve_language() == DEFAULT_LANGUAGE
    assert resolve_language(accept_language="xx") == "en"


def test_find_language_and_support_flags() -> None:
    assert find_language("de") is not None
    assert find_language("xx") is None
    assert is_supported("de")
    assert not is_supported("en-XA")
    assert is_supported("en-XA", include_pseudo=True)
    assert not is_supported("xx", include_pseudo=True)


@pytest.mark.parametrize("code", ["en", "es", "fr", "de", "hu", "pt-BR", "zh-Hans", "ja"])
def test_supported_languages_have_unique_codes(code: str) -> None:
    assert sum(1 for entry in SUPPORTED_LANGUAGES if entry.code == code) == 1
