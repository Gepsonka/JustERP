"""What a module needs from the environment reaches every deployment (issue #605).

The webhooks module needed a key that no example file, Compose file or chart
named, so on a normal installation nobody could create a webhook. A setting is
taken as needed when it has no default: a field of a settings class that is
``None`` or required, or a variable that the code reads without a fallback.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import re
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from erp_cli import build as build_module
from erp_cli.common import repo_root
from erp_core.modules.discovery import discover_modules
from pydantic_settings import BaseSettings
from test_build import _demo_distribution

ROOT = repo_root()

#: Settings without a default that work when nobody sets them.
OPTIONAL = {
    "JUSTERP_SMTP_PASSWORD": "a mail relay without authentication",
    "PRINTING_PDF_BACKEND": "the code falls back to weasyprint",
}


def _python_modules(package: ModuleType) -> Iterator[ModuleType]:
    yield package
    for found in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
        if not found.name.rpartition(".")[2].startswith("_"):  # programs, not modules
            yield importlib.import_module(found.name)


def _settings_classes(module: ModuleType) -> Iterator[type[BaseSettings]]:
    for _, found in inspect.getmembers(module, inspect.isclass):
        if issubclass(found, BaseSettings) and found.__module__ == module.__name__:
            yield found


def _without_default(settings: type[BaseSettings]) -> Iterator[str]:
    prefix = settings.model_config.get("env_prefix", "")
    for name, field in settings.model_fields.items():
        if field.is_required() or field.default is None:
            yield str(field.validation_alias or f"{prefix}{name}").upper()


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
    names: set[str] = set()
    for module in discover_modules().values():
        package = importlib.import_module(type(module).__module__.partition(".")[0])
        if package.__name__ == "erp_core":
            continue
        for python_module in _python_modules(package):
            for settings in _settings_classes(python_module):
                names.update(_without_default(settings))
            source = Path(str(python_module.__file__)).read_text(encoding="utf-8")
            names.update(_read_without_fallback(source))
    return names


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
    text = build_module.render_compose(_demo_distribution(), [], {}, "build", "..")
    environment = yaml.safe_load(text)["services"][service]["environment"]
    assert needed <= set(environment)
    # The rest of the stack starts without them.
    assert {environment[name] for name in needed} == {f"${{{name}:-}}" for name in needed}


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
    for module in discover_modules().values():
        package = importlib.import_module(type(module).__module__.partition(".")[0])
        if package.__name__ == "erp_core":
            continue
        for python_module in _python_modules(package):
            for settings in _settings_classes(python_module):
                assert settings.model_config.get("env_prefix"), settings
                aliases = [name for name, f in settings.model_fields.items() if f.validation_alias]
                assert aliases == [], settings
