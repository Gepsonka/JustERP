"""The settings that the program reads, found in its code.

Seen are the fields of settings classes and names given to ``os.environ`` (also
imported as ``environ``), ``os.getenv`` or a function with ``env`` in its name, as
text or as a constant of the same file. Not seen are names that are put together
at run time, passed on through other functions, or constants of another file.
"""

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

from erp_cli.build import FetchedModule
from erp_cli.common import repo_root
from erp_core.modules.discovery import discover_modules
from erp_core.modules.manifest import load_manifest
from pydantic import SecretStr
from pydantic_settings import BaseSettings

_NAME = re.compile(r"[A-Z][A-Z0-9]*(_[A-Z0-9]+)+")
_ENVIRON = {"os.environ", "environ"}
_ASK_PLAINLY = {"os.environ.get", "environ.get", "os.getenv", "getenv"}
#: What stands for "not set" as a fallback or default.
_NOTHING = (None, "", SecretStr(""))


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


def fetched_modules() -> dict[str, FetchedModule]:
    """Every module but the kernel, as ``erp build`` has it."""
    manifests = {
        name: load_manifest(repo_root() / "modules" / name / "module.yaml")
        for name in module_packages()
    }
    return {
        name: FetchedModule(
            name=name,
            version=manifest.version,
            kind="builtin",
            source_dir=repo_root() / "modules" / name,
            pin={},
            frontend_package=manifest.frontend_package,
            has_backend=True,
        )
        for name, manifest in manifests.items()
    }


def settings_classes(module: ModuleType) -> Iterator[type[BaseSettings]]:
    for _, found in inspect.getmembers(module, inspect.isclass):
        if issubclass(found, BaseSettings) and found.__module__ == module.__name__:
            yield found


def _fields(settings: type[BaseSettings]) -> Iterator[tuple[str, bool]]:
    """The variable of each field, and whether it has a default that is something."""
    prefix = settings.model_config.get("env_prefix", "")
    for name, field in settings.model_fields.items():
        variable = str(field.validation_alias or f"{prefix}{name}").upper()
        yield variable, not field.is_required() and field.default not in _NOTHING


def names_in(source: str) -> Iterator[tuple[str, bool]]:
    """Each variable the source reads, and whether it has a fallback that is something."""
    tree = ast.parse(source)
    constants = {
        target.id: node.value.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign | ast.AnnAssign) and isinstance(node.value, ast.Constant)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name)
    }
    for node in ast.walk(tree):
        fallback = True
        if isinstance(node, ast.Subscript) and ast.unparse(node.value) in _ENVIRON:
            name: ast.expr = node.slice
            fallback = False
        elif isinstance(node, ast.Call) and node.args and "env" in ast.unparse(node.func):
            name = node.args[0]
            if ast.unparse(node.func) in _ASK_PLAINLY:
                default = node.args[1] if len(node.args) > 1 else ast.Constant(None)
                fallback = not (isinstance(default, ast.Constant) and default.value in (None, ""))
        else:
            continue
        value = name.value if isinstance(name, ast.Constant) else None
        if isinstance(name, ast.Name):
            value = constants.get(name.id)
        if isinstance(value, str) and _NAME.fullmatch(value):
            yield value, fallback


@cache
def read_by(package_name: str) -> dict[str, bool]:
    """Every variable a Python package reads; ``False`` when it has no default anywhere."""
    found: dict[str, bool] = {}
    for module in python_modules(importlib.import_module(package_name)):
        source = Path(str(module.__file__)).read_text(encoding="utf-8")
        for name, default in names_in(source):
            found[name] = found.get(name, True) and default
        for settings in settings_classes(module):
            for name, default in _fields(settings):
                found[name] = found.get(name, True) and default
    return found


def read_by_modules() -> dict[str, bool]:
    """The same for all modules but the kernel."""
    found: dict[str, bool] = {}
    for package in module_packages().values():
        for name, default in read_by(package.__name__).items():
            found[name] = found.get(name, True) and default
    return found


def read_by_sidecar() -> set[str]:
    """Every variable that the sign-in service reads."""
    source = (repo_root() / "apps/auth/src/config.ts").read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", source, flags=re.DOTALL)
    return set(re.findall(r'\benv(?:\.|,\s*")([A-Z][A-Z0-9_]+)', code))
