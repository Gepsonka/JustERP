"""The settings that the program reads, found in its code."""

from __future__ import annotations

import ast
import importlib
import inspect
import pkgutil
import re
from collections.abc import Iterator
from functools import cache
from pathlib import Path
from types import ModuleType

from erp_cli.common import repo_root
from erp_core.modules.discovery import discover_modules
from pydantic_settings import BaseSettings

_NAME = re.compile(r"[A-Z][A-Z0-9]*(_[A-Z0-9]+)+")


def python_modules(package: ModuleType) -> Iterator[ModuleType]:
    yield package
    for found in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
        if found.name.startswith(("erp_core.testing", "erp_core.pytest_plugin")):
            continue
        if not found.name.rpartition(".")[2].startswith("_"):  # programs, not modules
            yield importlib.import_module(found.name)


def module_packages() -> dict[str, ModuleType]:
    """The Python package of every module but the kernel, by the module's name."""
    packages = {
        name: importlib.import_module(type(module).__module__.partition(".")[0])
        for name, module in discover_modules().items()
    }
    return {name: found for name, found in packages.items() if found.__name__ != "erp_core"}


def settings_classes(module: ModuleType) -> Iterator[type[BaseSettings]]:
    for _, found in inspect.getmembers(module, inspect.isclass):
        if issubclass(found, BaseSettings) and found.__module__ == module.__name__:
            yield found


def variable(settings: type[BaseSettings], name: str) -> str:
    """The environment variable of the field ``name``."""
    prefix = settings.model_config.get("env_prefix", "")
    return str(settings.model_fields[name].validation_alias or f"{prefix}{name}").upper()


def _read(source: str) -> Iterator[str]:
    """Names given to ``os.environ`` or a function around it, or kept as ``…ENV… = "X"``."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Subscript) and ast.unparse(node.value) == "os.environ":
            name: ast.expr = node.slice
        elif isinstance(node, ast.Call) and node.args and "env" in ast.unparse(node.func):
            name = node.args[0]
        elif isinstance(node, ast.Assign) and "ENV" in ast.unparse(node.targets[0]):
            name = node.value
        else:
            continue
        if isinstance(name, ast.Constant) and _NAME.fullmatch(str(name.value)):
            yield str(name.value)


@cache
def read_by(package_name: str) -> frozenset[str]:
    """Every environment variable that a Python package reads."""
    names: set[str] = set()
    for module in python_modules(importlib.import_module(package_name)):
        names.update(_read(Path(str(module.__file__)).read_text(encoding="utf-8")))
        for settings in settings_classes(module):
            names.update(variable(settings, name) for name in settings.model_fields)
    return frozenset(names)


def read_by_modules() -> frozenset[str]:
    """Every environment variable that a module other than the kernel reads."""
    return frozenset().union(*(read_by(found.__name__) for found in module_packages().values()))


def read_by_sidecar() -> frozenset[str]:
    """Every environment variable that the sign-in service reads."""
    source = (repo_root() / "apps/auth/src/config.ts").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", source, flags=re.DOTALL)
    found = re.findall(r'\benv(?:\.|,\s*")([A-Z][A-Z0-9_]+)', code)
    return frozenset(found)
