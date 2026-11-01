"""Safe template rendering for notifications (issue #54).

Deliberately small substitution language: ``{{ name }}`` and dotted
paths into the context mapping. No expressions, no function calls, no
attribute access, no file access — template text is tenant-editable,
so anything richer would be server-side template injection. Anything
that is not exactly ``{{ dotted.name }}`` is left literal and never
evaluated (``{{ ''.__class__ }}``, ``{% %}`` and nested braces render
as plain text).

Substituted values are truncated per value and the rendered output is
truncated to its cap, so a huge context entry cannot blow up an inbox
row or an email body.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from typing import Any, Final

__all__ = [
    "MAX_BODY_CHARS",
    "MAX_SUBJECT_CHARS",
    "MAX_VALUE_CHARS",
    "render_html",
    "render_text",
]

#: Rendered subject cap (also the email header-injection boundary: the
#: service rejects subjects containing newlines before this truncation).
MAX_SUBJECT_CHARS: Final[int] = 500
#: Rendered body cap (plain text and HTML alike).
MAX_BODY_CHARS: Final[int] = 50_000
#: Per-value cap: one context entry can never expand beyond this.
MAX_VALUE_CHARS: Final[int] = 10_000

#: Exactly ``{{ dotted.name }}`` — names start with a letter/underscore
#: so ``{{ 0 }}``, ``{{ '' }}`` and ``{{ x-y }}`` never match.
_TOKEN: Final[re.Pattern[str]] = re.compile(
    r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)\s*\}\}"
)


def _lookup(context: Mapping[str, Any], path: str) -> Any:
    """Resolve ``a.b.c`` against nested mappings; ``None`` when absent."""
    current: Any = context
    for part in path.split("."):
        if not isinstance(current, Mapping):
            return None
        current = current.get(part)
    return current


def _render(source: str, context: Mapping[str, Any], *, escape: bool) -> str:
    """Substitute tokens; unknown names become ``""`` (never an error)."""

    def _replace(match: re.Match[str]) -> str:
        value = _lookup(context, match.group(1))
        if value is None:
            return ""
        text = ("true" if value else "false") if isinstance(value, bool) else str(value)
        if len(text) > MAX_VALUE_CHARS:
            text = text[:MAX_VALUE_CHARS]
        return html.escape(text) if escape else text

    return _TOKEN.sub(_replace, source)


def render_text(source: str, context: Mapping[str, Any] | None = None) -> str:
    """Render a subject or plain-text body (values inserted verbatim)."""
    return _render(source, context or {}, escape=False)


def render_html(source: str, context: Mapping[str, Any] | None = None) -> str:
    """Render an HTML body (values HTML-escaped before insertion)."""
    return _render(source, context or {}, escape=True)
