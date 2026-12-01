"""Language registry: the kernel's supported-language list (issue #254).

The kernel owns the language list (``ARCHITECTURE.md`` §9.11): every
module builds on it, and adding a language later is a catalog drop-in
(files plus one registry entry) with no code change. Wave 1 ships
English (source), Spanish, French, German, Hungarian (beta,
machine-assisted first draft pending native review), Portuguese (Brazil),
Chinese (Simplified) and Japanese, plus two pseudo-locales for tests
(``en-XA`` accented/expanded, ``ar-XB`` pseudo right-to-left).

Resolution order: the user's ``language`` (profile, issue #215), then
the tenant default language, then the request's ``Accept-Language``,
then ``en``. Regional variants fall back to the base language
(``pt-BR`` to ``pt`` to ``en``). Plural rules and default formats come
from CLDR at runtime (Babel on the server, ``Intl`` on the web); the
registry records code, endonym, direction and maturity only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

__all__ = [
    "DEFAULT_LANGUAGE",
    "SUPPORTED_LANGUAGES",
    "Language",
    "allowed_languages",
    "canonical_tag",
    "fallback_chain",
    "find_language",
    "is_supported",
    "negotiate_language",
    "parse_accept_language",
    "resolve_language",
]

#: The source language. Every catalog falls back here per key, and the
#: ``en`` catalog is the key authority ``erp i18n check`` enforces.
DEFAULT_LANGUAGE: Final = "en"


@dataclass(frozen=True)
class Language:
    """One supported language: code, endonym, direction, maturity."""

    code: str
    #: Name in its own language (shown in the switcher).
    name: str
    #: English name (shown next to the endonym in admin lists).
    english_name: str
    #: ``ltr`` or ``rtl``. Arabic ships in wave 2, but RTL layout support
    #: (logical CSS properties, ``dir`` on the document) is built now and
    #: proven by the ``ar-XB`` pseudo-locale.
    direction: str
    #: An incomplete catalog falls back per key to its base language then
    #: English, and the UI marks it beta.
    beta: bool = False
    #: Test-only locales. Never offered by default; selectable when a
    #: tenant explicitly allows them (e2e) or in dev builds.
    pseudo: bool = False


#: Wave-1 languages plus the two pseudo-locales. Adding a language is
#: one entry here plus ``catalogs/<code>.json`` — no other code change.
SUPPORTED_LANGUAGES: Final[tuple[Language, ...]] = (
    Language(code="en", name="English", english_name="English", direction="ltr"),
    Language(code="es", name="español", english_name="Spanish", direction="ltr"),
    Language(code="fr", name="français", english_name="French", direction="ltr"),
    Language(code="de", name="Deutsch", english_name="German", direction="ltr"),
    Language(
        code="hu",
        name="magyar",
        english_name="Hungarian",
        direction="ltr",
        beta=True,
    ),
    Language(
        code="pt-BR", name="Português (Brasil)", english_name="Portuguese (Brazil)", direction="ltr"
    ),
    Language(code="zh-Hans", name="简体中文", english_name="Chinese (Simplified)", direction="ltr"),
    Language(code="ja", name="日本語", english_name="Japanese", direction="ltr"),
    Language(
        code="en-XA",
        name="Ėƞɠlïšĥ (pšèûďö)",
        english_name="Pseudo (accented, expanded)",
        direction="ltr",
        pseudo=True,
    ),
    Language(
        code="ar-XB",
        name="\u202eⴷⵄ𐌀ⵔⴷⵄ (pšèûďö RTL)",  # noqa: RUF001 the RTL pseudo-locale name is deliberately non-Latin
        english_name="Pseudo (right-to-left)",
        direction="rtl",
        pseudo=True,
    ),
)

_BY_CODE: Final[dict[str, Language]] = {entry.code: entry for entry in SUPPORTED_LANGUAGES}


def find_language(code: str | None) -> Language | None:
    """Return the registry entry for a tag, or ``None`` when unknown."""
    if not code:
        return None
    return _BY_CODE.get(canonical_tag(code))


def is_supported(code: str | None, *, include_pseudo: bool = False) -> bool:
    """Whether a tag names a supported language."""
    entry = find_language(code)
    if entry is None:
        return False
    return include_pseudo or not entry.pseudo


def canonical_tag(tag: str) -> str:
    """Canonicalize a BCP-47 tag (``pt-br`` → ``pt-BR``, ``zh_hans`` → ``zh-Hans``).

    Only the shapes the registry uses are normalized: a two/three-letter
    language subtag (lowercase), an optional four-letter script subtag
    (titlecase) and an optional two-letter region subtag (uppercase).
    Anything else passes through unchanged so validation can reject it.
    """
    cleaned = tag.strip().replace("_", "-")
    parts = cleaned.split("-")
    if not parts or not parts[0]:
        return cleaned
    out = [parts[0].lower()]
    for part in parts[1:]:
        if len(part) == 4 and part.isalpha():
            out.append(part.title())
        elif len(part) == 2 and part.isalpha():
            out.append(part.upper())
        else:
            out.append(part)
    return "-".join(out)


def fallback_chain(tag: str | None) -> list[str]:
    """Fallback chain for a requested tag: full tag, base language, English.

    ``pt-BR`` → ``["pt-BR", "pt", "en"]``; ``de-AT`` → ``["de-AT", "de",
    "en"]``. Unknown and empty tags collapse to ``["en"]`` so callers
    always have a usable language.
    """
    if not tag:
        return [DEFAULT_LANGUAGE]
    canonical = canonical_tag(tag)
    chain = [canonical]
    if "-" in canonical:
        base = canonical.split("-")[0]
        if base and base not in chain:
            chain.append(base)
    if DEFAULT_LANGUAGE not in chain:
        chain.append(DEFAULT_LANGUAGE)
    return chain


def parse_accept_language(header: str | None) -> list[str]:
    """Parse an ``Accept-Language`` header into canonical tags by quality.

    Invalid entries (empty, bad quality values, ``*``) are skipped, never
    fatal: a malformed header falls back to English like a missing one.
    """
    if not header:
        return []
    scored: list[tuple[float, int, str]] = []
    for index, item in enumerate(header.split(",")):
        piece = item.strip()
        if not piece or piece == "*":
            continue
        tag, _, params = piece.partition(";")
        tag = tag.strip()
        if not tag:
            continue
        quality = 1.0
        for param in params.split(";"):
            name, _, value = param.strip().partition("=")
            if name.strip().lower() == "q":
                try:
                    quality = float(value)
                except ValueError:
                    quality = 0.0
                break
        if quality <= 0.0:
            continue
        scored.append((quality, index, canonical_tag(tag)))
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    return [tag for _, _, tag in scored]


def allowed_languages(configured: list[str] | tuple[str, ...] | None) -> list[str]:
    """Effective allowed list: the tenant's list, or every real language.

    A tenant admin may restrict the allowed languages; unrestricted
    tenants (``None`` or empty) allow every non-pseudo language. Unknown
    codes are dropped (tenant write paths reject them), and the source
    language is always usable as the per-key fallback, so it is appended
    when a custom list omits it.
    """
    if not configured:
        return [entry.code for entry in SUPPORTED_LANGUAGES if not entry.pseudo]
    canonical = [canonical_tag(code) for code in configured if code and code.strip()]
    known = [code for code in canonical if find_language(code) is not None]
    if DEFAULT_LANGUAGE not in known:
        known.append(DEFAULT_LANGUAGE)
    return known or [DEFAULT_LANGUAGE]


def negotiate_language(
    preferences: list[str] | tuple[str, ...] | None,
    *,
    allowed: list[str] | tuple[str, ...] | None = None,
) -> str:
    """Pick the first preferred language whose fallback chain is allowed.

    The English tail of every chain resolves only after every preference
    was tried, so a tenant default is never shadowed by an earlier
    preference's English fallback. The result is always a supported
    language inside ``allowed`` — when nothing matches, English (or the
    first usable allowed entry) wins. Pseudo-locales resolve only when
    the tenant explicitly allows them.
    """
    allowed_list = allowed_languages(list(allowed) if allowed is not None else None)
    configured = {canonical_tag(code) for code in (allowed or []) if code and code.strip()}

    def usable(candidate: str) -> bool:
        if candidate not in allowed_list:
            return False
        entry = find_language(candidate)
        if entry is None:
            return False
        return not entry.pseudo or candidate in configured

    cleaned = [canonical_tag(p) for p in preferences or [] if p and str(p).strip()]
    for preference in cleaned:
        for candidate in fallback_chain(preference):
            # Deferred tails: an English fallback appended to another
            # language must not shadow a later preference — but an
            # explicitly preferred English still wins immediately.
            if candidate == DEFAULT_LANGUAGE and preference != DEFAULT_LANGUAGE:
                continue
            if usable(candidate):
                return candidate
    if usable(DEFAULT_LANGUAGE):
        return DEFAULT_LANGUAGE
    for candidate in allowed_list:
        if usable(candidate):
            return candidate
    return DEFAULT_LANGUAGE


def resolve_language(
    *,
    user_language: str | None = None,
    tenant_default: str | None = None,
    allowed: list[str] | tuple[str, ...] | None = None,
    accept_language: str | None = None,
) -> str:
    """Resolve the render language (issue #254 §1).

    Order: the user's ``language``, the tenant default language, the
    request's ``Accept-Language``, then ``en`` — each step restricted to
    the tenant's allowed set with base-language fallback.
    """
    return negotiate_language(
        [user_language or "", tenant_default or "", *parse_accept_language(accept_language)],
        allowed=allowed,
    )
