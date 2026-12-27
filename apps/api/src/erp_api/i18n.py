"""Request language resolution and problem+json localization (issue #254).

``Accept-Language`` in, ``Content-Language`` out. Problem responses keep
stable ``type`` codes and field names and localize ``title``, ``detail``
and per-field messages: titles always, details and field messages
whenever the error carries a stable ``code`` (``error.code.<code>``
catalog template), English source text otherwise. The OpenAPI document
and identifiers stay English.
"""

from __future__ import annotations

from typing import Annotated, Any
from uuid import UUID

from erp_core import errors
from erp_core.deps import CurrentContext, TransactionContext
from erp_core.i18n import LocalizedText, kernel_translate, template_for, translate
from erp_core.i18n.catalog import is_module_namespace
from erp_core.i18n.messageformat import MessageFormatError, analyze_message
from erp_core.i18n.metadata_labels import merge_overrides
from erp_core.i18n.registry import (
    SUPPORTED_LANGUAGES,
    allowed_languages,
    canonical_tag,
    fallback_chain,
    find_language,
    negotiate_language,
    parse_accept_language,
)
from fastapi import Depends, Request

__all__ = [
    "CallerLanguage",
    "caller_language",
    "error_template_key",
    "fetch_string_overrides",
    "fetch_tenant_language",
    "fetch_user_language",
    "localize_field_errors",
    "problem_title",
    "request_language",
    "resolve_request_language",
    "validate_tenant_languages",
    "validate_user_language",
]

#: problem+json type → catalog title key. ``type`` codes stay stable;
#: only the human-readable title localizes.
PROBLEM_TITLE_KEYS: dict[str, str] = {
    "validation_error": "problem.validation_error",
    "not_found": "problem.not_found",
    "forbidden": "problem.forbidden",
    "tenant_suspended": "problem.tenant_suspended",
    "conflict": "problem.conflict",
    "answer_gone": "problem.answer_gone",
    "unauthorized": "problem.unauthorized",
    "method_not_allowed": "problem.method_not_allowed",
    "rate_limited": "problem.rate_limited",
    "internal_error": "problem.internal_error",
    "feature_unavailable": "problem.feature_unavailable",
    "service_unavailable": "problem.service_unavailable",
    "invitations_unsafe_auth_configuration": "problem.invitations_unsafe",
    "http_error": "problem.http_error",
}


def request_language(accept_language: str | None) -> str:
    """Negotiate a language from an ``Accept-Language`` header, stateless.

    Problem handlers use this (no database available there); the result
    always has a kernel catalog, so titles never miss.
    """
    return negotiate_language(parse_accept_language(accept_language))


def problem_title(problem_type: str, language: str) -> str:
    """Localized problem title (English source text as the fallback)."""
    key = PROBLEM_TITLE_KEYS.get(problem_type)
    if key is None:
        return kernel_translate("problem.http_error", language=language, default="Request failed")
    english = kernel_translate(key, language="en", default=problem_type)
    return kernel_translate(key, language=language, default=english)


def error_template_key(code: str) -> str:
    """Catalog key for a stable error code (module codes stay namespaced).

    Kernel codes (``required``, ``forbidden``) map to ``error.code.<code>``.
    A module may raise a fully qualified key
    (``invoicing.error.currency_unknown``); the kernel only routes it when
    that namespace belongs to an installed module, so a forged code can
    never read another module's strings or a kernel key.
    """
    if "." in code:
        namespace = code.split(".", 1)[0]
        if is_module_namespace(namespace):
            return code
    return f"error.code.{code}"


def _missing_template_args(template: str | None, args: dict[str, Any]) -> bool:
    """Whether a catalog template needs an argument the caller did not pass."""
    if not template:
        return False
    try:
        required, _categories = analyze_message(template)
    except MessageFormatError:
        return False
    return bool(required - set(args))


def _format_message(
    template_key: str, *, language: str, args: dict[str, Any], fallback: str
) -> str:
    """Translate with a safe fallback: a missing arg never leaks ``{name}``."""
    if _missing_template_args(template_for(template_key, language=language), args):
        return fallback
    try:
        rendered = translate(template_key, language=language, args=args, default="")
    except MessageFormatError:
        rendered = ""
    return rendered or fallback


def localize_field_errors(
    entries: list[dict[str, str]] | None,
    *,
    language: str,
    params: dict[str, Any] | None = None,
) -> list[dict[str, str]] | None:
    """Localize per-field messages carrying a stable ``code``.

    Exception-level ``params`` (currency, base, date, ...) are merged into
    every entry so a coded field message gets the same substitution as the
    problem detail. When an argument is missing the English entry message
    stays visible instead of ``{currency}``. Module-namespaced codes resolve
    through that module's catalog, kernel codes through the kernel catalog.
    """
    if not entries:
        return entries
    localized: list[dict[str, str]] = []
    for entry in entries:
        code = entry.get("code")
        if not code:
            localized.append(dict(entry))
            continue
        template_key = error_template_key(code)
        english_template = translate(template_key, language="en", default="")
        if not english_template:
            localized.append(dict(entry))
            continue
        args = {
            **(params or {}),
            "field": entry.get("field", ""),
            **_entry_params(entry),
        }
        message = _format_message(
            template_key,
            language=language,
            args=args,
            fallback=entry.get("message", ""),
        )
        localized.append({**entry, "message": message or entry.get("message", "")})
    return localized


def _entry_params(entry: dict[str, str]) -> dict[str, Any]:
    return {key: value for key, value in entry.items() if key not in ("field", "code", "message")}


def localize_detail(exc: BaseException, *, language: str) -> str:
    """Localized detail for a coded error, else the English source text."""
    code = getattr(exc, "code", None)
    params = {
        name: value.text(language) if isinstance(value, LocalizedText) else value
        for name, value in (getattr(exc, "params", None) or {}).items()
    }
    if not code:
        return str(exc)
    template_key = error_template_key(code)
    if not translate(template_key, language="en", default=""):
        return str(exc)
    if _missing_template_args(template_for(template_key, language=language), params):
        return str(exc)
    try:
        return translate(template_key, language=language, args=params, default=str(exc))
    except MessageFormatError:
        return str(exc)


async def fetch_tenant_language(
    connection: Any, *, tenant_id: UUID
) -> tuple[str | None, list[str] | None]:
    """Tenant default language (None = no opinion) and allowed list (None = all)."""
    row = await connection.fetchrow(
        "SELECT default_language, allowed_languages FROM core.tenant WHERE id = $1",
        tenant_id,
    )
    if row is None:
        return None, None
    return (
        str(row["default_language"]) if row["default_language"] else None,
        list(row["allowed_languages"]) if row["allowed_languages"] is not None else None,
    )


async def fetch_user_language(connection: Any, *, tenant_id: UUID, user_id: UUID) -> str | None:
    """The user's profile language for this tenant, if set."""
    row = await connection.fetchrow(
        "SELECT language FROM core.tenant_member WHERE tenant_id = $1 AND user_id = $2",
        tenant_id,
        user_id,
    )
    if row is None or not row["language"]:
        return None
    return str(row["language"])


async def resolve_request_language(
    connection: Any,
    *,
    tenant_id: UUID,
    user_id: UUID | None,
    accept_language: str | None,
) -> str:
    """Full resolution order: user, tenant default, Accept-Language, en.

    An unset tenant default (None) contributes nothing, so the request
    language applies until an admin chooses — every step stays live.
    """
    default, configured = await fetch_tenant_language(connection, tenant_id=tenant_id)
    user_language: str | None = None
    if user_id is not None:
        user_language = await fetch_user_language(connection, tenant_id=tenant_id, user_id=user_id)
    allowed = allowed_languages(configured)
    preferences = [user_language or "", default or "", *parse_accept_language(accept_language)]
    return negotiate_language(preferences, allowed=allowed)


async def caller_language(request: Request, ctx: CurrentContext, tx: TransactionContext) -> str:
    """The language to answer the caller in (:func:`resolve_request_language`)."""
    try:
        user = UUID(ctx.user_id)
    except ValueError:
        user = None
    return await resolve_request_language(
        tx.connection,
        tenant_id=UUID(ctx.tenant_id),
        user_id=user,
        accept_language=request.headers.get("accept-language"),
    )


#: Dependency form of :func:`caller_language`.
CallerLanguage = Annotated[str, Depends(caller_language)]


async def fetch_string_overrides(
    connection: Any, *, tenant_id: UUID, entity_key: str, language: str
) -> dict[str, str]:
    """Tenant ``string_override`` rows relevant to one entity and language.

    Covers metadata paths under the entity (``<entity>.fields.…``) and
    catalog keys; the chain merge (requested → base) happens in
    :func:`merge_overrides`. Only ``tenant_id``'s rows are read.
    An empty ``entity_key`` returns every override (the frontend string
    merge layers tenant values over both kernel and module catalogs).
    """
    if entity_key:
        # The entity label path (``<entity>.label``) starts with the same
        # prefix, so one LIKE covers every metadata path under the entity.
        rows = await connection.fetch(
            "SELECT target, payload FROM meta.customization"
            " WHERE tenant_id = $2 AND kind = 'string_override' AND NOT is_orphaned"
            " AND target LIKE $1",
            f"{entity_key}.%",
            tenant_id,
        )
    else:
        rows = await connection.fetch(
            "SELECT target, payload FROM meta.customization"
            " WHERE tenant_id = $1 AND kind = 'string_override' AND NOT is_orphaned",
            tenant_id,
        )
    merged: list[dict[str, Any]] = []
    for row in rows:
        payload = row["payload"]
        if isinstance(payload, str):
            import json

            try:
                payload = json.loads(payload)
            except ValueError:
                continue
        if not isinstance(payload, dict):
            continue
        merged.append(
            {
                "target": str(row["target"]),
                "language": str(payload.get("language", "")),
                "value": payload.get("value"),
            }
        )
    chain = list(fallback_chain(language))
    return merge_overrides(
        [item for item in merged if item["language"] in chain], language=language
    )


def validate_user_language(tag: str, configured: list[str] | None) -> str:
    """Canonicalize and validate a profile language against the allowed set.

    Accepts regional variants whose base language is usable (``de-AT``
    for ``de``); pseudo-locales only when the tenant explicitly allows
    them. Raises ``ValidationError`` (code ``invalid``) otherwise.
    """
    canonical = canonical_tag(tag)
    if configured:
        # A tenant restriction is strict: only listed languages validate
        # (pseudo-locales validate only when explicitly listed).
        usable = {canonical_tag(code) for code in configured if code and code.strip()}
    else:
        usable = {entry.code for entry in SUPPORTED_LANGUAGES if not entry.pseudo}
    for candidate in fallback_chain(canonical):
        if candidate not in usable:
            continue
        entry = find_language(candidate)
        if entry is None:
            continue
        return canonical
    raise errors.ValidationError(
        f"Invalid language {tag!r}",
        field_errors=[{"field": "language", "code": "invalid", "message": "unsupported language"}],
        code="invalid",
    )


def validate_tenant_languages(
    default: str | None, allowed: list[str] | None
) -> tuple[str | None, list[str] | None]:
    """Canonicalize and validate tenant language settings (admin writes).

    Every entry must name a supported language; the default must itself be
    allowed (pseudo-locales are never a tenant default). Returns the
    normalized pair, raising ``ValidationError`` (code ``invalid``) on the
    first problem.
    """

    def fail(detail: str) -> errors.ValidationError:
        return errors.ValidationError(
            f"Invalid tenant language settings: {detail}",
            field_errors=[{"field": "default_language", "code": "invalid", "message": detail}],
            code="invalid",
        )

    normalized_allowed: list[str] | None = None
    if allowed is not None:
        normalized_allowed = []
        for code in allowed:
            entry = find_language(code)
            if entry is None:
                raise fail(f"unsupported language {code!r}")
            normalized_allowed.append(canonical_tag(code))
    normalized_default: str | None = None
    if default is not None:
        entry = find_language(default)
        if entry is None:
            raise fail(f"unsupported default language {default!r}")
        if entry.pseudo:
            raise fail("the tenant default language cannot be a pseudo-locale")
        normalized_default = canonical_tag(default)
    effective = allowed_languages(normalized_allowed)
    if normalized_default is not None and normalized_default not in effective:
        raise fail(f"{normalized_default!r} is not in the allowed languages")
    return normalized_default, normalized_allowed
