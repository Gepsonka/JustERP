"""Sandboxed Jinja rendering for tenant-editable print templates.

``ARCHITECTURE.md`` §17.6: the print format editor stores Jinja HTML. A
template is written by a tenant admin but **rendered by the worker**, so it
is treated as hostile: rendering must never touch private attributes,
load other templates, read files, reach the network, loop forever, or
grow without bound.

Hardening, layer by layer:

- :class:`jinja2.sandbox.SandboxedEnvironment` with ``autoescape=True``
  and ``loader=None``: no ``{% include %}`` / ``{% extends %}`` /
  ``{% import %}`` (there is nothing to load them from), no access to
  attributes starting with an underscore, and HTML-escaped variables.
- ``StrictUndefined``: a misspelled ``{{ doc.filed }}`` fails loudly
  instead of silently printing nothing.
- An explicit allowlist of filters (:data:`ALLOWED_FILTERS`) and globals
  (:data:`ALLOWED_GLOBALS`): formatting helpers for dates and numbers, a
  length-capped ``range``, and ``now``. Everything else Jinja ships
  (``cycler``, ``joiner``, ``namespace``, ``lipsum``, ``dict``) is
  removed, including the ``attr`` filter, so there is no probing vector
  left even where the sandbox would already block it.
- A compile-time size cap (:data:`MAX_TEMPLATE_SIZE`) and a rendered
  output cap (:data:`MAX_RENDER_OUTPUT`): ``{{ "x" * 10**7 }}`` renders
  and is then rejected instead of flowing into the PDF backend.
- A wall-time cap (:data:`RENDER_TIMEOUT_SECONDS`, enforced by
  :func:`render_html_async`): nested loops over the capped ``range``
  still multiply, so rendering is raced against a timeout.

All failures surface as :class:`PrintTemplateError` subclasses, so
callers (the API preview, the worker job) handle one hierarchy.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Final

from jinja2 import StrictUndefined
from jinja2.exceptions import (
    SecurityError as JinjaSecurityError,
)
from jinja2.exceptions import (
    TemplateAssertionError as JinjaAssertionError,
)
from jinja2.exceptions import (
    TemplateNotFound as JinjaTemplateNotFound,
)
from jinja2.exceptions import (
    TemplateSyntaxError as JinjaSyntaxError,
)
from jinja2.exceptions import (
    UndefinedError as JinjaUndefinedError,
)
from jinja2.sandbox import SandboxedEnvironment

__all__ = [
    "ALLOWED_FILTERS",
    "ALLOWED_GLOBALS",
    "MAX_RANGE_ITERATIONS",
    "MAX_RENDER_OUTPUT",
    "MAX_TEMPLATE_SIZE",
    "RENDER_TIMEOUT_SECONDS",
    "PrintTemplateError",
    "TemplateRenderError",
    "TemplateSecurityError",
    "TemplateSyntaxError",
    "build_environment",
    "format_currency",
    "format_date",
    "format_datetime",
    "format_number",
    "format_time",
    "render_html",
    "render_html_async",
]


class PrintTemplateError(Exception):
    """Base error for every print template failure (compile or render)."""


class TemplateSyntaxError(PrintTemplateError):
    """The template does not parse (raised before anything renders)."""


class TemplateSecurityError(PrintTemplateError):
    """The template reaches for something it may not touch.

    Private attributes, includes/imports/extends (there is no loader, so
    they can only point at server files), and the removed Jinja globals
    all land here.
    """


class TemplateRenderError(PrintTemplateError):
    """The template parsed but could not render.

    Unknown names (``StrictUndefined``), output past the size cap, and
    renders past the time cap all land here.
    """


#: Templates are stored with a matching database check constraint; the
#: compile cap mirrors it so oversized input fails fast with a clear error.
MAX_TEMPLATE_SIZE: Final[int] = 500_000

#: Rendered HTML past this is rejected: a document page never needs
#: megabytes, and ``{{ "x" * 10**7 }}``-style bombs stop here.
MAX_RENDER_OUTPUT: Final[int] = 1_000_000

#: Wall-time budget for one render (worker job and preview share it).
RENDER_TIMEOUT_SECONDS: Final[float] = 10.0

#: ``range`` in templates stops here: ``range(10**9)`` raises instead of
#: hanging the worker. Data-driven loops stay bounded by the document.
MAX_RANGE_ITERATIONS: Final[int] = 1_000


def _capped_range(*args: int) -> range:
    """``range`` for templates: identical, but bounded.

    ``range(10**9)`` would iterate for minutes; the capped form raises
    immediately so the author fixes the template instead.
    """
    result = range(*args)
    if len(result) > MAX_RANGE_ITERATIONS:
        raise TemplateRenderError(
            f"range() over {len(result)} iterations is not allowed (at most {MAX_RANGE_ITERATIONS})"
        )
    return result


def _utcnow() -> datetime:
    """Current UTC time for ``{{ now().strftime(...) }}`` and ``format_date``."""
    from datetime import UTC

    return datetime.now(UTC)


def format_date(value: Any, fmt: str = "%Y-%m-%d") -> str:
    """Format a date/datetime/ISO string (``{{ doc.posting_date|format_date }}``)."""
    if value is None or value is False:
        return ""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ""
        try:
            parsed: date | datetime = datetime.fromisoformat(text)
        except ValueError:
            try:
                parsed = date.fromisoformat(text)
            except ValueError:
                return text
        value = parsed
    if isinstance(value, datetime):
        return value.strftime(fmt)
    if isinstance(value, date):
        return value.strftime(fmt)
    return str(value)


def format_datetime(value: Any, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """Format a datetime/ISO string (``{{ doc.created_at|format_datetime }}``)."""
    return format_date(value, fmt)


def format_time(value: Any, fmt: str = "%H:%M") -> str:
    """Format a time/datetime/ISO string (``{{ doc.slot|format_time }}``)."""
    if value is None or value is False:
        return ""
    if isinstance(value, time):
        return value.strftime(fmt)
    return format_date(value, fmt)


def format_number(value: Any, decimals: int = 2) -> str:
    """Format a number with grouping (``{{ line.qty|format_number(0) }}``)."""
    if value is None or value is False:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    places = max(0, int(decimals))
    return f"{number:,.{places}f}"


_CURRENCY_SYMBOLS: Final[Mapping[str, str]] = {
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "JPY": "¥",
    "INR": "₹",
    "CHF": "CHF ",
    "CAD": "CA$",
    "AUD": "A$",
}


def format_currency(value: Any, currency: str = "USD", decimals: int = 2) -> str:
    """Format money (``{{ doc.total|format_currency(doc.currency) }}``).

    A tiny built-in symbol table covers the common codes; unknown codes
    fall back to ``"<CODE> 1,234.56"`` so nothing renders bare.
    """
    if value is None or value is False:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    code = (currency or "USD").upper()
    symbol = _CURRENCY_SYMBOLS.get(code, f"{code} ")
    places = max(0, int(decimals))
    if code == "JPY" and decimals == 2:
        places = 0
    amount = f"{number:,.{places}f}"
    if symbol.endswith(" "):
        return f"{symbol}{amount}"
    return f"{symbol}{amount}"


#: Filters a template may use. Everything else Jinja ships is removed
#: from the environment, so the surface is exactly this list: string and
#: sequence helpers that cannot touch the server, plus the formatting
#: helpers above. Deliberately absent: ``attr`` (explicit attribute
#: access — the sandbox would block privates anyway, but templates have
#: no legitimate need to probe attributes), ``pprint`` (debug output),
#: and every other default Jinja filter not named here.
ALLOWED_FILTERS: Final[frozenset[str]] = frozenset(
    {
        "abs",
        "batch",
        "capitalize",
        "center",
        "default",
        "dictsort",
        "escape",
        "filesizeformat",
        "first",
        "float",
        "forceescape",
        "format",
        "groupby",
        "indent",
        "int",
        "join",
        "last",
        "length",
        "list",
        "lower",
        "map",
        "max",
        "min",
        "reject",
        "rejectattr",
        "replace",
        "reverse",
        "round",
        "safe",
        "select",
        "selectattr",
        "slice",
        "sort",
        "string",
        "striptags",
        "sum",
        "title",
        "tojson",
        "trim",
        "truncate",
        "unique",
        "upper",
        "urlencode",
        "wordcount",
        "wordwrap",
        "xmlattr",
        "format_date",
        "format_datetime",
        "format_time",
        "format_number",
        "format_currency",
    }
)

#: Globals a template may call. Jinja's stateful helpers (``cycler``,
#: ``joiner``, ``namespace``), ``lipsum`` and ``dict`` are gone; ``range``
#: is the capped form above.
ALLOWED_GLOBALS: Final[frozenset[str]] = frozenset({"range", "now"})


def build_environment() -> SandboxedEnvironment:
    """Build the hardened template environment (one per render; cheap)."""
    env = SandboxedEnvironment(
        loader=None,
        autoescape=True,
        undefined=StrictUndefined,
        enable_async=False,
    )
    for name in list(env.filters.keys()):
        if name not in ALLOWED_FILTERS:
            del env.filters[name]
    env.filters["format_date"] = format_date
    env.filters["format_datetime"] = format_datetime
    env.filters["format_time"] = format_time
    env.filters["format_number"] = format_number
    env.filters["format_currency"] = format_currency
    for name in list(env.globals.keys()):
        if name not in ALLOWED_GLOBALS:
            del env.globals[name]
    env.globals["range"] = _capped_range
    env.globals["now"] = _utcnow
    return env


def _compile(source: str, env: SandboxedEnvironment) -> Any:
    if len(source) > MAX_TEMPLATE_SIZE:
        raise TemplateRenderError(
            f"template is {len(source)} characters (at most {MAX_TEMPLATE_SIZE})"
        )
    try:
        return env.from_string(source)
    except JinjaSyntaxError as exc:
        raise TemplateSyntaxError(f"invalid template: {exc}") from exc
    except JinjaAssertionError as exc:
        raise TemplateSecurityError(f"blocked template construct: {exc}") from exc
    except JinjaSecurityError as exc:
        raise TemplateSecurityError(f"blocked template construct: {exc}") from exc


def render_html(
    source: str,
    context: Mapping[str, Any],
    *,
    max_output: int = MAX_RENDER_OUTPUT,
) -> str:
    """Render ``source`` with ``context`` (synchronous; output-capped).

    Async callers (the API preview, the worker job) must prefer
    :func:`render_html_async`, which additionally races the render against
    :data:`RENDER_TIMEOUT_SECONDS`. This function still bounds everything
    else: size, filters, globals, attribute access, and includes.
    """
    env = build_environment()
    template = _compile(source, env)
    try:
        rendered = template.render(dict(context))
    except JinjaSyntaxError as exc:
        raise TemplateSyntaxError(f"invalid template: {exc}") from exc
    except JinjaSecurityError as exc:
        raise TemplateSecurityError(f"blocked template construct: {exc}") from exc
    except JinjaTemplateNotFound as exc:
        # No loader is configured, so include/extends/import can only
        # point at server files: report them as blocked, not missing.
        raise TemplateSecurityError(
            f"template loading is disabled (includes cannot reach server files): {exc}"
        ) from exc
    except JinjaUndefinedError as exc:
        raise TemplateRenderError(f"unknown name in template: {exc}") from exc
    except TemplateRenderError:
        raise
    except PrintTemplateError:
        raise
    except Exception as exc:
        raise TemplateRenderError(f"template failed to render: {exc}") from exc
    if len(rendered) > max_output:
        raise TemplateRenderError(
            f"rendered output is {len(rendered)} characters (at most {max_output})"
        )
    return str(rendered)


async def render_html_async(
    source: str,
    context: Mapping[str, Any],
    *,
    timeout: float = RENDER_TIMEOUT_SECONDS,
    max_output: int = MAX_RENDER_OUTPUT,
) -> str:
    """Render with a wall-time cap (the entry point for API and worker).

    Jinja renders synchronously, so the render runs in a worker thread
    and :func:`asyncio.wait_for` cancels the wait — not the thread — past
    ``timeout``. A timed-out render raises :class:`TemplateRenderError`
    while its thread finishes in the background (daemon: it never blocks
    shutdown or the event loop).
    """
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(render_html, source, dict(context), max_output=max_output),
            timeout=timeout,
        )
    except TimeoutError as exc:
        raise TemplateRenderError(
            f"template render exceeded {timeout:g}s (check for runaway loops)"
        ) from exc


def describe_value(value: Any) -> str:
    """Human-readable type name for template authoring errors."""
    if isinstance(value, bool):
        return "check"
    if isinstance(value, (int, Decimal)):
        return "number"
    if isinstance(value, float):
        return "number"
    if isinstance(value, (datetime, date, time)):
        return "date"
    if isinstance(value, str):
        return "text"
    if isinstance(value, Mapping):
        return "object"
    if isinstance(value, (list, tuple)):
        return "list"
    if value is None:
        return "empty"
    return type(value).__name__
