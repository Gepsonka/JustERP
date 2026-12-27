"""Sandboxed Jinja rendering tests (issue #51).

Templates are tenant-editable, so they are treated as hostile: every
server-side template injection payload must be rejected (a
:class:`PrintTemplateError`) or bounded (capped range, capped output,
killed child process). Rendering always runs in the killable child
process — no test below may leave a child behind (``_ACTIVE_CHILDREN``
is asserted empty after every bomb). Pure tests: no database needed.
"""

from __future__ import annotations

import ast
import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest
from erp_printing.sandbox import (
    _ACTIVE_CHILDREN,
    MAX_RANGE_ITERATIONS,
    PrintTemplateError,
    TemplateRenderError,
    TemplateSecurityError,
    TemplateSyntaxError,
    build_environment,
    format_currency,
    format_date,
    format_datetime,
    format_number,
    format_time,
    render_html,
    render_html_async,
    render_parts_async,
    validate_templates,
    validate_templates_async,
)
from printing_helpers import CALLER


def test_renders_variables_and_filters() -> None:
    out = render_html(
        "Hello {{ doc.name|upper }}, total {{ doc.total|format_number(2) }}.",
        {"doc": {"name": "acme", "total": 1234.5}},
    )
    assert out == "Hello ACME, total 1,234.50."


def test_autoescape_on() -> None:
    out = render_html("{{ doc.notes }}", {"doc": {"notes": "<script>alert(1)</script>"}})
    assert "<script>" not in out
    assert "&lt;script&gt;" in out


def test_unknown_name_fails_loudly() -> None:
    with pytest.raises(PrintTemplateError, match="unknown name"):
        render_html("{{ doc.nam }}", {"doc": {"name": "Acme"}})


def test_syntax_error_is_typed() -> None:
    with pytest.raises(TemplateSyntaxError):
        render_html("{{ doc.name ", {"doc": {"name": "Acme"}})


def test_dunder_walk_rejected() -> None:
    with pytest.raises(PrintTemplateError):
        render_html("{{ ''.__class__.__mro__ }}", {"doc": {}})


def test_subclass_walk_rejected() -> None:
    with pytest.raises(PrintTemplateError):
        render_html("{{ [].__class__.__base__.__subclasses__() }}", {"doc": {}})


def test_cycler_globals_rejected() -> None:
    with pytest.raises(PrintTemplateError):
        render_html("{{ cycler.__init__.__globals__ }}", {"doc": {}})


def test_joiner_namespace_lipsum_dict_removed() -> None:
    for payload in (
        "{{ joiner() }}",
        "{{ namespace(x=1) }}",
        "{{ lipsum() }}",
        "{{ dict(a=1) }}",
    ):
        with pytest.raises(PrintTemplateError):
            render_html(payload, {"doc": {}})


def test_attr_filter_removed() -> None:
    with pytest.raises(PrintTemplateError):
        render_html("{{ doc|attr('name') }}", {"doc": {"name": "Acme"}})


def test_include_extends_import_blocked() -> None:
    for payload in (
        "{% include '/etc/passwd' %}",
        "{% extends 'base.html' %}",
        "{% import 'x.html' as x %}",
        "{% from 'x.html' import y %}",
    ):
        with pytest.raises(PrintTemplateError):
            render_html(payload, {"doc": {}})


def test_self_cannot_walk_attributes() -> None:
    # `self` renders an inert template reference; attribute walks off it
    # are blocked like every other private access.
    with pytest.raises(PrintTemplateError):
        render_html("{{ self.__class__ }}", {"doc": {}})


def test_config_and_request_unavailable() -> None:
    for payload in ("{{ config }}", "{{ request }}", "{{ g }}"):
        with pytest.raises(PrintTemplateError):
            render_html(payload, {"doc": {}})


def test_capped_range_raises() -> None:
    with pytest.raises(TemplateRenderError, match="range"):
        render_html("{% for i in range(10**9) %}{{ i }}{% endfor %}", {"doc": {}})


def test_small_range_works() -> None:
    out = render_html("{% for i in range(3) %}{{ i }}{% endfor %}", {"doc": {}})
    assert out == "012"


def test_range_cap_constant() -> None:
    assert MAX_RANGE_ITERATIONS == 1_000


def test_huge_output_rejected() -> None:
    # The repetition guard fires before allocating (message names the cap).
    with pytest.raises(TemplateRenderError, match="exceeds"):
        render_html("{{ 'x' * 10000000 }}", {"doc": {}}, max_output=1_000)
    # Accumulated output past the cap is rejected after rendering.
    with pytest.raises(TemplateRenderError, match="at most"):
        render_html(
            "{% for i in range(100) %}{{ 'y' * 50 }}{% endfor %}", {"doc": {}}, max_output=1_000
        )


def test_oversized_template_rejected() -> None:
    with pytest.raises(PrintTemplateError):
        render_html("x" * 600_000, {"doc": {}})


async def test_render_timeout_bounded() -> None:
    # Nested capped loops still multiply (10**6 iterations): the wall-time
    # cap must fire instead of the test hanging.
    nested = "{% for i in range(1000) %}{% for j in range(1000) %}{{ i }}{{ j }}"
    nested += "{% endfor %}{% endfor %}"
    with pytest.raises(TemplateRenderError, match="exceeded"):
        await render_html_async(nested, {"doc": {}}, caller=CALLER, timeout=0.05)


async def test_async_renders_normally() -> None:
    out = await render_html_async("Hi {{ doc.name }}", {"doc": {"name": "Acme"}}, caller=CALLER)
    assert out == "Hi Acme"


def test_format_date_filter() -> None:
    assert format_date("2026-03-04") == "2026-03-04"
    assert format_date("2026-03-04T05:06:07", "%d.%m.%Y") == "04.03.2026"
    assert format_date(None) == ""
    assert format_date("") == ""
    assert format_date("not a date") == "not a date"


def test_format_number_filter() -> None:
    assert format_number(1234567.891, 2) == "1,234,567.89"
    assert format_number(3, 0) == "3"
    assert format_number(None) == ""


def test_a_stored_number_keeps_every_digit() -> None:
    """Stored numbers arrive as text; a float would lose or invent digits."""
    assert format_number("1234567890123456.789", None) == "1,234,567,890,123,456.789"
    assert format_number("2.500", None) == "2.5"
    assert format_number("100", None) == "100"
    assert format_number("0.0035", None, locale="hu") == "0,0035"
    assert format_number("no number", None) == "no number"
    assert format_currency("0.0035", "EUR") == "€0.0035"
    assert format_currency("1.235", "KWD") == "KWD 1.235"
    assert format_currency("12.5", "JPY") == "¥12.5"
    assert format_currency("9999999999999999.99", "USD") == "$9,999,999,999,999,999.99"
    assert format_currency("0.0035", "HUF", locale="hu") == "0,0035\u00a0Ft"
    assert format_currency("1200.00", "HUF", locale="hu") == "1\u00a0200\u00a0Ft"
    # What a template calculates is rounded as before.
    assert format_currency(0.1 + 0.2, "EUR") == "€0.30"
    assert format_currency(0.1 + 0.2, "EUR", locale="hu") == "0,30\u00a0EUR"
    assert format_currency("1.239", "EUR", 2) == "€1.24"


def test_format_currency_filter() -> None:
    assert format_currency(1234.5, "USD") == "$1,234.50"
    assert format_currency(1234.5, "EUR") == "€1,234.50"
    assert format_currency(1000, "JPY") == "¥1,000"
    assert format_currency(10, "XXQ") == "XXQ 10.00"


def test_locale_filters_follow_the_document_language() -> None:
    assert format_currency(1234.56, "HUF", locale="hu") == "1\u00a0234,56\u00a0Ft"
    assert format_currency(1234.56, "EUR", locale="hu") == "1\u00a0234,56\u00a0EUR"
    assert format_number(1234.5, 2, locale="hu") == "1\u00a0234,50"
    assert format_date("2026-03-04", locale="hu") == "2026. márc. 4."
    assert format_date("2026-03-04", "%Y-%m-%d", locale="hu") == "2026-03-04"
    assert format_date("2026-03-04") == "2026-03-04"
    assert "2026. márc. 4." in format_datetime("2026-03-04T10:00:00", locale="hu")
    assert "10:00" in format_time("2026-03-04T10:00:00", locale="hu")
    assert format_time("14:07:00", locale="hu") == "14:07"
    rendered = render_html(
        "{{ doc.total|format_currency(doc.currency) }}|"
        "{{ doc.qty|format_number(2) }}|{{ doc.date|format_date }}",
        {
            "locale": "hu",
            "doc": {"total": 1234.56, "currency": "HUF", "qty": 1234.5, "date": "2026-03-04"},
        },
    )
    assert "1\u00a0234,56\u00a0Ft" in rendered
    assert "1\u00a0234,50" in rendered
    assert "2026. márc. 4." in rendered


def test_environment_allowlists_are_exact() -> None:
    env = build_environment()
    assert set(env.globals) == {"range", "now"}
    assert "attr" not in env.filters
    assert "cycler" not in env.filters
    for name in ("format_date", "format_number", "format_currency"):
        assert name in env.filters


def test_security_errors_are_typed() -> None:
    with pytest.raises(TemplateSecurityError):
        render_html("{{ ''.__class__ }}", {"doc": {}})


# ---------------------------------------------------------------------------
# Allocation bombs: rejected BEFORE allocating, fast, with no child left.
# ---------------------------------------------------------------------------


def _assert_no_children_remain() -> None:
    assert not _ACTIVE_CHILDREN, f"orphaned render children: {sorted(_ACTIVE_CHILDREN)}"


def test_memory_string_bomb_rejected_before_allocating() -> None:
    start = time.monotonic()
    with pytest.raises(TemplateRenderError, match="exceeds"):
        render_html("{{ 'x' * (3 * 10**8) }}", {"doc": {}})
    assert time.monotonic() - start < 25
    _assert_no_children_remain()


def test_format_width_bomb_refused() -> None:
    start = time.monotonic()
    with pytest.raises(PrintTemplateError, match="format"):
        render_html("{{ '{:>300000000}'.format('') }}", {"doc": {}})
    assert time.monotonic() - start < 25
    _assert_no_children_remain()


def test_percent_width_bombs_rejected() -> None:
    start = time.monotonic()
    with pytest.raises(TemplateRenderError, match="width"):
        render_html("{{ '%0300000000d' % 1 }}", {"doc": {}})
    with pytest.raises(TemplateRenderError, match="width"):
        render_html("{{ '%*d' % (10**9, 1) }}", {"doc": {}})
    assert time.monotonic() - start < 25
    _assert_no_children_remain()


def test_padding_method_bombs_rejected() -> None:
    start = time.monotonic()
    for payload in (
        "{{ 'x'.center(10**9) }}",
        "{{ 'x'.ljust(10**9) }}",
        "{{ 'x'.rjust(10**9) }}",
        "{{ 'x'.zfill(10**9) }}",
        "{{ 'x'.expandtabs(10**9) }}",
    ):
        with pytest.raises(TemplateRenderError, match="not allowed"):
            render_html(payload, {"doc": {}})
    assert time.monotonic() - start < 25
    _assert_no_children_remain()


def test_power_bomb_rejected_without_evaluating() -> None:
    start = time.monotonic()
    with pytest.raises(TemplateRenderError, match="exponent"):
        render_html("{{ 9**(9**9) }}", {"doc": {}})
    assert time.monotonic() - start < 25
    _assert_no_children_remain()


def test_format_map_refused() -> None:
    with pytest.raises(PrintTemplateError):
        render_html("{{ '{a}'.format_map(doc) }}", {"doc": {"a": "x"}})
    _assert_no_children_remain()


async def test_triple_nested_loops_killed_with_no_orphans() -> None:
    # The inner body emits nothing, so the render is pure CPU and only the
    # timeout can stop it: with output, the 512 MiB child memory cap can
    # trip first on a fast machine (see the out-of-memory test below).
    nested = (
        "{% for i in range(1000) %}{% for j in range(1000) %}"
        "{% for k in range(1000) %}{% endfor %}{% endfor %}{% endfor %}"
    )
    start = time.monotonic()
    task = asyncio.create_task(render_html_async(nested, {"doc": {}}, caller=CALLER, timeout=3))
    await asyncio.sleep(0.5)
    live = set(_ACTIVE_CHILDREN)
    assert live, "expected a live render child mid-flight"
    with pytest.raises(TemplateRenderError, match="killed"):
        await task
    assert time.monotonic() - start < 3 + 12
    _assert_no_children_remain()
    # `os.kill(pid, 0)` is a liveness probe on POSIX only: on Windows it would
    # terminate whatever process now holds the pid.
    if sys.platform != "win32":
        for pid in live:
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)


async def test_runaway_output_out_of_memory_reported_clearly() -> None:
    # A billion characters of output exceeds the child's memory cap long
    # before a generous timeout: the error must say so, not be blank.
    nested = (
        "{% for i in range(1000) %}{% for j in range(1000) %}"
        "{% for k in range(1000) %}.{% endfor %}{% endfor %}{% endfor %}"
    )
    with pytest.raises(TemplateRenderError, match="out of memory"):
        await render_html_async(nested, {"doc": {}}, caller=CALLER, timeout=60)
    _assert_no_children_remain()


def test_output_just_under_and_over_the_cap() -> None:
    assert render_html("{{ 'y' * 999 }}", {"doc": {}}, max_output=1000) == "y" * 999
    with pytest.raises(TemplateRenderError, match="at most"):
        render_html("{{ 'y' * 1001 }}", {"doc": {}}, max_output=1000)
    _assert_no_children_remain()


def test_legitimate_invoice_template_renders() -> None:
    lines = [
        {"sku": f"SKU-{index:04d}", "qty": index % 7 + 1, "price": 19.99 + index}
        for index in range(200)
    ]
    template = (
        "<h1>Invoice {{ doc.name }}</h1>"
        "<p>Date {{ doc.posting_date|format_date }} — total"
        " {{ doc.total|format_currency(doc.currency) }}</p>"
        "<table>{% for line in doc.lines %}"
        "<tr><td>{{ line.sku }}</td><td>{{ line.qty|format_number(0) }}</td>"
        "<td>{{ (line.qty * line.price)|format_currency(doc.currency, 2) }}</td></tr>"
        "{% endfor %}</table>"
    )
    context = {
        "doc": {
            "name": "INV-1",
            "posting_date": "2026-03-04",
            "currency": "EUR",
            "total": 1234.5,
            "lines": lines,
        }
    }
    out = render_html(template, context)
    assert "Invoice INV-1" in out
    assert "2026-03-04" in out
    assert "€1,234.50" in out
    assert out.count("<tr>") == 200
    _assert_no_children_remain()


def test_validate_templates_ok_and_bad() -> None:
    validate_templates("Hello {{ doc.name }}", "{% if x %}y{% endif %}")
    with pytest.raises(TemplateSyntaxError):
        validate_templates("Hello {{ doc.name ")
    with pytest.raises(TemplateSyntaxError):
        validate_templates("ok", "{{ broken ")
    _assert_no_children_remain()


async def test_validate_templates_async_ok_and_bad() -> None:
    await validate_templates_async("Hello {{ doc.name }}", caller=CALLER)
    with pytest.raises(TemplateSyntaxError):
        await validate_templates_async("Hello {{ doc.name ", caller=CALLER)
    _assert_no_children_remain()


def test_sandbox_module_has_no_relative_or_package_imports() -> None:
    """The child loads ``sandbox.py`` without its package: any relative or ``erp_*``
    import would silently re-enter the package (API, engine, settings).
    """
    source = Path(__file__).resolve().parents[1] / "src" / "erp_printing" / "sandbox.py"
    tree = ast.parse(source.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"relative import in sandbox.py: {ast.dump(node)}"
            # Pure: neither the engine nor settings come with them (see below).
            if node.module in ("erp_core.i18n.formats", "erp_core.child_process"):
                continue
            assert not (node.module or "").startswith("erp_"), f"package import: {node.module}"
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("erp_"), f"package import: {alias.name}"


def test_the_child_loads_neither_the_engine_nor_settings() -> None:
    package = Path(__file__).resolve().parents[1] / "src" / "erp_printing" / "__init__.py"
    program = (
        "import sys; from erp_core.child_side import bare_package\n"
        f"bare_package('erp_printing', {str(package)!r})\n"
        "import erp_printing.sandbox\n"
        "print(*sys.modules)"
    )
    loaded = subprocess.run(
        [sys.executable, "-I", "-c", program], capture_output=True, text=True, check=True
    ).stdout.split()
    assert "erp_printing.sandbox" in loaded
    for name in ("erp_core.db", "erp_core.settings", "asyncpg", "fastapi", "erp_printing.api"):
        assert name not in loaded


async def test_a_cancelled_render_leaves_no_child() -> None:
    nested = "{% for i in range(1000) %}" * 4 + "{% endfor %}" * 4
    task = asyncio.create_task(render_html_async(nested, {"doc": {}}, caller=CALLER, timeout=60))
    while not _ACTIVE_CHILDREN:  # noqa: ASYNC110 -- a set tells nobody
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    _assert_no_children_remain()


async def test_the_parts_of_a_format_share_a_child() -> None:
    parts = ["{{ doc.name }}", "", "{{ 1.5|format_number }}"]
    assert await render_parts_async(parts, {"doc": {"name": "Ő"}}, caller=CALLER) == [
        "Ő",
        "",
        "1.50",
    ]
    with pytest.raises(TemplateRenderError, match="unknown name"):
        await render_parts_async(["fine", "{{ missing.x }}"], {"doc": {}}, caller=CALLER)


async def test_a_full_page_of_accents_fits() -> None:
    """The limit counts characters, however many bytes they take on the way."""
    html = await render_html_async(
        "{{ 'ű' * 1000 }}{{ '\\\\' * 1000 }}", {}, caller=CALLER, max_output=2000
    )
    assert len(html) == 2000


@pytest.mark.parametrize(
    "expression",
    [
        "doc.phone",
        "doc.phone|escape",
        "doc.phone|forceescape",
        "doc.phone|upper",
        "doc.phone|lower",
        "doc.phone|title",
        "doc.phone|capitalize",
        "doc.phone|trim",
        "doc.phone|string",
        "doc.phone|striptags",
        "doc.phone|truncate(20)",
        "doc.phone|wordwrap(20)",
        "doc.phone|replace('a', 'b')",
        "doc.phone|indent",
        "doc.phone|urlencode",
        "doc.phone|center(0)",
        "doc.phone|barcode",
        "doc.phone|qrcode",
        "doc.phone|format_number",
        "doc.phone|format_currency('EUR')",
        "doc.phone|format_date",
        "doc.phone|format_datetime",
        "doc.phone|format_time",
        "doc.phone ~ doc.phone",
        "[doc.phone, doc.phone]|join(', ')",
        "[doc, doc]|join(', ', attribute='phone')",
        "'%s'|format(doc.phone)",
        "'%s' % doc.phone",
        "'%(phone)s' % doc",
    ],
)
def test_an_empty_value_prints_nothing(expression: str) -> None:
    """``None`` is a word of Python; it was printed for a customer without a phone."""
    page = render_html("[{{ " + expression + " }}]", {"doc": {"phone": None}})
    assert page == "[]"


def test_empty_values_leave_the_others_alone() -> None:
    context = {"doc": {"phone": None, "name": "<b>", "zero": 0, "no": False}}
    source = (
        "{{ 'T: ' ~ doc.phone ~ doc.name }} {{ [doc.phone, 'x', 'y']|join(', ') }}"
        " {{ doc.zero }} {{ doc.no }} {{ doc.phone|default('-', true) }}"
        " {{ '%s/%s'|format(doc.phone, doc.name) }}"
        " {% if doc.phone is none %}none{% endif %}"
    )
    assert render_html(source, context) == "T: &lt;b&gt; x, y 0 False - /&lt;b&gt; none"


def test_a_misspelled_field_in_a_joined_text_still_fails() -> None:
    with pytest.raises(PrintTemplateError):
        render_html("{{ 'a' ~ doc.phnoe }}", {"doc": {}})


def test_rows_go_by_the_number_not_by_its_text() -> None:
    rows = [{"rate": rate} for rate in ("0", "27", "5.00", None, "18", "x", "NaN")] + [{}]
    source = "{% for row in rows|by_number('rate') %}{{ row.rate|default('?') }};{% endfor %}"
    assert render_html(source, {"rows": rows}) == "0;5.00;18;27;;x;NaN;?;"
    assert render_html(source, {"rows": None}) == ""


def test_an_empty_value_has_no_length() -> None:
    source = "{{ doc.phone|length }}{% if doc.phone|length > 0 %}!{% endif %} {{ 'abc'|length }}"
    assert render_html(source, {"doc": {"phone": None}}) == "0 3"


@pytest.mark.parametrize(
    ("value", "currency", "expected"),
    [
        ("1.000", "KWD", "KWD 1.000"),
        ("3.704", "KWD", "KWD 3.704"),
        ("5", "JPY", "\u00a55"),
        ("5", "ISK", "ISK 5"),
        ("5", "HUF", "HUF 5.00"),
        ("5", "EUR", "\u20ac5.00"),
    ],
)
def test_without_a_language_a_currency_has_its_own_precision(
    value: str, currency: str, expected: str
) -> None:
    source = "{{ value|format_currency(currency) }}"
    assert render_html(source, {"value": value, "currency": currency}) == expected
