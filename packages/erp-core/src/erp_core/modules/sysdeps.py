"""Host capability probes shared by features, installs and backends.

``python_import_available`` does a real import rather than a spec lookup:
native extension bindings can raise ``OSError`` at import time when their
system library is missing, so a spec that merely exists would wrongly
report the capability as available. ``system_library_available`` checks a
shared library name via ``ctypes.util.find_library``. Both are pure
process-local checks with no I/O beyond the loader and ``ldconfig``.
"""

from __future__ import annotations

import ctypes.util
import importlib.util

__all__ = ["python_import_available", "system_library_available"]


def python_import_available(name: str) -> bool:
    """Whether ``import name`` succeeds in this process.

    Any import failure counts as unavailable, including the ``OSError`` a
    binding package raises when its system library is missing. An empty
    name is never available.
    """
    if not isinstance(name, str) or not name:
        return False
    try:
        importlib.import_module(name)
    except Exception:
        return False
    return True


def system_library_available(name: str) -> bool:
    """Whether shared library ``name`` resolves via ``ctypes.util.find_library``."""
    if not isinstance(name, str) or not name:
        return False
    try:
        return ctypes.util.find_library(name) is not None
    except Exception:
        return False
