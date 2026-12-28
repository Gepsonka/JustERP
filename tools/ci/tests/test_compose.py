"""The repository's docker-compose.yml quick start (issue #328).

Every service reaches Postgres inside the compose network: a URL from the
host-side ``.env`` (``127.0.0.1``) points at the container itself there and
breaks the platform API's owner connections. The compose ``db`` publishes a
different default host port than the orchestrate harness's shared instance
(``justerp-pg`` on 55432), so both run on one machine.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

yaml = pytest.importorskip("yaml")

ROOT = Path(__file__).resolve().parents[3]


def _compose() -> dict[str, Any]:
    document = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    assert isinstance(document, dict)
    return document


def test_every_database_url_points_at_the_compose_db() -> None:
    services = _compose()["services"]
    seen = set()
    for name, service in services.items():
        for variable, value in (service.get("environment") or {}).items():
            if variable.endswith("DATABASE_URL"):
                seen.add((name, variable))
                assert "@db:5432/justerp" in str(value), f"{name}.{variable} = {value}"
    # The platform API paths need the owner URL in the api and the worker.
    assert {("api", "DATABASE_URL"), ("worker", "DATABASE_URL")} <= seen
    assert {("migrate", "DATABASE_URL"), ("auth", "AUTH_DATABASE_URL")} <= seen


def test_compose_db_port_differs_from_the_harness_instance() -> None:
    ports = _compose()["services"]["db"]["ports"]
    assert ports == ["127.0.0.1:${POSTGRES_PORT:-55433}:5432"]
    assert "127.0.0.1:55433/justerp" in (ROOT / ".env.example").read_text()


def test_a_lost_name_lookup_does_not_outlast_the_services_patience() -> None:
    """Issue #510: with the resolver's usual 5 seconds, one lost packet failed a sign-in."""
    services = _compose()["services"]
    for name in ("api", "auth", "worker", "migrate", "web"):
        assert services[name]["dns_opt"] == ["timeout:1", "attempts:5"], name


def test_browsers_reach_the_storage() -> None:
    """Issue #608: links named `rustfs`, and an upload from the web app was refused."""
    services = _compose()["services"]
    assert "127.0.0.1:${RUSTFS_PORT:-9000}:9000" in services["rustfs"]["ports"]
    for name in ("api", "worker"):
        public = services[name]["environment"]["S3_PUBLIC_URL"]
        assert public == "${S3_PUBLIC_URL:-http://127.0.0.1:${RUSTFS_PORT:-9000}}"
    origins = services["rustfs"]["environment"]["RUSTFS_CORS_ALLOWED_ORIGINS"]
    assert origins == services["auth"]["environment"]["AUTH_WEB_URL"]


def test_no_health_check_is_a_list_that_podman_would_split() -> None:
    """Podman 4 splits the arguments of a list at their spaces (issue #487).

    ``python -c "import …"`` ran as ``python -c import``, so the worker was
    unhealthy forever, and its log had nothing to say about it.
    """
    for name, service in _compose()["services"].items():
        kind, *arguments = service.get("healthcheck", {}).get("test", ["NONE"])
        split = kind == "CMD" and any(" " in argument for argument in arguments)
        assert not split, f"write the health check of {name} as CMD-SHELL"


def test_no_database_password_is_a_fixed_value() -> None:
    """Issue #608: the start names example passwords, and an operator must be able to act."""
    for name, service in _compose()["services"].items():
        for variable, value in (service.get("environment") or {}).items():
            if variable.endswith("DATABASE_URL"):
                assert "PASSWORD:-postgres}@" in value, f"{name}.{variable}"
