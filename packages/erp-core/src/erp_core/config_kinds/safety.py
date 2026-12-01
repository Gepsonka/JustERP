"""Safe YAML handling for untrusted configuration files (issue #106).

The config file is untrusted input: exports move between deployments and
may be hand-edited, so loading uses YAML safe loading only, with size and
depth limits plus a ban on anchors and aliases (the classic billion-laughs
bomb). Values are still validated by each kind's normal validators after
loading — this module only makes parsing itself safe. Secret values are
never part of any document handled here (webhooks carry ``secret_ref``
references; see :mod:`erp_core.config_kinds.kinds`).
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

import yaml

from erp_core import errors

__all__ = [
    "MAX_CONFIG_BYTES",
    "MAX_DEPTH",
    "MAX_FILE_BYTES",
    "MAX_NODES",
    "SECRET_ENV_PREFIXES",
    "SECRET_REF_PREFIX",
    "ConfigFileError",
    "dump_yaml",
    "load_yaml_document",
    "read_kind_dir",
    "resolve_secret",
]

#: Largest single YAML file accepted (per-file bomb guard).
MAX_FILE_BYTES: Final = 1_000_000

#: Largest total across a whole export directory.
MAX_CONFIG_BYTES: Final = 5_000_000

#: Deepest nesting accepted in a loaded document.
MAX_DEPTH: Final = 50

#: Secret reference prefix. A webhook item carries e.g.
#: ``secret_ref: "env:WEBHOOK_SECRET_ORDERS_HOOK"``: the name of an
#: environment variable on the **target** that holds the signing secret.
#: The value is resolved at plan time (missing or empty fails the plan)
#: and never appears in any export, plan, report, log or error message.
SECRET_REF_PREFIX: Final = "env:"  # noqa: S105 not a secret: a constant label

_ENV_VAR: Final = re.compile(r"^[A-Z_][A-Z0-9_]*$")

#: Environment variables a secret reference may name. The reference is resolved from the PROCESS
#: environment, which on a hosted multi-tenant service holds platform secrets (the database URL,
#: service keys, the Fernet key that encrypts every tenant's webhook secrets). A Tenant Admin
#: applying a configuration must not be able to point a webhook's signing secret at one of them,
#: since the HMAC signatures would let them guess a weak value offline. Only variables under these
#: prefixes resolve; explicit values (the CLI ``--secret`` map, the API request body) are
#: unrestricted because the caller supplies them. A kind with its own secrets passes its prefixes.
SECRET_ENV_PREFIXES: Final = ("WEBHOOK_SECRET_",)

#: Most nodes (mappings, lists, scalars) accepted in one document.
MAX_NODES: Final = 100_000


class ConfigFileError(ValueError):
    """A config file that is unsafe or unreadable (always a 400, never a 500)."""


class _NoAliasLoader(yaml.SafeLoader):  # type: ignore[misc]
    """Safe loading that rejects anchors and aliases outright."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        if self.check_event(yaml.events.AliasEvent):
            raise ConfigFileError("YAML anchors and aliases are not allowed in config files")
        node = super().compose_node(parent, index)
        self._node_count = getattr(self, "_node_count", 0) + 1
        if self._node_count > MAX_NODES:
            raise ConfigFileError(f"config document exceeds {MAX_NODES} nodes")
        return node


def _check_depth(document: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise ConfigFileError(f"config document nests deeper than {MAX_DEPTH} levels")
    if isinstance(document, dict):
        for value in document.values():
            _check_depth(value, depth + 1)
    elif isinstance(document, list):
        for value in document:
            _check_depth(value, depth + 1)


def load_yaml_document(path: Path) -> Any:
    """Load one YAML file with the bomb guards above (safe loading only)."""
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise ConfigFileError(f"cannot read config file {path.name}: {exc}") from exc
    if size > MAX_FILE_BYTES:
        raise ConfigFileError(f"config file {path.name} exceeds {MAX_FILE_BYTES} bytes")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ConfigFileError(f"cannot read config file {path.name}: {exc}") from exc
    try:
        document = yaml.load(raw, Loader=_NoAliasLoader)  # noqa: S506 _NoAliasLoader is a SafeLoader subclass that also rejects aliases
    except ConfigFileError:
        raise
    except yaml.YAMLError as exc:
        raise ConfigFileError(f"config file {path.name} is not valid YAML: {exc}") from exc
    _check_depth(document)
    return document


def dump_yaml(document: Any) -> str:
    """Serialize one document deterministically (sorted keys, block style)."""
    rendered: str = yaml.safe_dump(
        document, sort_keys=True, default_flow_style=False, allow_unicode=True
    )
    return rendered


def _check_secret_ref_format(ref: Any, env_prefixes: tuple[str, ...]) -> str:
    """Validate the reference syntax (``env:VAR_NAME``) and namespace; returns the variable."""
    if not isinstance(ref, str) or not ref.startswith(SECRET_REF_PREFIX):
        raise errors.ValidationError(
            f"webhook secret_ref must look like 'env:VAR_NAME', got {ref!r}",
            field_errors=[{"field": "secret_ref", "message": "expected 'env:VAR_NAME'"}],
        )
    variable = ref[len(SECRET_REF_PREFIX) :]
    if _ENV_VAR.match(variable) is None:
        raise errors.ValidationError(
            f"webhook secret_ref names an invalid variable {variable!r}",
            field_errors=[{"field": "secret_ref", "message": "must be a valid variable name"}],
        )
    if not variable.startswith(env_prefixes):
        allowed = " or ".join(f"'{prefix}'" for prefix in env_prefixes)
        raise errors.ValidationError(
            f"secret_ref variable {variable!r} is not allowed: names must start with {allowed}",
            field_errors=[
                {"field": "secret_ref", "message": f"variable name must start with {allowed}"}
            ],
        )
    return variable


def resolve_secret(
    ref: str,
    explicit: Mapping[str, str] | None,
    *,
    env_prefixes: tuple[str, ...] = SECRET_ENV_PREFIXES,
) -> str | None:
    """Resolve a secret reference without ever logging the value.

    The variable name must start with one of ``env_prefixes`` (platform secrets in the process
    environment are out of reach). Explicit values (the CLI ``--secret`` map, the API caller) win
    over the process environment. Returns ``None`` when the variable is missing or empty: the
    planner turns that into a blocking error, so apply never runs with an unresolvable reference.
    """
    variable = _check_secret_ref_format(ref, env_prefixes)
    if explicit is not None and variable in explicit and explicit[variable]:
        return explicit[variable]
    value = os.environ.get(variable)
    return value or None


def read_kind_dir(directory: Path, *, allowed: frozenset[str]) -> dict[str, Any]:
    """Read an export directory without path traversal (issue #106 §5).

    Only ``allowed`` file names inside ``directory`` are ever opened: the
    names come from the kind registry, never from the request, so a
    malicious ``../`` entry cannot escape. Unknown ``*.yaml`` files are
    ignored (forward compatibility); the total size is bounded.
    """
    resolved = directory.resolve()
    if not resolved.is_dir():
        raise ConfigFileError(f"config directory {directory} does not exist")
    documents: dict[str, Any] = {}
    total = 0
    for name in sorted(allowed):
        candidate = (resolved / name).resolve()
        if candidate.parent != resolved or not candidate.is_file():
            continue
        total += candidate.stat().st_size
        if total > MAX_CONFIG_BYTES:
            raise ConfigFileError(f"config directory exceeds {MAX_CONFIG_BYTES} bytes in total")
        documents[name] = load_yaml_document(candidate)
    return documents
