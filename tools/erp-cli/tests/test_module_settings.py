"""What the program needs from the environment reaches every deployment.

The webhooks module needed a key that no example file, Compose file or chart
named, so on a normal installation nobody could create a webhook (issue #605).
Of the generated Compose file this was true for the storage, the mail relay and
some seventy more (issue #608): files, prints and mail could not work.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from erp_cli import build as build_module
from erp_cli.common import repo_root
from pydantic_settings import BaseSettings
from settings_in_code import (
    module_packages,
    python_modules,
    read_by,
    read_by_modules,
    read_by_sidecar,
    settings_classes,
    variable,
)
from test_build import _demo_distribution

ROOT = repo_root()

#: Settings without a default that work when nobody sets them.
OPTIONAL = {
    "JUSTERP_SMTP_PASSWORD": "a mail relay without authentication",
    "PRINTING_PDF_BACKEND": "the code falls back to weasyprint",
}

#: What a container of the generated Compose file does not get, and why.
_DEVELOPMENT = {
    "JUSTERP_MODULES_DIR": "the image has its modules in one place",
    "PRINTING_PDF_BACKEND": "chooses a renderer that makes no real PDF",
}
_MIGRATE_ONLY = {"IDENTITY_DATABASE_URL": "only the migrations create the identity database"}
NOT_PASSED_ON: dict[str, dict[str, str]] = {
    "api": {
        **_DEVELOPMENT,
        **_MIGRATE_ONLY,
        "JUSTERP_DEV_MODULES": "`erp dev` sets it",
        "PRINTING_PDF_MEMORY_MB": "PDFs are made by the worker",
        "WEB_CONCURRENCY": "the API refuses more than one process per container",
        **dict.fromkeys(build_module._MAIL_SETTINGS, "the worker sends the mail"),
    },
    "worker": {
        **_DEVELOPMENT,
        **_MIGRATE_ONLY,
        **dict.fromkeys(("JWT_AUD", "JWT_ISS", "JWT_JWKS_URL"), "nobody signs in to the worker"),
    },
    "auth": {
        "AUTH_PORT": "fixed in the container, where web's nginx expects it",
        "AUTH_INTERNAL_PORT": "fixed in the container, where api and worker expect it",
    },
}


def _without_default(settings: type[BaseSettings]) -> Iterator[str]:
    for name, field in settings.model_fields.items():
        if field.is_required() or field.default is None:
            yield variable(settings, name)


def _read_without_fallback(source: str) -> Iterator[str]:
    """``os.environ["X"]``, ``os.environ.get("X")`` and ``os.getenv("X")``."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Subscript) and ast.unparse(node.value) == "os.environ":
            name: ast.expr = node.slice
        elif (
            isinstance(node, ast.Call)
            and ast.unparse(node.func) in {"os.environ.get", "os.getenv"}
            and len(node.args) == 1
        ):
            name = node.args[0]
        else:
            continue
        if isinstance(name, ast.Constant):
            yield str(name.value)


def _needed() -> set[str]:
    """Settings of modules that have no default: nothing works until they are set.

    A field of a settings class that is ``None`` or required, or a variable that
    the code reads without a fallback.
    """
    names: set[str] = set()
    for package in module_packages().values():
        for python_module in python_modules(package):
            for settings in settings_classes(python_module):
                names.update(_without_default(settings))
            source = Path(str(python_module.__file__)).read_text(encoding="utf-8")
            names.update(_read_without_fallback(source))
    return names


def _generated() -> dict[str, Any]:
    text = build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    services: dict[str, Any] = yaml.safe_load(text)["services"]
    return services


@pytest.fixture(scope="module")
def needed() -> set[str]:
    names = _needed()
    assert "JUSTERP_WEBHOOK_SECRET_KEY" in names
    assert set(OPTIONAL) <= names, "an entry of OPTIONAL is no setting any more"
    return names - set(OPTIONAL)


def test_the_example_file_sets_them(needed: set[str]) -> None:
    """The repository's Compose file hands all of it to the API and the worker."""
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert needed <= set(re.findall(r"^([A-Z][A-Z0-9_]*)=.", example, flags=re.MULTILINE))
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    assert services["api"]["env_file"] == services["worker"]["env_file"] == ".env"


@pytest.mark.parametrize("service", ["api", "worker"])
def test_the_generated_compose_file_passes_them_on(needed: set[str], service: str) -> None:
    environment = _generated()[service]["environment"]
    assert needed <= set(environment)
    # The rest of the stack starts without them.
    assert {environment[name] for name in needed} == {f"${{{name}:-}}" for name in needed}


@pytest.mark.parametrize("service", ["api", "worker", "auth"])
def test_the_generated_compose_file_passes_on_what_the_program_reads(service: str) -> None:
    """Issue #608: every setting works there, or is listed above with a reason."""
    read = {
        "api": read_by("erp_core") | read_by_modules() | read_by("erp_api"),
        "worker": read_by("erp_core") | read_by_modules() | read_by("erp_worker"),
        "auth": read_by_sidecar(),
    }[service]
    assert {"api": "S3_ENDPOINT_URL", "worker": "JUSTERP_SMTP_HOST", "auth": "AUTH_SECRET"}[
        service
    ] in read
    left_out = set(NOT_PASSED_ON[service])
    assert left_out <= read, "an entry of NOT_PASSED_ON is no setting any more"
    passed = set(_generated()[service]["environment"]) - {"ERP_ROLE"}  # read by the image
    assert sorted(read - left_out - passed) == [], "settings that never reach the container"
    assert sorted(passed & left_out) == []
    assert sorted(passed - read) == [], "passed on, but nothing reads them"


def test_settings_with_a_default_are_passed_on_only_when_they_are_set() -> None:
    """An empty value would not be the default: the program would refuse to start."""
    services = _generated()
    optional = {
        "api": build_module._BACKEND_SETTINGS + build_module._API_SETTINGS,
        "worker": build_module._BACKEND_SETTINGS
        + build_module._WORKER_SETTINGS
        + build_module._MAIL_SETTINGS,
        "auth": build_module._AUTH_SETTINGS + build_module._MAIL_SETTINGS,
    }
    for service, names in optional.items():
        environment = services[service]["environment"]
        assert {environment[name] for name in names} == {None}, service


@pytest.mark.parametrize("deployment", ["api", "worker"])
def test_the_chart_passes_them_on(needed: set[str], deployment: str) -> None:
    templates = ROOT / "deploy/helm/justerp/templates"
    pod = (templates / f"{deployment}-deployment.yaml").read_text(encoding="utf-8")
    config = (templates / "configmap.yaml").read_text(encoding="utf-8")
    passed = set(re.findall(r"- name: ([A-Z][A-Z0-9_]*)", pod))
    passed.update(re.findall(r"^  ([A-Z][A-Z0-9_]*):", config, flags=re.MULTILINE))
    assert needed <= passed


def test_every_setting_has_the_name_of_its_module() -> None:
    """A bare name such as ``PORT`` would take the value of another program."""
    for package in module_packages().values():
        for python_module in python_modules(package):
            for settings in settings_classes(python_module):
                assert settings.model_config.get("env_prefix"), settings
                aliases = [name for name, f in settings.model_fields.items() if f.validation_alias]
                assert aliases == [], settings
