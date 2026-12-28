"""What a module needs from the environment reaches every deployment (issue #605).

The webhooks module needed a key that no example file, Compose file or chart
named, so on a normal installation nobody could create a webhook. A setting is
taken as needed when it has no default, or an empty one: a field of a settings
class, or a variable that the code reads. ``settings_in_code.py`` says which
ways to read a variable it can't see.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

import pytest
import yaml
from erp_cli import build as build_module
from erp_cli.common import repo_root
from erp_core.modules.manifest import load_manifest
from settings_in_code import (
    fetched_modules,
    module_packages,
    names_in,
    python_modules,
    read_by,
    read_by_modules,
    read_by_sidecar,
    settings_classes,
)
from test_build import _demo_distribution

ROOT = repo_root()

#: Settings without a default that work when nobody sets them.
OPTIONAL = {
    "JUSTERP_SMTP_PASSWORD": "a mail relay without authentication",
    "JUSTERP_SMTP_USERNAME": "a mail relay without authentication",
    "JUSTERP_WEBHOOK_ALLOW_HOSTS": "no receiver in the operator's own network",
    "PRINTING_PDF_BACKEND": "the code falls back to weasyprint",
}

#: Names in the public docs that look like settings and are read by something else.
NOT_IN_CODE = {
    "ERP_ROLE": "the image's start script",
}


def _compose(*modules: str) -> str:
    """The Compose file of a distribution with these modules."""
    fetched = {name: found for name, found in fetched_modules().items() if name in modules}
    return build_module.render_compose(_demo_distribution(), [*modules], fetched, "build", "..")


def _declared(module: str) -> list[str]:
    """What the module's manifest names under ``settings``."""
    manifest = load_manifest(ROOT / "modules" / module / "module.yaml")
    return [setting.name for setting in manifest.settings]


@pytest.fixture(scope="module")
def needed() -> set[str]:
    names = {name for name, default in read_by_modules().items() if not default}
    assert "JUSTERP_WEBHOOK_SECRET_KEY" in names
    assert set(OPTIONAL) <= names, "an entry of OPTIONAL is no setting any more"
    return names - set(OPTIONAL)


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ('os.environ["A_KEY"]', ("A_KEY", False)),
        ('os.environ.get("A_KEY")', ("A_KEY", False)),
        ('os.environ.get("A_KEY", "")', ("A_KEY", False)),
        ('os.getenv("A_KEY", None)', ("A_KEY", False)),
        ('from os import environ\nenviron["A_KEY"]', ("A_KEY", False)),
        ('from os import environ\nenviron.get("A_KEY")', ("A_KEY", False)),
        ('KEY: Final = "A_KEY"\nos.environ.get(KEY)', ("A_KEY", False)),
        ('os.environ.get("A_KEY", "5")', ("A_KEY", True)),
        ('_env_int("A_KEY", 5)', ("A_KEY", True)),
    ],
)
def test_the_ways_to_read_a_variable_are_seen(source: str, found: tuple[str, bool]) -> None:
    assert list(names_in(source)) == [found]


def test_the_example_file_sets_them(needed: set[str]) -> None:
    """The repository's Compose file hands all of it to the API and the worker."""
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert needed <= set(re.findall(r"^([A-Z][A-Z0-9_]*)=.", example, flags=re.MULTILINE))
    services = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))["services"]
    assert services["api"]["env_file"] == services["worker"]["env_file"] == ".env"


@pytest.mark.parametrize("service", ["api", "worker", "migrate"])
def test_the_generated_compose_file_passes_them_on(needed: set[str], service: str) -> None:
    """To ``migrate`` as well, which runs commands such as ``erp config apply``."""
    environment = yaml.safe_load(_compose(*module_packages()))["services"][service]["environment"]
    assert needed <= set(environment)
    # Without a value: the rest of the stack starts without them.
    assert {environment[name] for name in needed} == {None}


def test_the_generated_compose_file_has_only_the_settings_of_its_modules() -> None:
    """A distribution without webhooks named their key, in the environment and a comment."""
    declared = {name: set(_declared(name)) for name in module_packages()}
    assert declared["webhooks"]
    assert declared["printing"]
    everything = set().union(*declared.values())
    for selected in ([], *([name] for name in declared)):
        text = _compose(*selected)
        expected = set().union(*(declared[name] for name in selected))
        assert {name for name in everything if re.search(rf"\b{name}\b", text)} == expected


def test_a_module_lists_what_it_needs_and_nothing_it_does_not_read() -> None:
    for module, package in module_packages().items():
        read = read_by(package.__name__)
        needed = {name for name, default in read.items() if not default} - set(OPTIONAL)
        assert needed <= set(_declared(module)) <= set(read), module


@pytest.mark.parametrize("deployment", ["api", "worker"])
def test_the_chart_passes_them_on(needed: set[str], deployment: str) -> None:
    templates = ROOT / "deploy/helm/justerp/templates"
    pod = (templates / f"{deployment}-deployment.yaml").read_text(encoding="utf-8")
    config = (templates / "configmap.yaml").read_text(encoding="utf-8")
    passed = set(re.findall(r"- name: ([A-Z][A-Z0-9_]*)", pod))
    passed.update(re.findall(r"^  ([A-Z][A-Z0-9_]*):", config, flags=re.MULTILINE))
    assert needed <= passed
    # A pod whose Secret lacks the key starts all the same.
    for name in needed:
        _, _, entry = pod.partition(f"- name: {name}\n")
        assert "optional: true" in entry.partition("- name:")[0], name


def _named_in_the_docs() -> Iterator[tuple[str, str]]:
    for page in sorted((ROOT / "apps/docs/public").rglob("*.md")):
        for name in re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", page.read_text("utf-8")):
            yield name, page.name


def test_the_public_docs_name_only_settings_that_exist() -> None:
    """``JUSTERP_SMTP_FROM`` stood there, and mail went out from ``justerp@localhost``."""
    real = {*read_by_modules(), *read_by_sidecar(), *NOT_IN_CODE}
    for package in ("erp_core", "erp_api", "erp_worker", "erp_cli"):
        real.update(read_by(package))
    compose = _compose(*module_packages())
    for text in (compose, (ROOT / "docker-compose.yml").read_text(encoding="utf-8")):
        real.update(re.findall(r"\$\{([A-Z][A-Z0-9_]+)", text))
    # The MCP server hands its variables around by name.
    for file in (ROOT / "apps/mcp/src").rglob("*.py"):
        real.update(re.findall(r'"([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)"', file.read_text("utf-8")))
    # Capitals also stand for error codes and SQL: only names that begin like a setting count.
    families = {name.partition("_")[0] for name in real}
    wrong = {
        (name, page)
        for name, page in _named_in_the_docs()
        if name.partition("_")[0] in families and name not in real
    }
    assert sorted(wrong) == [], sorted(wrong)


def test_every_setting_has_the_name_of_its_module() -> None:
    """A bare name such as ``PORT`` would take the value of another program."""
    for package in module_packages().values():
        for python_module in python_modules(package):
            for settings in settings_classes(python_module):
                assert settings.model_config.get("env_prefix"), settings
                aliases = [name for name, f in settings.model_fields.items() if f.validation_alias]
                assert aliases == [], settings
