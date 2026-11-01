"""Sandboxed Jinja rendering tests (issue #51).

Templates are tenant-editable, so they are treated as hostile: every
server-side template injection payload must be rejected (a
:class:`PrintTemplateError`) or bounded (capped range, capped output,
timed-out render). Pure tests: no database needed.
"""

from __future__ import annotations

import pytest
from erp_printing.sandbox import (
    MAX_RANGE_ITERATIONS,
    PrintTemplateError,
    TemplateRenderError,
    TemplateSecurityError,
    TemplateSyntaxError,
    build_environment,
    format_currency,
    format_date,
    format_number,
    render_html,
    render_html_async,
)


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
        render_html("{% for i in range(100) %}{{ 'y' * 50 }}{% endfor %}", {"doc": {}}, max_output=1_000)


def test_oversized_template_rejected() -> None:
    with pytest.raises(PrintTemplateError):
        render_html("x" * 600_000, {"doc": {}})


async def test_render_timeout_bounded() -> None:
    # Nested capped loops still multiply (10**6 iterations): the wall-time
    # cap must fire instead of the test hanging.
    nested = "{% for i in range(1000) %}{% for j in range(1000) %}{{ i }}{{ j }}"
    nested += "{% endfor %}{% endfor %}"
    with pytest.raises(TemplateRenderError, match="exceeded"):
        await render_html_async(nested, {"doc": {}}, timeout=0.05)


async def test_async_renders_normally() -> None:
    out = await render_html_async("Hi {{ doc.name }}", {"doc": {"name": "Acme"}})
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


def test_format_currency_filter() -> None:
    assert format_currency(1234.5, "USD") == "$1,234.50"
    assert format_currency(1234.5, "EUR") == "€1,234.50"
    assert format_currency(1000, "JPY") == "¥1,000"
    assert format_currency(10, "XXQ") == "XXQ 10.00"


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
