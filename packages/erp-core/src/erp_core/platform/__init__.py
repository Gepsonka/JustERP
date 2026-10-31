"""Platform operations shared by the API and the CLI (issue #104 slice 2, #83).

The platform API (``erp_api.platform``) and the operator CLI
(``erp modules install|upgrade``, ``erp tenant ...``) must never diverge:
the same dependency closure, the same migration + metadata-sync engine,
and the same tenant enable/disable plans. This package holds those shared
pieces so both callers plan through one place.

Only pure planning plus owner-connection helpers live here — never HTTP,
never Supabase Auth calls, never passwords. The API adds auth, jobs, and
progress reporting; the CLI adds terminal output.
"""

from __future__ import annotations

from typing import Final

#: Advisory lock serializing platform module operations (install, upgrade,
#: uninstall) per database. Distinct from the migration installer lock
#: (``MIGRATION_LOCK_KEY = 939407``) and the worker scheduler leadership
#: key (``SCHEDULER_LOCK_KEY = 939472``): the platform lock guards the
#: whole job (one module operation at a time), the migration lock guards
#: each module's ledger inside it.
PLATFORM_MODULE_LOCK_KEY: Final[int] = 939408

#: Module names are filesystem directories, manifest keys, and (in DDL)
#: identifier parts: lowercase letter first, then lowercase alphanumerics
#: and underscores. Checked before any name reaches the filesystem or SQL.
_VALID_MODULE_CHARS: Final = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")


def is_valid_module_name(name: object) -> bool:
    """Whether ``name`` is a well-formed module name (whitelist, no I/O)."""
    return (
        isinstance(name, str)
        and bool(name)
        and name[0] in "abcdefghijklmnopqrstuvwxyz"
        and all(ch in _VALID_MODULE_CHARS for ch in name)
    )


__all__ = ["PLATFORM_MODULE_LOCK_KEY", "is_valid_module_name"]
