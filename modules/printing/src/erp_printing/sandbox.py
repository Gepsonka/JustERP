"""Sandboxed Jinja rendering for tenant-editable print templates.

``ARCHITECTURE.md`` §17.6: the print format editor stores Jinja HTML. A
template is written by a tenant admin but **rendered by the worker**, so it
is treated as hostile: rendering must never touch private attributes,
load other templates, read files, reach the network, loop forever, or
grow without bound.

Two layers, both mandatory:

1. **A killable child process** (:func:`render_html`,
   :func:`render_html_async`, :func:`validate_templates`,
   :func:`validate_templates_async`). Every compile and render runs in
   ``sys.executable -I <_render_child.py>`` with JSON over stdio, Linux
   resource limits (CPU, address space, file size), and a wall-clock
   timeout that kills the whole process group. The child imports nothing
   but the standard library, jinja2, and the sibling ``sandbox.py``
   (loaded by path, so the ``erp_printing`` package — the API, the
   engine, settings — never loads in here). No DB, no network, no
   engine, no settings. A killed, OOM-killed, or crashed render
   surfaces as :class:`TemplateRenderError` and leaves no process or
   thread behind. Never render on the API event loop: the async entry
   point awaits the child without blocking it.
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
printing/engine stack: the render child loads this file by path. The only
``erp_*`` import is the pure ``erp_core.i18n.formats`` CLDR helper (Babel,
no database/engine), so print output uses the same money/date rules as the
UI instead of a second copy.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
import re
import signal
import subprocess
import sys
import threading
from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Final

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
from jinja2 import StrictUndefined, Undefined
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


def _utcnow() -> datetime:
    """Current UTC time for ``{{ now().strftime(...) }}`` and ``format_date``."""
    from datetime import UTC

    return datetime.now(UTC)


def _as_date(value: Any) -> date | datetime | None:
    if isinstance(value, (datetime, date)):
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            try:
                return date.fromisoformat(text)
            except ValueError:
                return None
    return None


def format_date(value: Any, fmt: str | None = None, *, locale: str | None = None) -> str:
    """Format a date/datetime/ISO string (``{{ doc.posting_date|format_date }}``).

    Without a document ``locale`` this keeps the historical ISO default and
    any explicit strftime pattern. With a locale, no pattern means CLDR's
    medium date style; an explicit pattern still wins.
    """
    if value is None or value is False:
        return ""
    if locale is None:
        parsed = _as_date(value)
        if parsed is None:
            return str(value)
        return parsed.strftime(fmt or "%Y-%m-%d")
    if fmt is not None:
        parsed = _as_date(value)
        return str(value) if parsed is None else parsed.strftime(fmt)
    try:
        return _kernel_date(value, locale=locale)
    except (TypeError, ValueError, OverflowError):
        return str(value)


def format_datetime(value: Any, fmt: str | None = None, *, locale: str | None = None) -> str:
    """Format a datetime/ISO string (``{{ doc.created_at|format_datetime }}``)."""
    if value is None or value is False:
        return ""
    if locale is None:
        parsed = _as_date(value)
        if parsed is None:
            return str(value)
        return parsed.strftime(fmt or "%Y-%m-%d %H:%M")
    if fmt is not None:
        parsed = _as_date(value)
        return str(value) if parsed is None else parsed.strftime(fmt)
    try:
        return _kernel_datetime(value, locale=locale)
    except (TypeError, ValueError, OverflowError):
        return str(value)


def format_time(value: Any, fmt: str | None = None, *, locale: str | None = None) -> str:
    """Format a time/datetime/ISO string (``{{ doc.slot|format_time }}``)."""
    if value is None or value is False:
        return ""
    if locale is None or fmt is not None:
        if isinstance(value, time):
            return value.strftime(fmt or "%H:%M")
        parsed = _as_date(value)
        if parsed is None:
            return str(value)
        return parsed.strftime(fmt or "%H:%M")
    try:
        if isinstance(value, time):
            value = datetime.combine(date.today(), value)
        return _kernel_time(value, locale=locale)
    except (TypeError, ValueError, OverflowError):
        return str(value)


def format_number(value: Any, decimals: int = 2, *, locale: str | None = None) -> str:
    """Format a number with grouping (``{{ line.qty|format_number(0) }}``)."""
    if value is None or value is False:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    places = max(0, int(decimals))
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
    value: Any, currency: str = "USD", decimals: int = 2, *, locale: str | None = None
) -> str:
    """Format money (``{{ doc.total|format_currency(doc.currency) }}``).

    With a document locale the kernel CLDR rule decides (HUF keeps fillér
    when stored, whole forint without them; EUR two places; JPY none).
    Without a locale the tiny built-in symbol table keeps the old output.
    """
    if value is None or value is False:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    code = (currency or "USD").upper()
    if locale is not None:
        try:
            return _kernel_currency(value, code, locale=locale)
        except (TypeError, ValueError, OverflowError):
            return str(value)
    symbol = _CURRENCY_SYMBOLS.get(code, f"{code} ")
    places = max(0, int(decimals))
    if code == "JPY" and decimals == 2:
        places = 0
    amount = f"{number:,.{places}f}"
    if symbol.endswith(" "):
        return f"{symbol}{amount}"
    return f"{symbol}{amount}"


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

    text = "" if value is None else str(value)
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
    text = "" if value is None else str(value)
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
        return do_format(value, *args, **kwargs)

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


class _HardenedEnvironment(SandboxedEnvironment):
    """Jinja sandbox plus allocation guards (defence in depth).

    The killable child process is the real bound; these guards make the
    common bombs fail fast inside it instead of burning CPU or memory
    first. ``optimized=False`` disables constant folding, so
    ``9**(9**9)`` cannot evaluate at compile time — the runtime
    interception below covers it instead.
    """

    intercepted_binops: frozenset[str] = frozenset({"**", "*", "%"})

    def call_binop(self, context: Context, operator: str, left: Any, right: Any) -> Any:
        """Check ``**``/``*``/``%`` before delegating to the operator table."""
        if operator == "**":
            _check_power_operands(left, right)
        elif operator == "*":
            _check_repeat_operands(left, right)
        elif operator == "%" and isinstance(left, str):
            _check_printf_widths(left, right)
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


def build_environment(locale: str | None = None) -> SandboxedEnvironment:
    """Build the hardened template environment (one per render; cheap).

    ``locale`` binds the formatting filters to the document language so a
    PDF/e-mail renders numbers, money and dates like the UI; templates may
    still pass an explicit strftime format to override the date style.
    """
    env = _HardenedEnvironment(
        loader=None,
        autoescape=True,
        undefined=StrictUndefined,
        enable_async=False,
        optimized=False,
    )
    for name in list(env.filters.keys()):
        if name not in ALLOWED_FILTERS:
            del env.filters[name]
    env.filters["format_date"] = functools.partial(format_date, locale=locale)
    env.filters["format_datetime"] = functools.partial(format_datetime, locale=locale)
    env.filters["format_time"] = functools.partial(format_time, locale=locale)
    env.filters["format_number"] = functools.partial(format_number, locale=locale)
    env.filters["format_currency"] = functools.partial(format_currency, locale=locale)
    env.filters["barcode"] = barcode_svg
    env.filters["qrcode"] = qrcode_svg
    env.filters["format"] = _checked_format(env.filters["format"])
    env.filters["indent"] = _checked_indent(env.filters["indent"])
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
    env = build_environment(locale)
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
    except MemoryError as exc:
        # str(MemoryError()) is empty: say what happened instead.
        raise TemplateRenderError(
            "template render ran out of memory (output or data too large)"
        ) from exc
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


#: Render child script, next to this file. The parent spawns
#: ``sys.executable -I <script>``: ``-I`` ignores user site and
#: environment, and the child loads ``sandbox.py`` by path so the
#: ``erp_printing`` package (API, engine, settings) never loads in it.
_CHILD_SCRIPT: Final[str] = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "_render_child.py"
)

#: Pids of live render children (test hook: suites assert this is empty
#: after every bomb, proving no orphaned process remains).
_ACTIVE_CHILDREN: Final[set[int]] = set()
_CHILD_LOCK: Final[threading.Lock] = threading.Lock()

#: Stdout bytes past ``max_output`` plus this slack are rejected even if
#: the child misbehaves (its own cap fires first; this is the backstop).
_CHILD_OUTPUT_SLACK: Final[int] = 65_536

#: Largest stdin request the child accepts (template + snapshot + slack).
_CHILD_REQUEST_CAP: Final[int] = 2_000_000

#: Child address-space ceiling: Python + Jinja plus legitimate renders
#: fit comfortably; memory bombs die with ``MemoryError`` instead.
_CHILD_MEMORY_BYTES: Final[int] = 512 * 1024 * 1024


def _child_payload(
    mode: str,
    *,
    template: str = "",
    templates: list[str] | None = None,
    context: Mapping[str, Any] | None = None,
    max_output: int = MAX_RENDER_OUTPUT,
    cpu_seconds: int,
) -> bytes:
    payload: dict[str, Any] = {
        "mode": mode,
        "template": template,
        "templates": templates if templates is not None else [],
        "context": dict(context) if context is not None else {},
        "max_output": max_output,
        "cpu_seconds": cpu_seconds,
        "memory_bytes": _CHILD_MEMORY_BYTES,
    }
    return json.dumps(payload).encode("utf-8")


def _budget_exceeded_message(returncode: int | None, stderr_tail: str) -> str:
    base = (
        "template render exceeded its CPU or memory budget and was stopped"
        " (no output was produced and no process remains)"
    )
    if stderr_tail:
        return f"{base}: {stderr_tail}"
    if returncode is not None:
        return f"{base} (exit {returncode})"
    return base


# Exit codes of a child the kernel stopped for its budget (CPU rlimit, the
# parent's kill, an allocation abort). Windows has no SIGXCPU/SIGKILL.
_BUDGET_SIGNAL_EXITS = frozenset(
    -number
    for number in (getattr(signal, name, None) for name in ("SIGXCPU", "SIGKILL", "SIGABRT"))
    if number is not None
)


def _decode_child_result(
    proc: Any,
    stdout: bytes,
    stderr: bytes,
    *,
    max_output: int,
) -> str | None:
    """Turn child stdio into HTML (``None``) or raise the mapped error."""
    returncode = proc.returncode
    if returncode != 0:
        tail = stderr.decode("utf-8", errors="replace")[-300:].strip()
        if returncode in _BUDGET_SIGNAL_EXITS:
            raise TemplateRenderError(_budget_exceeded_message(returncode, tail))
        raise TemplateRenderError(
            f"render worker failed (exit {returncode})"
            + (f": {tail}" if tail else "")
            + " (no output was produced and no process remains)"
        )
    if len(stdout) > max_output + _CHILD_OUTPUT_SLACK:
        raise TemplateRenderError(
            f"render worker returned {len(stdout)} bytes (at most {max_output})"
        )
    try:
        response = json.loads(stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise TemplateRenderError(f"render worker returned malformed output: {exc}") from exc
    if not isinstance(response, dict) or "ok" not in response:
        raise TemplateRenderError("render worker returned malformed output")
    if response["ok"]:
        html = response.get("html", "")
        if not isinstance(html, str) or len(html) > max_output:
            raise TemplateRenderError(
                f"rendered output exceeds {max_output} characters (at most {max_output})"
            )
        return html
    kind = response.get("kind", "render")
    message = str(response.get("error", "template failed to render"))
    if kind == "syntax":
        raise TemplateSyntaxError(message)
    if kind == "security":
        raise TemplateSecurityError(message)
    raise TemplateRenderError(message)


def _kill_process_group(proc: Any) -> None:
    """SIGKILL the child's process group (best effort: it may be gone).

    Windows has no process groups or SIGKILL: the child is terminated on its
    own there (it renders in-process and starts no children of its own).
    """
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        if proc.returncode is None and proc.pid is not None:
            if hasattr(os, "killpg"):
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()


def _track_child(pid: int | None) -> None:
    if pid is not None:
        with _CHILD_LOCK:
            _ACTIVE_CHILDREN.add(pid)


def _untrack_child(pid: int | None) -> None:
    if pid is not None:
        with _CHILD_LOCK:
            _ACTIVE_CHILDREN.discard(pid)


def _spawn_child() -> Any:
    """Start the render child in its own process group (killed as one)."""
    return subprocess.Popen(  # noqa: S603 fixed argv built from trusted settings, no shell
        [sys.executable, "-I", _CHILD_SCRIPT],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )


async def _run_child_async(payload: bytes, *, timeout: float, max_output: int) -> str | None:
    """Run one child request; kill its group past ``timeout`` (never threads)."""
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        _CHILD_SCRIPT,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    _track_child(proc.pid)
    try:
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(payload), timeout=timeout)
        except TimeoutError as exc:
            _kill_process_group(proc)
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(proc.wait())
            raise TemplateRenderError(
                f"template render exceeded {timeout:g}s and its process was killed"
                " (no output was produced and no thread or process remains;"
                " check for runaway loops)"
            ) from exc
        return _decode_child_result(proc, stdout, stderr, max_output=max_output)
    finally:
        if proc.returncode is None:
            _kill_process_group(proc)
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.shield(proc.wait())
        _untrack_child(proc.pid)


def _run_child_sync(payload: bytes, *, timeout: float, max_output: int) -> str | None:
    """Blocking child request (scripts and tests; never the event loop)."""
    proc = _spawn_child()
    _track_child(proc.pid)
    try:
        try:
            stdout, stderr = proc.communicate(payload, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            _kill_process_group(proc)
            proc.wait()
            raise TemplateRenderError(
                f"template render exceeded {timeout:g}s and its process was killed"
                " (no output was produced and no thread or process remains;"
                " check for runaway loops)"
            ) from exc
        return _decode_child_result(proc, stdout, stderr, max_output=max_output)
    finally:
        if proc.returncode is None:
            _kill_process_group(proc)
            proc.wait()
        _untrack_child(proc.pid)


def _cpu_budget(timeout: float) -> int:
    """CPU seconds for the child: the wall timeout plus kill margin."""
    return max(15, int(timeout) + 10)


def render_html(
    source: str,
    context: Mapping[str, Any],
    *,
    max_output: int = MAX_RENDER_OUTPUT,
    timeout: float = RENDER_TIMEOUT_SECONDS,
) -> str:
    """Render ``source`` with ``context`` in a killable child (blocking).

    Do not call from a running event loop — use :func:`render_html_async`
    there. Everything the old threaded version bounded still holds
    (filters, globals, attribute access, includes, output cap), and
    runaway CPU or memory dies with the child instead of the process.
    """
    payload = _child_payload(
        "render",
        template=source,
        context=context,
        max_output=max_output,
        cpu_seconds=_cpu_budget(timeout),
    )
    result = _run_child_sync(payload, timeout=timeout, max_output=max_output)
    assert result is not None
    return result


async def render_html_async(
    source: str,
    context: Mapping[str, Any],
    *,
    timeout: float = RENDER_TIMEOUT_SECONDS,
    max_output: int = MAX_RENDER_OUTPUT,
) -> str:
    """Render in a killable child process (the entry point for API/worker).

    The child compiles and renders with resource limits; past ``timeout``
    the whole process group is killed and :class:`TemplateRenderError` is
    raised. The event loop is never blocked and no thread keeps running.
    """
    payload = _child_payload(
        "render",
        template=source,
        context=context,
        max_output=max_output,
        cpu_seconds=_cpu_budget(timeout),
    )
    result = await _run_child_async(payload, timeout=timeout, max_output=max_output)
    assert result is not None
    return result


def validate_templates(*templates: str) -> None:
    """Compile-check templates in the child (blocking; save-time checks).

    Raises the template error for the first bad template. Bombs pass
    compilation (nothing evaluates at compile time) and fail at render.
    """
    payload = _child_payload(
        "validate",
        templates=list(templates),
        cpu_seconds=_cpu_budget(RENDER_TIMEOUT_SECONDS),
    )
    _run_child_sync(payload, timeout=RENDER_TIMEOUT_SECONDS, max_output=MAX_RENDER_OUTPUT)


async def validate_templates_async(*templates: str) -> None:
    """Compile-check templates in the child (save-time checks for the API)."""
    payload = _child_payload(
        "validate",
        templates=list(templates),
        cpu_seconds=_cpu_budget(RENDER_TIMEOUT_SECONDS),
    )
    await _run_child_async(payload, timeout=RENDER_TIMEOUT_SECONDS, max_output=MAX_RENDER_OUTPUT)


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
