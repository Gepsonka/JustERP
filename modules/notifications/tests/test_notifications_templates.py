"""Renderer, defaults and retry-policy unit tests (issues #54, #225, no database).

The template language is deliberately tiny — ``{{ dotted.name }}``
substitution with HTML-escaping for HTML bodies — because template
text is tenant-editable and server-side template injection is the
main risk. These tests pin the safe behavior, including adversarial
payloads that real template engines would execute.
"""

from __future__ import annotations

import os
import smtplib
import uuid

import pytest
from erp_notifications import defaults, templates
from erp_notifications.config import SmtpSettings, get_smtp_settings
from erp_notifications.delivery import email_backoff, should_retry_smtp


def test_render_simple_variable() -> None:
    assert templates.render_text("Hi {{ name }}!", {"name": "Ada"}) == "Hi Ada!"


def test_render_dotted_path() -> None:
    context = {"doc": {"title": "SO-1", "owner": {"name": "Bo"}}}
    assert templates.render_text("{{ doc.title }} by {{ doc.owner.name }}", context) == (
        "SO-1 by Bo"
    )


def test_render_missing_variable_is_empty() -> None:
    assert templates.render_text("Hi {{ name }}!", {}) == "Hi !"
    assert templates.render_text("Hi {{ user.name }}!", {"user": "not-a-mapping"}) == "Hi !"


def test_render_ignores_whitespace() -> None:
    assert templates.render_text("{{name}} {{  name  }}", {"name": "x"}) == "x x"


def test_render_plain_braces_untouched() -> None:
    assert templates.render_text("set {a: 1} and {x}", {}) == "set {a: 1} and {x}"


def test_render_html_escapes_values() -> None:
    rendered = templates.render_html("<p>{{ body }}</p>", {"body": '<b>&"x"</b>'})
    assert rendered == "<p>&lt;b&gt;&amp;&quot;x&quot;&lt;/b&gt;</p>"


def test_render_text_keeps_values_verbatim() -> None:
    assert templates.render_text("{{ body }}", {"body": "<b>&</b>"}) == "<b>&</b>"


@pytest.mark.parametrize(
    "payload",
    [
        "{{ ''.__class__ }}",
        "{{ [].__class__.__mro__ }}",
        "{% if x %}y{% endif %}",
        "{{ super() }}",
        "{{ 7 * 7 }}",
        "{{name",
        "name}}",
        "{{ na-me }}",
    ],
)
def test_render_injection_payloads_pass_through_literally(payload: str) -> None:
    """Adversarial template text never executes: dunder access,
    statements, expressions and nested evaluation are not part of the
    token grammar, so they pass through as plain text.
    """
    assert templates.render_text(payload, {"name": "Ada"}) == payload


def test_render_names_resolve_data_only() -> None:
    """Names that match the grammar resolve against plain mappings —
    never against object attributes, so there is no attribute path to
    a class, loader or file.
    """

    class _Box:
        items = "SECRET"

    assert templates.render_text("{{ config.items }}", {}) == ""
    assert templates.render_text("{{ self }}", {}) == ""
    assert templates.render_text("{{ box.items }}", {"box": _Box()}) == ""
    assert templates.render_text("{{ a.b }}", {"a": {"b": "deep"}}) == "deep"
    assert templates.render_text("{{ name }} {{", {"name": "Ada"}) == "Ada {{"
    assert templates.render_text("{{{ name }}}", {"name": "Ada"}) == "{Ada}"
    # Single pass: the inner token substitutes once; the outer braces
    # stay literal and are never re-scanned.
    assert templates.render_text("{{ '{{ name }}' }}", {"name": "Ada"}) == "{{ 'Ada' }}"


def test_render_value_cap() -> None:
    big = "x" * (templates.MAX_VALUE_CHARS + 100)
    assert len(templates.render_text("{{ v }}", {"v": big})) == templates.MAX_VALUE_CHARS


def test_render_bool_and_number() -> None:
    assert templates.render_text("{{ a }}/{{ b }}/{{ c }}", {"a": True, "b": False, "c": 7}) == (
        "true/false/7"
    )


def test_defaults_comment_mentioned_loads() -> None:
    default = defaults.get_default_template("comment_mentioned")
    assert default is not None
    assert default["channels"] == ["in_app"]
    assert "{{ commenter }}" in default["subject"]
    assert "{{ excerpt }}" in default["body_text"]


def test_defaults_unknown_key_is_none() -> None:
    assert defaults.get_default_template("no_such_template") is None


def test_defaults_cover_all_shipped_keys() -> None:
    assert set(defaults.default_template_keys()) == {
        "admin_warning",
        "comment_mentioned",
        "file_ready",
        "print_batch_done",
    }


def test_email_backoff_grows_then_stops() -> None:
    first = email_backoff(1)
    assert 0 <= first <= 60.0
    assert email_backoff(4) <= 28_800.0
    with pytest.raises(ValueError):
        email_backoff(0)
    with pytest.raises(ValueError):
        email_backoff(99)


def test_should_retry_smtp_transient_only() -> None:
    transient = smtplib.SMTPResponseException(421, b"try later")
    assert should_retry_smtp(transient) is True
    permanent = smtplib.SMTPResponseException(550, b"no such user")
    assert should_retry_smtp(permanent) is False
    assert should_retry_smtp(ConnectionRefusedError("down")) is True
    assert should_retry_smtp(TimeoutError("slow")) is True
    assert should_retry_smtp(ValueError("header injection")) is False


def test_smtp_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JUSTERP_SMTP_HOST", "relay.test.example")
    monkeypatch.setenv("JUSTERP_SMTP_PORT", "2525")
    monkeypatch.setenv("JUSTERP_SMTP_USE_STARTTLS", "true")
    monkeypatch.setenv("JUSTERP_SMTP_FROM_ADDRESS", "erp@test.example")
    get_smtp_settings.cache_clear()
    try:
        settings = get_smtp_settings()
    finally:
        get_smtp_settings.cache_clear()
    assert isinstance(settings, SmtpSettings)
    assert settings.host == "relay.test.example"
    assert settings.port == 2525
    assert settings.use_starttls is True
    assert os.environ["JUSTERP_SMTP_HOST"] == "relay.test.example"


class _BrokenConnection:
    """Raises like a dead Postgres connection (aborted transaction)."""

    async def fetchrow(self, *_args: object, **_kwargs: object) -> None:
        raise RuntimeError("connection lost")

    async def fetch(self, *_args: object, **_kwargs: object) -> list[object]:
        raise RuntimeError("connection lost")


async def test_theme_for_email_propagates_infrastructure_errors() -> None:
    """A broken connection must surface, not degrade to a fake theme.

    After a Postgres error the caller's transaction is already aborted, so
    swallowing it would hide the failure and let the caller commit a
    half-broken send.
    """
    from erp_notifications.service import _theme_for_email

    with pytest.raises(RuntimeError, match="connection lost"):
        await _theme_for_email(_BrokenConnection(), uuid.uuid4())


async def test_theme_for_email_degrades_only_on_invalid_stored_theme() -> None:
    """A corrupt *stored* layer degrades to the built-in tokens (logged)."""

    class _CorruptTheme:
        async def fetchrow(self, *_args: object, **_kwargs: object) -> dict[str, object]:
            return {"payload": "{not json"}

    from erp_notifications.service import _theme_for_email

    theme = await _theme_for_email(_CorruptTheme(), uuid.uuid4())
    assert theme["id"] == "justerp"
    # The built-in brand colors, not a crash and not a bogus fallback.
    assert theme["colors"]["primary"] == "#0b6168"
