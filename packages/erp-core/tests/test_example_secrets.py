"""The secrets of ``.env.example`` are named in the start log (issue #605)."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

import pytest
from erp_core import example_secrets

ROOT = Path(__file__).resolve().parents[3]
EXAMPLE = dict(
    re.findall(
        r"^([A-Z][A-Z0-9_]*)=(.+)$", (ROOT / ".env.example").read_text("utf-8"), re.MULTILINE
    )
)
SECRETS = [
    "AUTH_DATABASE_URL",
    "AUTH_INTERNAL_SECRET",
    "AUTH_SECRET",
    "DATABASE_URL",
    "JUSTERP_WEBHOOK_SECRET_KEY",
    "S3_SECRET_KEY",
]


def test_every_secret_of_the_example_file_is_found_and_nothing_else() -> None:
    assert example_secrets.example_secrets(EXAMPLE) == SECRETS
    named_so = {name for name in EXAMPLE if re.search(r"SECRET|PASSWORD|DATABASE_URL", name)}
    assert named_so <= set(SECRETS), "a new secret of .env.example needs `local-dev-only` in it"


def test_one_line_names_them_without_their_values(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(os, "environ", EXAMPLE)
    example_secrets.warn_about_example_secrets()
    assert [record.levelno for record in caplog.records] == [logging.WARNING]
    assert ", ".join(SECRETS) in caplog.text
    for name in SECRETS:
        assert EXAMPLE[name] not in caplog.text


def test_secrets_of_ones_own_are_no_reason_to_warn(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    own = {
        "DATABASE_URL": "postgresql://postgres:x7Rw@db:5432/postgres",
        "AUTH_SECRET": "0f" * 32,
        "S3_SECRET_KEY": "",
    }
    monkeypatch.setattr(os, "environ", own)
    example_secrets.warn_about_example_secrets()
    assert caplog.records == []
