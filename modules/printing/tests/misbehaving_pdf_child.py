"""A PDF child whose typesetter does what the name of the backend says."""

from __future__ import annotations

import importlib.util
import os
import signal
import sys

from erp_core.child_side import Work, bare_package, serve


class _Typesetter:
    def __init__(self, behaviour: str) -> None:
        self._behaviour = behaviour

    def render_pdf(self, html: str, _options: object) -> bytes:
        kept = []
        while self._behaviour in ("loops", "hoards"):
            if self._behaviour == "hoards":
                kept.append(bytearray(16 * 1024 * 1024))
        os.write(2, html.encode())
        if self._behaviour == "crashes":
            os.kill(os.getpid(), signal.SIGABRT)
        raise ValueError(f"cannot place {html}")


def _load() -> Work:
    package = importlib.util.find_spec("erp_printing")
    assert package is not None
    assert package.origin is not None
    bare_package("erp_printing", package.origin)
    from erp_printing import _pdf_child

    return _pdf_child.pdf_work(_Typesetter(sys.argv[2]))


if __name__ == "__main__":
    serve(_load)
