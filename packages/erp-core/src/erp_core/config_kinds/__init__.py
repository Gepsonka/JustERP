"""Configuration-kind interface (issue #224, ``ARCHITECTURE.md`` §9.11).

The kernel owns the kind contract and the registry; the export/plan/apply
engine lives in the optional ``config_as_code`` module. Kernel-owned
kinds (roles, profiles, customizations, settings, the enabled-modules
list) register here at import; a module contributes a kind for its own
objects through :attr:`Module.config_kinds
<erp_core.modules.registration.Module.config_kinds>`.
"""

from __future__ import annotations

from erp_core.config_kinds.canonical import canonicalize, hash_canonical
from erp_core.config_kinds.kinds import KERNEL_KINDS, register_kernel_kinds
from erp_core.config_kinds.model import ApplyContext, ConfigKind
from erp_core.config_kinds.registry import (
    config_kind_names,
    ensure_config_kind_contributions,
    get_config_kind,
    identify,
    iter_config_kinds,
    register_config_kind,
    registered_config_kinds,
    unregister_config_kind,
)
from erp_core.config_kinds.safety import (
    SECRET_ENV_PREFIXES,
    SECRET_REF_PREFIX,
    ConfigFileError,
    dump_yaml,
    load_yaml_document,
    read_kind_dir,
    resolve_secret,
)

__all__ = [
    "KERNEL_KINDS",
    "SECRET_ENV_PREFIXES",
    "SECRET_REF_PREFIX",
    "ApplyContext",
    "ConfigFileError",
    "ConfigKind",
    "canonicalize",
    "config_kind_names",
    "dump_yaml",
    "ensure_config_kind_contributions",
    "get_config_kind",
    "hash_canonical",
    "identify",
    "iter_config_kinds",
    "load_yaml_document",
    "read_kind_dir",
    "register_config_kind",
    "register_kernel_kinds",
    "registered_config_kinds",
    "resolve_secret",
    "unregister_config_kind",
]

register_kernel_kinds()
