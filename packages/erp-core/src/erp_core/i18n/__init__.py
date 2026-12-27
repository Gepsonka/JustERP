"""Kernel i18n: language registry, catalogs, message and locale formatting.

The kernel owns language support (``ARCHITECTURE.md`` §9.11, issue
#254): the supported-language list, the ICU MessageFormat catalogs, the
Accept-Language negotiation, and CLDR-based server-side formatting.
Modules ship their own namespaced catalogs, loaded only when installed.
"""

from erp_core.i18n.catalog import (
    LocalizedText,
    Message,
    available_catalogs,
    catalog_keys,
    installed_module_namespaces,
    is_module_namespace,
    kernel_translate,
    load_kernel_catalog,
    load_module_catalog,
    module_translate,
    template_for,
    translate,
)
from erp_core.i18n.formats import (
    RenderContext,
    first_weekday,
    format_currency,
    format_date,
    format_datetime,
    format_integer,
    format_list,
    format_month,
    format_number,
    format_percent,
    format_time,
    plural_category,
    supported_locale,
    text_direction,
)
from erp_core.i18n.messageformat import MessageFormatError, format_message
from erp_core.i18n.registry import (
    DEFAULT_LANGUAGE,
    SUPPORTED_LANGUAGES,
    Language,
    allowed_languages,
    canonical_tag,
    fallback_chain,
    find_language,
    is_supported,
    negotiate_language,
    parse_accept_language,
    resolve_language,
)

__all__ = [
    "DEFAULT_LANGUAGE",
    "SUPPORTED_LANGUAGES",
    "Language",
    "LocalizedText",
    "Message",
    "MessageFormatError",
    "RenderContext",
    "allowed_languages",
    "available_catalogs",
    "canonical_tag",
    "catalog_keys",
    "fallback_chain",
    "find_language",
    "first_weekday",
    "format_currency",
    "format_date",
    "format_datetime",
    "format_integer",
    "format_list",
    "format_message",
    "format_month",
    "format_number",
    "format_percent",
    "format_time",
    "installed_module_namespaces",
    "is_module_namespace",
    "is_supported",
    "kernel_translate",
    "load_kernel_catalog",
    "load_module_catalog",
    "module_translate",
    "negotiate_language",
    "parse_accept_language",
    "plural_category",
    "resolve_language",
    "supported_locale",
    "template_for",
    "text_direction",
    "translate",
]
