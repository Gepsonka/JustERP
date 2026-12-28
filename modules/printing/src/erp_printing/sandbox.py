"""Sandboxed Jinja rendering for tenant-editable print templates.

``ARCHITECTURE.md`` §17.6: the print format editor stores Jinja HTML. A
template is written by a tenant admin but **rendered by the worker**, so it
is treated as hostile: rendering must never touch private attributes,
load other templates, read files, reach the network, loop forever, or
grow without bound.

Two layers, both mandatory:

1. **A killable child process** (:func:`render_parts_async`,
   :func:`validate_templates_async`). Every compile and render runs in
   ``_render_child.py`` through :mod:`erp_core.child_process`: with a time
   and a memory limit, killed as a group when it passes one or when the
   caller is cancelled, and without files, network, environment, engine or
   settings. A killed or crashed render surfaces as
   :class:`TemplateStoppedError` and leaves no process or thread behind.
2. **In-process guards** inside the child (defence in depth), in
   :class:`_HardenedEnvironment`: constant folding disabled
   (``optimized=False`` — ``9**(9**9)`` must not evaluate at compile
   time), ``**``/``*``/``%`` intercepted *before* allocating
   (exponent/result caps, sequence-length caps, printf width caps),
   ``str.format``/``format_map`` refused, width-capped string padding
   methods, and width-capped ``format``/``indent`` filters — plus the
   pre-existing allowlists, ``StrictUndefined``, autoescape, capped
   ``range``, and the output cap.

All failures surface as :class:`PrintTemplateError` subclasses, so
callers (the API preview, the worker job) handle one hierarchy.

``sandbox.py`` itself must stay free of relative imports and of the
printing/engine stack: the render child loads this file without its package.
The only ``erp_*`` imports are ``erp_core.child_process`` (standard library
only) and the pure ``erp_core.i18n.formats`` CLDR helper (Babel, no
database/engine), so print output uses the same money/date rules as the UI
instead of a second copy.
"""

from __future__ import annotations

import asyncio
import functools
import json
import re
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final
from uuid import UUID
from zoneinfo import ZoneInfo

from babel import Locale, UnknownLocaleError
from babel.numbers import get_currency_precision
from erp_core.child_process import (
    ChildCaller,
    ChildError,
    ChildLimits,
    ChildOutOfMemoryError,
    ChildTooSlowError,
    live_children,
    run_child,
)
from erp_core.i18n.formats import decimal_places
from erp_core.i18n.formats import (
    format_currency as _kernel_currency,
)
from erp_core.i18n.formats import (
    format_date as _kernel_date,
)
from erp_core.i18n.formats import (
    format_datetime as _kernel_datetime,
)
from erp_core.i18n.formats import (
    format_number as _kernel_number,
)
from erp_core.i18n.formats import (
    format_time as _kernel_time,
)
from jinja2 import StrictUndefined, Undefined, nodes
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
from jinja2.filters import make_attrgetter
from jinja2.runtime import Context
from jinja2.sandbox import SandboxedEnvironment

__all__ = [
    "ALLOWED_FILTERS",
    "ALLOWED_GLOBALS",
    "MAX_RANGE_ITERATIONS",
    "MAX_RENDER_OUTPUT",
    "RENDER_TIMEOUT_SECONDS",
    "PrintTemplateError",
    "TemplateRenderError",
    "TemplateSecurityError",
    "TemplateStoppedError",
    "TemplateSyntaxError",
    "barcode_svg",
    "build_environment",
    "format_currency",
    "format_date",
    "format_datetime",
    "format_number",
    "format_time",
    "qrcode_svg",
    "render_html",
    "render_html_async",
    "render_parts_async",
    "validate_templates",
    "validate_templates_async",
]


class PrintTemplateError(Exception):
    """Base error for every print template failure (compile or render)."""


class TemplateSyntaxError(PrintTemplateError):
    """The template does not parse (raised before anything renders)."""


class TemplateSecurityError(PrintTemplateError):
    """The template reaches for something it may not touch.

    Private attributes, includes/imports/extends (there is no loader, so
    they can only point at server files), ``str.format``/``format_map``,
    and the removed Jinja globals all land here.
    """


class TemplateRenderError(PrintTemplateError):
    """The template parsed but could not render.

    Unknown names (``StrictUndefined``), capped operators, output past
    the size cap, and renders past the time/CPU/memory budget all land
    here. Killed renders name the budget, never leak a process.
    """


class TemplateStoppedError(TemplateRenderError):
    """The render was killed at a limit, or its process crashed (``cause``)."""

    def __init__(self, message: str, cause: ChildError) -> None:
        super().__init__(message)
        self.cause = cause


#: Templates are stored with a matching database check constraint; the
#: compile cap mirrors it so oversized input fails fast with a clear error.
MAX_TEMPLATE_SIZE: Final[int] = 500_000

#: Rendered HTML past this is rejected: a document page never needs
#: megabytes, and ``{{ "x" * 10**7 }}``-style bombs stop here.
MAX_RENDER_OUTPUT: Final[int] = 1_000_000

#: Wall-time budget for one render (worker job and preview share it).
#: The child process group is killed past this; nothing keeps running.
RENDER_TIMEOUT_SECONDS: Final[float] = 10.0

#: ``range`` in templates stops here: ``range(10**9)`` raises instead of
#: hanging the worker. Data-driven loops stay bounded by the document.
MAX_RANGE_ITERATIONS: Final[int] = 1_000

#: ``**`` with an exponent magnitude past this is a bomb, not maths:
#: legitimate print templates never raise to such powers.
_MAX_POWER_EXPONENT: Final[int] = 30

#: ``**`` refuses a base past a million bits (~300 K decimal digits)
#: before multiplying: the inputs stay bounded by the pinned snapshot.
_MAX_POWER_BASE_BITS: Final[int] = 1_000_000

#: ``**`` results past four million bits (~500 KiB) are rejected: they
#: could never fit the output cap anyway.
_MAX_POWER_RESULT_BITS: Final[int] = 4_000_000

#: Printf-style widths/precisions (``%``, ``format`` filter) past this
#: raise before allocating: ``'%0300000000d' % 1`` never builds its 3 GB.
_MAX_PRINTF_WIDTH: Final[int] = 10_000

#: String padding widths (``center``/``ljust``/``rjust``/``zfill``) past
#: this raise: letterhead layouts pad tens of columns, not billions.
_MAX_PAD_WIDTH: Final[int] = 10_000

#: ``indent`` filter widths past this raise; the total is additionally
#: pre-checked against the output cap so many-line bodies stay bounded.
_MAX_INDENT_WIDTH: Final[int] = 1_000

#: ``expandtabs`` tab stops past this raise; the total is additionally
#: pre-checked against the output cap.
_MAX_TABSIZE: Final[int] = 1_000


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


def _in_zone(value: date | datetime, time_zone: str) -> date | datetime:
    """A point in time on the clock of ``time_zone``; a day stays that day."""
    if isinstance(value, datetime) and value.tzinfo is not None:
        try:
            return value.astimezone(ZoneInfo(time_zone))
        except OverflowError:  # The end of the year 9999, "never" for some systems.
            return value
    return value


def _as_date(value: Any, time_zone: str) -> date | datetime | None:
    if isinstance(value, (datetime, date)):
        return _in_zone(value, time_zone)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return _in_zone(datetime.fromisoformat(text), time_zone)
        except ValueError:
            try:
                return date.fromisoformat(text)
            except ValueError:
                return None
    return None


def format_date(
    value: Any, fmt: str | None = None, *, locale: str | None = None, time_zone: str = "UTC"
) -> str:
    """Format a date/datetime/ISO string (``{{ doc.posting_date|format_date }}``).

    Without a document ``locale`` this keeps the historical ISO default and
    any explicit strftime pattern. With a locale, no pattern means CLDR's
    medium date style; an explicit pattern still wins.
    """
    if value is None or value is False:
        return ""
    if locale is None:
        parsed = _as_date(value, time_zone)
        if parsed is None:
            return str(value)
        return parsed.strftime(fmt or "%Y-%m-%d")
    if fmt is not None:
        parsed = _as_date(value, time_zone)
        return str(value) if parsed is None else parsed.strftime(fmt)
    try:
        return _kernel_date(value, locale=locale, time_zone=time_zone)
    except (TypeError, ValueError, OverflowError):
        return str(value)


def format_datetime(
    value: Any, fmt: str | None = None, *, locale: str | None = None, time_zone: str = "UTC"
) -> str:
    """Format a datetime/ISO string (``{{ doc.created_at|format_datetime }}``)."""
    if value is None or value is False:
        return ""
    if locale is None:
        parsed = _as_date(value, time_zone)
        if parsed is None:
            return str(value)
        return parsed.strftime(fmt or "%Y-%m-%d %H:%M")
    if fmt is not None:
        parsed = _as_date(value, time_zone)
        return str(value) if parsed is None else parsed.strftime(fmt)
    try:
        return _kernel_datetime(value, locale=locale, time_zone=time_zone)
    except (TypeError, ValueError, OverflowError):
        return str(value)


def format_time(
    value: Any, fmt: str | None = None, *, locale: str | None = None, time_zone: str = "UTC"
) -> str:
    """Format a time/datetime/ISO string (``{{ doc.slot|format_time }}``)."""
    if value is None or value is False:
        return ""
    if locale is None or fmt is not None:
        if isinstance(value, time):
            return value.strftime(fmt or "%H:%M")
        parsed = _as_date(value, time_zone)
        if parsed is None:
            return str(value)
        return parsed.strftime(fmt or "%H:%M")
    try:
        return _kernel_time(value, locale=locale, time_zone=time_zone)
    except (TypeError, ValueError, OverflowError):
        return str(value)


def _as_number(value: Any) -> Decimal | float:
    """A stored number (text) exactly as it is; a calculated one stays a float."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, str):
        try:
            return Decimal(value)
        except InvalidOperation:
            raise ValueError(f"{value!r} is no number") from None
    return float(value)


def format_number(value: Any, decimals: int | None = 2, *, locale: str | None = None) -> str:
    """Format a number with grouping (``{{ line.qty|format_number(0) }}``).

    ``none`` for ``decimals`` shows every digit the number has, and no more.
    """
    if value is None or value is False:
        return ""
    try:
        number = _as_number(value)
        places = decimal_places(number) if decimals is None else max(0, int(decimals))
    except (TypeError, ValueError):
        return str(value)
    if locale is None:
        return f"{number:,.{places}f}"
    try:
        return _kernel_number(value, locale=locale, decimals=places)
    except (TypeError, ValueError):
        return str(value)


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


def format_currency(
    value: Any, currency: str = "USD", decimals: int | None = None, *, locale: str | None = None
) -> str:
    """Format money (``{{ doc.total|format_currency(doc.currency) }}``).

    With a document locale the kernel CLDR rule decides (HUF keeps fillér
    when stored, whole forint without them; EUR two places; JPY none).
    Without a locale the tiny built-in symbol table keeps the old output.
    A stored amount is never rounded: one with more digits than its currency
    usually has, such as a unit price, shows them all.
    """
    if value is None or value is False:
        return ""
    try:
        number = _as_number(value)
    except (TypeError, ValueError):
        return str(value)
    code = (currency or "USD").upper()
    exact = isinstance(number, Decimal)
    if locale is not None:
        try:
            return _kernel_currency(value, code, locale=locale, exact=exact)
        except (TypeError, ValueError, OverflowError):
            return str(value)
    if decimals is not None:
        places = max(0, int(decimals))
    else:
        places = get_currency_precision(code)
        if exact:
            places = max(places, decimal_places(number))
    return f"{_CURRENCY_SYMBOLS.get(code, f'{code} ')}{number:,.{places}f}"


def minus(value: Any, other: Any) -> Any:
    """An amount less another, exactly (``{{ doc.subtotal|minus(doc.discount_total) }}``).

    Nothing where one of them is missing or no number.
    """
    try:
        return Decimal(str(value)) - Decimal(str(other))
    except InvalidOperation:
        return None


def country_name(value: Any, *, locale: str | None = None) -> str:
    """The name of a country code (``{{ doc.company_country|country_name }}``).

    What is no known code is printed as it is: the field may hold a name.
    """
    text = "" if value is None or value is False else str(value).strip()
    code = text.upper()
    if len(code) != 2 or not code.isalpha():
        return text
    try:
        names = Locale.parse(locale or "en", sep="-" if "-" in (locale or "") else "_")
    except (UnknownLocaleError, ValueError):
        names = Locale("en")
    return str(names.territories.get(code, text))


#: Longest value a barcode/QR filter encodes, in UTF-8 bytes (output
#: stays bounded; the bound applies to the encoded length, not the
#: character count, so multi-byte values cannot smuggle larger payloads).
_MAX_CODE_INPUT: Final[int] = 200

#: QR error-correction levels the ``qrcode`` filter accepts (exact set).
_QR_ERROR_LEVELS: Final[frozenset[str]] = frozenset({"L", "M", "Q", "H"})

#: Quiet-zone widths in modules (QR Model 2 spec: 4; Code 128: 10).
_QR_QUIET_MODULES: Final[int] = 4
_CODE128_QUIET_MODULES: Final[int] = 10

#: Fixed module sizes so printed codes have a sensible physical width.
_QR_MODULE_PX: Final[int] = 4
_CODE128_MODULE_PX: Final[int] = 2
_CODE128_HEIGHT_PX: Final[int] = 64


def _escape_svg_text(text: str) -> str:
    """Escape ``text`` for an SVG ``<title>`` (never interpreted)."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def barcode_svg(value: Any) -> Any:
    """Inline Code 128 SVG for ``{{ doc.name|barcode }}`` (no network/files).

    Real Code 128 (ISO/IEC 15417) via ``python-barcode``: automatic
    subset A/B/C selection with check digit and stop pattern, drawn as
    one ``<rect>`` per dark module with a 10-module quiet zone on a
    white background. Input must be printable ASCII (``U+0020`` to
    ``U+007E``); anything else — accents, control characters, emoji —
    raises a clear :class:`TemplateRenderError`. The bound applies to
    the encoded byte length. Hostile markup in the value is escaped
    into the ``<title>`` only.
    """
    from markupsafe import Markup  # Jinja2 dependency; child-safe.

    if value is None:
        return ""
    text = str(value)
    encoded = text.encode("utf-8")
    if len(encoded) > _MAX_CODE_INPUT:
        raise TemplateRenderError(
            f"barcode() input is {len(encoded)} bytes (at most {_MAX_CODE_INPUT})"
        )
    for char in text:
        if not (" " <= char <= "~"):
            raise TemplateRenderError(
                f"barcode() supports printable ASCII only (got {char!r}):"
                " use qrcode() for other text"
            )
    if not text:
        raise TemplateRenderError("barcode() needs at least one character")
    try:
        from barcode import Code128  # type: ignore[import-untyped]
    except ImportError as exc:
        raise TemplateRenderError("barcode rendering needs the python-barcode package") from exc
    try:
        pattern = Code128(text).build()[0]
    except Exception as exc:
        raise TemplateRenderError(f"barcode() could not encode {text!r}: {exc}") from exc
    quiet = _CODE128_QUIET_MODULES
    module = _CODE128_MODULE_PX
    height = _CODE128_HEIGHT_PX
    width = (len(pattern) + 2 * quiet) * module
    bars = [
        f'<rect x="{(index + quiet) * module}" y="0" width="{module}" height="{height - 8}"/>'
        for index, bit in enumerate(pattern)
        if bit == "1"
    ]
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"'
        f' viewBox="0 0 {width} {height}" role="img" aria-label="barcode">'
        f"<title>{_escape_svg_text(text[:80])}</title>"
        '<rect x="0" y="0" width="100%" height="100%" fill="white"/>'
        '<g fill="black">' + "".join(bars) + "</g></svg>"
    )
    return Markup(svg)  # noqa: S704 SVG built here; the only text is escaped by _escape_svg_text


def qrcode_svg(value: Any, ec: str = "M") -> Any:
    """Inline QR Model 2 SVG for ``{{ doc.url|qrcode }}`` (no network/files).

    Real QR codes via ``segno`` (standard, non-micro modules with the
    requested error-correction level, ``micro=False`` so every scanner
    reads them), drawn as one ``<rect>`` per dark module with a
    4-module quiet zone on a white background. ``ec`` is one of ``L``,
    ``M`` (default), ``Q``, ``H``. The bound applies to the encoded
    UTF-8 byte length, so accented text works up to the byte cap.
    Hostile markup in the value is escaped into the ``<title>`` only.
    """
    from markupsafe import Markup  # Jinja2 dependency; child-safe.

    level = str(ec).upper() if isinstance(ec, str) else "M"
    if level not in _QR_ERROR_LEVELS:
        raise TemplateRenderError(f"qrcode() error correction {ec!r}: expected one of L, M, Q, H")
    if value is None:
        return ""
    text = str(value)
    encoded = text.encode("utf-8")
    if len(encoded) > _MAX_CODE_INPUT:
        raise TemplateRenderError(
            f"qrcode() input is {len(encoded)} bytes (at most {_MAX_CODE_INPUT})"
        )
    try:
        import segno
    except ImportError as exc:
        raise TemplateRenderError("QR rendering needs the segno package") from exc
    try:
        code = segno.make(text, error=level.lower(), micro=False, boost_error=False)
    except Exception as exc:
        raise TemplateRenderError(f"qrcode() could not encode text: {exc}") from exc
    matrix = code.matrix
    size = len(matrix)
    quiet = _QR_QUIET_MODULES
    cell = _QR_MODULE_PX
    dim = (size + 2 * quiet) * cell
    cells = [
        f'<rect x="{(col + quiet) * cell}" y="{(row + quiet) * cell}"'
        f' width="{cell}" height="{cell}"/>'
        for row in range(size)
        for col in range(size)
        if matrix[row][col]
    ]
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{dim}" height="{dim}"'
        f' viewBox="0 0 {dim} {dim}" role="img" aria-label="qr code">'
        f"<title>{_escape_svg_text(text[:80])}</title>"
        '<rect x="0" y="0" width="100%" height="100%" fill="white"/>'
        '<g fill="black">' + "".join(cells) + "</g></svg>"
    )
    return Markup(svg)  # noqa: S704 SVG built here; the only text is escaped by _escape_svg_text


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
        "barcode",
        "qrcode",
        "blank",
        "by_number",
        "minus",
    }
)

#: Globals a template may call. Jinja's stateful helpers (``cycler``,
#: ``joiner``, ``namespace``), ``lipsum`` and ``dict`` are gone; ``range``
#: is the capped form above.
ALLOWED_GLOBALS: Final[frozenset[str]] = frozenset({"range", "now"})

#: String padding methods whose width is capped (``expandtabs`` takes a
#: tab stop and is wrapped separately).
_CAPPED_PAD_METHODS: Final[frozenset[str]] = frozenset({"center", "ljust", "rjust", "zfill"})

_PRINTF_SPEC_RE: Final[re.Pattern[str]] = re.compile(
    r"%"
    r"(?:\((?P<key>[^)]*)\))?"  # mapping key: %(name)s
    r"(?P<flags>[#0\- +]*)"  # flags
    r"(?P<width>\*|\d+)?"  # width: literal or *-from-args
    r"(?:\.(?P<precision>\*|\d+))?"  # precision
    r"(?P<type>[diouxXeEfFgGcrsa%])"  # conversion
)


def _check_printf_widths(fmt: str, args: Any) -> None:
    """Reject printf width/precision bombs before ``%`` allocates.

    Literal widths past :data:`_MAX_PRINTF_WIDTH` raise, as do ``*``
    widths fed a large argument — ``'%0300000000d' % 1`` and
    ``'%*d' % (10**9, 1)`` never build their gigabytes. Legitimate
    layouts pad tens of columns.
    """
    positional = list(args) if isinstance(args, (tuple, list)) else [args]
    index = 0
    for match in _PRINTF_SPEC_RE.finditer(fmt):
        for group in ("width", "precision"):
            value = match.group(group)
            if value is None:
                continue
            if value == "*":
                if match.group("key") is not None:
                    # `%(name)*s` is invalid Python; let it fail naturally.
                    continue
                if (
                    index < len(positional)
                    and isinstance(positional[index], int)
                    and abs(positional[index]) > _MAX_PRINTF_WIDTH
                ):
                    raise TemplateRenderError(
                        f"printf {group} width {positional[index]!r} is not allowed"
                        f" (at most {_MAX_PRINTF_WIDTH})"
                    )
                index += 1
            elif value.isdigit() and int(value) > _MAX_PRINTF_WIDTH:
                raise TemplateRenderError(
                    f"printf {group} width {value!r} is not allowed (at most {_MAX_PRINTF_WIDTH})"
                )
        if match.group("type") != "%" and match.group("key") is None:
            index += 1


def _checked_format(do_format: Any) -> Any:
    """Wrap Jinja's ``format`` filter (printf-style ``%``) with width caps."""

    @functools.wraps(do_format)
    def wrapper(value: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(value, str):
            _check_printf_widths(value, args or kwargs)
        return do_format(value, *_blank_inside(args), **_blank_inside(kwargs))

    return wrapper


def _checked_indent(do_indent: Any) -> Any:
    """Wrap Jinja's ``indent`` filter: ``{{ x|indent(10**9) }}`` must not run."""

    @functools.wraps(do_indent)
    def wrapper(s: Any, width: Any = 4, first: bool = False, blank: bool = False) -> Any:
        if isinstance(width, bool) or not isinstance(width, int):
            return do_indent(s, width, first, blank)
        if width > _MAX_INDENT_WIDTH:
            raise TemplateRenderError(
                f"indent() width {width!r} is not allowed (at most {_MAX_INDENT_WIDTH})"
            )
        if isinstance(s, str) and len(s) + (s.count("\n") + 1) * max(width, 0) > MAX_RENDER_OUTPUT:
            raise TemplateRenderError(
                f"indent() output would exceed {MAX_RENDER_OUTPUT} characters"
            )
        return do_indent(s, width, first, blank)

    return wrapper


def _checked_pad_method(bound: Any) -> Any:
    """Cap ``center``/``ljust``/``rjust``/``zfill`` widths before allocating."""

    @functools.wraps(bound)
    def wrapper(width: Any = 0, *args: Any, **kwargs: Any) -> Any:
        if isinstance(width, bool) or not isinstance(width, int):
            return bound(width, *args, **kwargs)
        if width > _MAX_PAD_WIDTH:
            raise TemplateRenderError(
                f"string padding width {width!r} is not allowed (at most {_MAX_PAD_WIDTH})"
            )
        result = bound(width, *args, **kwargs)
        if isinstance(result, str) and len(result) > MAX_RENDER_OUTPUT:
            raise TemplateRenderError(f"padded string exceeds {MAX_RENDER_OUTPUT} characters")
        return result

    return wrapper


def _checked_expandtabs(bound: Any) -> Any:
    """Cap ``expandtabs`` before tab expansion multiplies the string."""

    @functools.wraps(bound)
    def wrapper(tabsize: Any = 8) -> Any:
        text = bound.__self__
        if isinstance(tabsize, bool) or not isinstance(tabsize, int):
            return bound(tabsize)
        if tabsize > _MAX_TABSIZE:
            raise TemplateRenderError(
                f"expandtabs() tab size {tabsize!r} is not allowed (at most {_MAX_TABSIZE})"
            )
        if (
            isinstance(text, str)
            and text.count("\t") * max(tabsize, 0) + len(text) > MAX_RENDER_OUTPUT
        ):
            raise TemplateRenderError(
                f"expandtabs() output would exceed {MAX_RENDER_OUTPUT} characters"
            )
        return bound(tabsize)

    return wrapper


def _check_power_operands(left: Any, right: Any) -> None:
    """Refuse ``**`` bombs before ``pow`` allocates (``9**(9**9)``)."""
    if isinstance(right, bool):
        return
    if isinstance(right, int):
        if abs(right) > _MAX_POWER_EXPONENT:
            raise TemplateRenderError(
                f"exponent {right!r} is not allowed (magnitude at most {_MAX_POWER_EXPONENT})"
            )
        if isinstance(left, int) and left.bit_length() > _MAX_POWER_BASE_BITS:
            raise TemplateRenderError(
                f"power base of {left.bit_length()} bits is not allowed"
                f" (at most {_MAX_POWER_BASE_BITS} bits)"
            )


def _check_power_result(result: Any) -> None:
    """Refuse ``**`` results that could never fit the output cap."""
    if isinstance(result, bool):
        return
    if isinstance(result, int) and result.bit_length() > _MAX_POWER_RESULT_BITS:
        raise TemplateRenderError(
            f"power result of {result.bit_length()} bits is not allowed"
            f" (at most {_MAX_POWER_RESULT_BITS} bits)"
        )


def _check_repeat_operands(left: Any, right: Any) -> None:
    """Refuse ``*`` bombs before the sequence allocates (``'x' * 10**9``)."""
    seq: Any = None
    times: Any = None
    if isinstance(right, int) and isinstance(left, (str, bytes, list, tuple)):
        seq, times = left, right
    elif isinstance(left, int) and isinstance(right, (str, bytes, list, tuple)):
        seq, times = right, left
    if seq is None or isinstance(times, bool):
        return
    if times >= 0 and len(seq) * times > MAX_RENDER_OUTPUT:
        raise TemplateRenderError(
            f"repetition of {len(seq)} items {times} times exceeds {MAX_RENDER_OUTPUT} characters"
        )


def _blank(value: Any) -> Any:
    """An empty value prints nothing; ``None`` is a word of Python."""
    return "" if value is None else value


def _blank_inside(values: Any) -> Any:
    """The values of ``"%s" % values`` with every empty one as empty text."""
    if isinstance(values, tuple):
        return tuple(_blank(value) for value in values)
    if isinstance(values, dict):
        return {name: _blank(value) for name, value in values.items()}
    return _blank(values)


#: Filters that turn their value into text, where ``None`` would become a word.
_TEXT_FILTERS: Final[tuple[str, ...]] = (
    "capitalize",
    "center",
    "escape",
    "forceescape",
    "indent",
    "length",
    "lower",
    "replace",
    "string",
    "striptags",
    "title",
    "trim",
    "truncate",
    "upper",
    "urlencode",
    "wordcount",
    "wordwrap",
)


def _blank_as_text(text_filter: Any) -> Any:
    """``text_filter`` with an empty value as empty text."""
    # Some of Jinja's filters get their environment first.
    place = 1 if hasattr(text_filter, "jinja_pass_arg") else 0

    @functools.wraps(text_filter)
    def checked(*args: Any, **more: Any) -> Any:
        return text_filter(*args[:place], _blank(args[place]), *args[place + 1 :], **more)

    return checked


def _join_what_is_there(join: Any) -> Any:
    """Jinja's ``join`` without the empty values and their separators."""

    @functools.wraps(join)
    def checked(eval_ctx: Any, value: Any, d: Any = "", attribute: Any = None) -> Any:
        if attribute is not None:
            value = map(make_attrgetter(eval_ctx.environment, attribute), value)
        return join(eval_ctx, [item for item in value if item is not None], d)

    return checked


def _in_order(rows: Any, attribute: str) -> list[Any]:
    """Rows by the number in ``attribute``; stored numbers are text, "27" before "5".

    Rows without one come last (``{{ doc.taxes|by_number('rate') }}``).
    """

    def number(row: Any) -> tuple[bool, Decimal]:
        value = row.get(attribute) if isinstance(row, Mapping) else None
        try:
            rate = Decimal(str(value))
        except InvalidOperation:
            return True, Decimal(0)
        return (False, rate) if rate.is_finite() else (True, Decimal(0))

    return sorted(rows or (), key=number)


class _HardenedEnvironment(SandboxedEnvironment):
    """Jinja sandbox plus allocation guards (defence in depth).

    The killable child process is the real bound; these guards make the
    common bombs fail fast inside it instead of burning CPU or memory
    first. ``optimized=False`` disables constant folding, so
    ``9**(9**9)`` cannot evaluate at compile time — the runtime
    interception below covers it instead.
    """

    intercepted_binops: frozenset[str] = frozenset({"**", "*", "%"})

    def _generate(self, source: nodes.Template, *args: Any, **more: Any) -> str:
        """Let an empty value be nothing in ``a ~ b`` too; ``finalize`` sees only the result."""
        for joined in source.find_all(nodes.Concat):
            joined.nodes = [
                nodes.Filter(part, "blank", [], [], None, None, lineno=part.lineno)
                for part in joined.nodes
            ]
        return super()._generate(source, *args, **more)

    def call_binop(self, context: Context, operator: str, left: Any, right: Any) -> Any:
        """Check ``**``/``*``/``%`` before delegating to the operator table."""
        if operator == "**":
            _check_power_operands(left, right)
        elif operator == "*":
            _check_repeat_operands(left, right)
        elif operator == "%" and isinstance(left, str):
            _check_printf_widths(left, right)
            right = _blank_inside(right)
        result = self.binop_table[operator](left, right)
        if operator == "**":
            _check_power_result(result)
        elif (
            operator in ("*", "%")
            and isinstance(result, (str, bytes, list, tuple))
            and len(result) > MAX_RENDER_OUTPUT
        ):
            raise TemplateRenderError(
                f"operator {operator!r} produced {len(result)} items (at most {MAX_RENDER_OUTPUT})"
            )
        return result

    def is_safe_attribute(self, obj: Any, attr: str, value: Any) -> bool:
        """Refuse ``str.format``/``format_map``: width bombs must not run."""
        if isinstance(obj, str) and attr in ("format", "format_map"):
            return False
        return super().is_safe_attribute(obj, attr, value)

    def wrap_str_format(self, value: Any) -> Any:
        """Never wrap ``str.format``: :meth:`is_safe_attribute` refuses it."""
        return None

    def getattr(self, obj: Any, attribute: str) -> Any:
        """Cap string padding widths; everything else goes through the sandbox."""
        value = super().getattr(obj, attribute)
        if (
            isinstance(obj, str)
            and attribute in _CAPPED_PAD_METHODS
            and not isinstance(value, Undefined)
            and callable(value)
        ):
            return _checked_pad_method(value)
        if (
            isinstance(obj, str)
            and attribute == "expandtabs"
            and not isinstance(value, Undefined)
            and callable(value)
        ):
            return _checked_expandtabs(value)
        return value


def build_environment(locale: str | None = None, time_zone: str = "UTC") -> SandboxedEnvironment:
    """Build the hardened template environment (one per render; cheap).

    ``locale`` binds the formatting filters to the document language so a
    PDF/e-mail renders numbers, money and dates like the UI; templates may
    still pass an explicit strftime format to override the date style.
    ``time_zone`` is whose clock a point in time and ``now()`` show.
    """
    env = _HardenedEnvironment(
        loader=None,
        autoescape=True,
        undefined=StrictUndefined,
        enable_async=False,
        optimized=False,
        finalize=_blank,
    )
    for name in list(env.filters.keys()):
        if name not in ALLOWED_FILTERS:
            del env.filters[name]
    for name, moment_filter in (
        ("format_date", format_date),
        ("format_datetime", format_datetime),
        ("format_time", format_time),
    ):
        env.filters[name] = functools.partial(moment_filter, locale=locale, time_zone=time_zone)
    env.filters["format_number"] = functools.partial(format_number, locale=locale)
    env.filters["format_currency"] = functools.partial(format_currency, locale=locale)
    env.filters["country_name"] = functools.partial(country_name, locale=locale)
    env.filters["barcode"] = barcode_svg
    env.filters["qrcode"] = qrcode_svg
    env.filters["format"] = _checked_format(env.filters["format"])
    env.filters["indent"] = _checked_indent(env.filters["indent"])
    for name in _TEXT_FILTERS:
        env.filters[name] = _blank_as_text(env.filters[name])
    env.filters["join"] = _join_what_is_there(env.filters["join"])
    env.filters["blank"] = _blank
    env.filters["by_number"] = _in_order
    env.filters["minus"] = minus
    for name in list(env.globals.keys()):
        if name not in ALLOWED_GLOBALS:
            del env.globals[name]
    env.globals["range"] = _capped_range
    env.globals["now"] = lambda: datetime.now(ZoneInfo(time_zone))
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


#: The word, and not an offset such as ``UTC+1``.
_SAYS_UTC: Final = re.compile(r"\bUTC\b(?!\s*[+-]\s*\d)")


def _time_zone_for(source: str, context: Mapping[str, Any]) -> str:
    """Whose clock the times of a template are on: UTC if it writes that itself.

    A format that a tenant wrote may have ``UTC`` behind a time. It prints UTC then,
    so that the word and the time agree.
    """
    if _SAYS_UTC.search(source):
        return "UTC"
    return context.get("time_zone") or "UTC"


def _render_in_process(
    source: str,
    context: Mapping[str, Any],
    *,
    max_output: int = MAX_RENDER_OUTPUT,
) -> str:
    """Compile and render inside this process (the child entry uses this).

    Never call this from the API or worker: use :func:`render_html` or
    :func:`render_html_async`, which run it in the killable child.
    """
    raw_locale = context.get("locale")
    locale = raw_locale if isinstance(raw_locale, str) and raw_locale.strip() else None
    time_zone = _time_zone_for(source, context)
    env = build_environment(locale, time_zone)
    template = _compile(source, env)
    try:
        rendered = template.render({**context, "time_zone": time_zone})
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
    except MemoryError:
        raise  # not the template's text is at fault, but the limit: see serve()
    except Exception as exc:
        raise TemplateRenderError(f"template failed to render: {exc}") from exc
    if len(rendered) > max_output:
        raise TemplateRenderError(
            f"rendered output is {len(rendered)} characters (at most {max_output})"
        )
    return str(rendered)


def _validate_in_process(templates: list[str]) -> None:
    """Compile every template (the child entry uses this for save checks)."""
    env = build_environment()
    for index, source in enumerate(templates):
        try:
            _compile(source, env)
        except PrintTemplateError as exc:
            raise TemplateSyntaxError(f"template {index + 1}: {exc}") from exc


#: Next to this file. It loads this module without the ``erp_printing`` package,
#: and with it without the API, the engine and settings.
_CHILD_SCRIPT: Final = Path(__file__).with_name("_render_child.py")

#: Pids of live children (test hook: suites assert this is empty after every
#: bomb, proving no orphaned process remains).
_ACTIVE_CHILDREN: Final = live_children

#: For scripts and tests, which nobody waits behind.
_NO_TENANT: Final = ChildCaller(UUID(int=0), 60)
#: Python and Jinja plus legitimate renders fit comfortably.
_CHILD_MEMORY_BYTES: Final[int] = 512 * 1024 * 1024
#: UTF-8 and the escapes of JSON make a character this long at most.
_BYTES_PER_CHARACTER: Final = 6


async def _run_child(
    templates: Sequence[str],
    context: Mapping[str, Any] | None,
    *,
    timeout: float,
    caller: ChildCaller,
    max_output: int = MAX_RENDER_OUTPUT,
) -> list[str]:
    """Render ``templates`` in one child, or only compile them without a ``context``."""
    asked = {
        "templates": list(templates),
        "context": None if context is None else dict(context),
        "max_output": max_output,
    }
    limits = ChildLimits(
        seconds=timeout,
        memory_bytes=_CHILD_MEMORY_BYTES,
        answer_bytes=(max_output * len(templates) + 1000) * _BYTES_PER_CHARACTER,
    )
    try:
        request = json.dumps(asked).encode()
        answer = json.loads(await run_child(_CHILD_SCRIPT, request, limits, caller=caller))
    except ChildTooSlowError as exc:
        text = f"template render exceeded {timeout:g}s and its process was killed"
        raise TemplateStoppedError(text, exc) from exc
    except ChildOutOfMemoryError as exc:
        text = "template render ran out of memory (output or data too large)"
        raise TemplateStoppedError(text, exc) from exc
    except ChildError as exc:
        raise TemplateStoppedError("template render stopped unexpectedly", exc) from exc
    if "error" in answer:
        raise _ERRORS[answer["kind"]](answer["error"])
    parts: list[str] = answer["parts"]
    return parts


_ERRORS: Final[dict[str, type[PrintTemplateError]]] = {
    "syntax": TemplateSyntaxError,
    "security": TemplateSecurityError,
    "render": TemplateRenderError,
}


async def render_parts_async(
    sources: Sequence[str],
    context: Mapping[str, Any],
    *,
    caller: ChildCaller,
    timeout: float = RENDER_TIMEOUT_SECONDS,
    max_output: int = MAX_RENDER_OUTPUT,
) -> list[str]:
    """Render several templates with the same ``context``, in one child process.

    The entry point for the API and the worker. ``timeout`` is for all of them,
    ``max_output`` for each. The event loop is never blocked, and no thread or
    process keeps running afterwards, also when the caller is cancelled.
    """
    return await _run_child(sources, context, timeout=timeout, caller=caller, max_output=max_output)


async def render_html_async(
    source: str,
    context: Mapping[str, Any],
    *,
    caller: ChildCaller,
    timeout: float = RENDER_TIMEOUT_SECONDS,
    max_output: int = MAX_RENDER_OUTPUT,
) -> str:
    """:func:`render_parts_async` for one template."""
    [html] = await render_parts_async(
        [source], context, caller=caller, timeout=timeout, max_output=max_output
    )
    return html


def render_html(
    source: str,
    context: Mapping[str, Any],
    *,
    max_output: int = MAX_RENDER_OUTPUT,
    timeout: float = RENDER_TIMEOUT_SECONDS,
) -> str:
    """:func:`render_html_async` for scripts and tests without an event loop."""
    return asyncio.run(
        render_html_async(
            source, context, caller=_NO_TENANT, max_output=max_output, timeout=timeout
        )
    )


async def validate_templates_async(*templates: str, caller: ChildCaller) -> None:
    """Compile-check templates in the child (save-time checks for the API).

    Raises the template error for the first bad template. Bombs pass
    compilation (nothing evaluates at compile time) and fail at render.
    """
    await _run_child(templates, None, timeout=RENDER_TIMEOUT_SECONDS, caller=caller)


def validate_templates(*templates: str) -> None:
    """:func:`validate_templates_async` for scripts and tests without an event loop."""
    asyncio.run(validate_templates_async(*templates, caller=_NO_TENANT))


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
