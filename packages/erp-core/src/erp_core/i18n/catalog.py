"""Catalog loading and lookup: one ICU MessageFormat JSON per language.

The English catalog is the key authority; every other language falls
back per key through its base language to English. Kernel catalogs live
in this package (``catalogs/<lang>.json``, shipped as package data);
module catalogs live in the module directory
(``modules/<name>/src/erp_<name>/i18n/<lang>.json``) and load only when
the module's Python package is installed — an absent module's catalogs
are absent, and a module catalog can never override a kernel string
(only its own ``<module>.`` namespace is read).
"""

from __future__ import annotations

import importlib.resources
import importlib.util
import json
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from erp_core.i18n import messageformat as _messageformat
from erp_core.i18n.registry import DEFAULT_LANGUAGE, fallback_chain

__all__ = [
    "LocalizedText",
    "Message",
    "available_catalogs",
    "catalog_keys",
    "installed_module_namespaces",
    "is_module_namespace",
    "kernel_translate",
    "load_kernel_catalog",
    "load_module_catalog",
    "module_translate",
    "template_for",
    "translate",
]

_CATALOG_DIR: Final = "catalogs"

_lock = threading.Lock()
_kernel_cache: dict[str, dict[str, str]] = {}
_module_cache: dict[tuple[str, str], dict[str, str] | None] = {}
_namespace_cache: dict[str, bool] = {}


def _read_package_json(package: str, directory: str, language: str) -> dict[str, Any] | None:
    try:
        files = importlib.resources.files(package)
    except (ImportError, TypeError):
        return None
    candidate = files.joinpath(directory).joinpath(f"{language}.json")
    try:
        if not candidate.is_file():
            return None
    except OSError:
        return None
    try:
        parsed = json.loads(candidate.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _messages(document: dict[str, Any] | None) -> dict[str, str]:
    if not document:
        return {}
    return {
        key: value for key, value in document.items() if key != "_meta" and isinstance(value, str)
    }


def load_kernel_catalog(language: str) -> dict[str, str]:
    """Kernel messages for a language (no fallback; use :func:`translate`)."""
    with _lock:
        cached = _kernel_cache.get(language)
        if cached is not None:
            return cached
        document = _read_package_json("erp_core.i18n", _CATALOG_DIR, language)
        messages = _messages(document)
        _kernel_cache[language] = messages
        return messages


def catalog_keys(language: str = DEFAULT_LANGUAGE) -> set[str]:
    """Message keys of the English (authority) kernel catalog."""
    return set(load_kernel_catalog(language))


def is_module_namespace(namespace: str) -> bool:
    """Whether a key namespace belongs to an installed module package.

    The kernel never imports or names a module (§9.11): namespace
    detection is a package-presence check (``erp_<namespace>``), cached
    per process. ``core`` is the kernel, never a module namespace.
    """
    if namespace == "core":
        return False
    with _lock:
        cached = _namespace_cache.get(namespace)
        if cached is not None:
            return cached
    found = importlib.util.find_spec(f"erp_{namespace}") is not None
    with _lock:
        _namespace_cache[namespace] = found
    return found


def installed_module_namespaces() -> list[str]:
    """Module namespaces with an installed package (catalogs may exist)."""
    from importlib.metadata import entry_points

    try:
        points = entry_points(group="erp.modules")
    except Exception:
        return []
    return sorted({point.name for point in points if point.name != "core"})


def available_catalogs() -> list[str]:
    """Registry languages with a kernel catalog file on disk."""
    from erp_core.i18n.registry import SUPPORTED_LANGUAGES

    present = [entry.code for entry in SUPPORTED_LANGUAGES if load_kernel_catalog(entry.code)]
    return present or [DEFAULT_LANGUAGE]


def load_module_catalog(module: str, language: str) -> dict[str, str] | None:
    """Module messages for a language, or ``None`` when the module is absent.

    Only the module's own namespace (keys starting with ``<module>.``)
    is returned; anything else in the file is ignored so a module can
    never override kernel strings.
    """
    key = (module, language)
    with _lock:
        if key in _module_cache:
            return _module_cache[key]
        document = _read_package_json(f"erp_{module}", "i18n", language)
        if document is None:
            _module_cache[key] = None
            return None
        prefix = f"{module}."
        messages = {
            msg_key: value
            for msg_key, value in _messages(document).items()
            if msg_key.startswith(prefix)
        }
        _module_cache[key] = messages
        return messages


def kernel_translate(
    key: str,
    *,
    language: str = DEFAULT_LANGUAGE,
    args: dict[str, Any] | None = None,
    default: str | None = None,
) -> str:
    """Translate a kernel key with per-key fallback to English.

    Missing keys return ``default`` (or the key itself) instead of
    raising — the UI must never crash on a missing string; ``erp i18n
    check`` catches the gap before it ships. A pattern that fails to
    format falls back to the English pattern for the same key.
    """
    pattern: str | None = None
    for candidate in fallback_chain(language or DEFAULT_LANGUAGE):
        messages = load_kernel_catalog(candidate)
        if key in messages:
            pattern = messages[key]
            break
    if pattern is None:
        return default if default is not None else key
    try:
        return _messageformat.format_message(pattern, language, args)
    except _messageformat.MessageFormatError:
        english = load_kernel_catalog(DEFAULT_LANGUAGE).get(key)
        if english is not None and english != pattern:
            try:
                return _messageformat.format_message(english, DEFAULT_LANGUAGE, args)
            except _messageformat.MessageFormatError:
                return english
        return pattern


def module_translate(
    module: str,
    key: str,
    *,
    language: str = DEFAULT_LANGUAGE,
    args: dict[str, Any] | None = None,
    default: str | None = None,
) -> str:
    """Translate a module key; absent modules and keys fall back to ``default``."""
    for candidate in fallback_chain(language or DEFAULT_LANGUAGE):
        messages = load_module_catalog(module, candidate)
        if messages and key in messages:
            try:
                return _messageformat.format_message(messages[key], candidate, args)
            except _messageformat.MessageFormatError:
                return messages[key]
    return default if default is not None else key


def template_for(key: str, *, language: str = DEFAULT_LANGUAGE) -> str | None:
    """Raw ICU pattern for a key with the same fallback as :func:`translate`."""
    namespace, dot, _ = key.partition(".")
    if dot and is_module_namespace(namespace):
        for candidate in fallback_chain(language or DEFAULT_LANGUAGE):
            messages = load_module_catalog(namespace, candidate)
            if messages and key in messages:
                return messages[key]
        return None
    for candidate in fallback_chain(language or DEFAULT_LANGUAGE):
        messages = load_kernel_catalog(candidate)
        if key in messages:
            return messages[key]
    return None


def translate(
    key: str,
    *,
    language: str = DEFAULT_LANGUAGE,
    args: dict[str, Any] | None = None,
    default: str | None = None,
) -> str:
    """Translate any key: module namespace first, then the kernel catalog."""
    namespace, dot, _ = key.partition(".")
    if dot and is_module_namespace(namespace):
        return module_translate(namespace, key, language=language, args=args, default=default)
    return kernel_translate(key, language=language, args=args, default=default)


@dataclass(frozen=True)
class Message:
    """A catalog message with its arguments, not yet in any language."""

    key: str
    args: Mapping[str, str]

    def text(self, language: str = DEFAULT_LANGUAGE) -> str:
        """The message in ``language``."""
        return translate(self.key, language=language, args=dict(self.args))


@dataclass(frozen=True)
class LocalizedText:
    """Text whose reader, and so whose language, is known only when it is shown.

    ``messages`` are rendered one after the other. Without any, ``source``
    (English) is all there is. ``str()`` is the English text.
    """

    source: str = ""
    messages: Sequence[Message] = ()

    def text(self, language: str = DEFAULT_LANGUAGE) -> str:
        """The text in ``language``."""
        if not self.messages:
            return self.source
        return "; ".join(message.text(language) for message in self.messages)

    def __str__(self) -> str:
        return self.text()
