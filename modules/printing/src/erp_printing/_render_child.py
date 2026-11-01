"""Render worker child: compile and render ONE template with limits.

The parent (:mod:`erp_printing.sandbox`) spawns ``sys.executable -I
<this file>`` and speaks one JSON request on stdin, one JSON response on
stdout. This file must import nothing but the standard library, jinja2,
and the sibling ``sandbox.py`` — loaded by path below, so the
``erp_printing`` package ``__init__`` (and with it the API, the engine,
and settings) never loads in here. There is deliberately no DB, no
network, no engine, and no settings access: the request carries the
template and the already permission-checked snapshot.

Resource limits (CPU, address space, file size) are applied after the
request parses and before Jinja compiles, so even compile-time bombs die
here instead of in the parent. Best effort per limit and platform: a
limit the OS refuses is skipped, the wall-clock kill in the parent is
the backstop that always holds.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from typing import Any, Final

#: Largest stdin request accepted (template + snapshot + JSON slack).
_REQUEST_CAP: Final[int] = 2_000_000


def _load_sandbox() -> Any:
    """Load the sibling ``sandbox.py`` by path, outside the package."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sandbox.py")
    spec = importlib.util.spec_from_file_location("erp_printing_sandbox_isolated", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load sandbox module from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _apply_limits(cpu_seconds: int, memory_bytes: int) -> None:
    """Clamp CPU, address space, and file size (each best effort)."""
    try:
        import resource
    except ImportError:
        return
    for limit, value in (
        (getattr(resource, "RLIMIT_CPU", None), (cpu_seconds, cpu_seconds)),
        (getattr(resource, "RLIMIT_AS", None), (memory_bytes, memory_bytes)),
        (getattr(resource, "RLIMIT_FSIZE", None), (64 * 1024 * 1024, 64 * 1024 * 1024)),
    ):
        if limit is None:
            continue
        try:
            resource.setrlimit(limit, value)
        except (OSError, ValueError):
            continue


def _respond(response: dict[str, Any]) -> int:
    sys.stdout.write(json.dumps(response))
    sys.stdout.flush()
    return 0


def main() -> int:
    raw = sys.stdin.buffer.read(_REQUEST_CAP + 1)
    if len(raw) > _REQUEST_CAP:
        return _respond({"ok": False, "kind": "render", "error": "render request too large"})
    try:
        request = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _respond({"ok": False, "kind": "render", "error": "malformed render request"})
    if not isinstance(request, dict):
        return _respond({"ok": False, "kind": "render", "error": "malformed render request"})

    try:
        cpu_seconds = max(1, int(request.get("cpu_seconds", 20)))
    except (TypeError, ValueError):
        cpu_seconds = 20
    try:
        memory_bytes = max(64 * 1024 * 1024, int(request.get("memory_bytes", 512 * 1024 * 1024)))
    except (TypeError, ValueError):
        memory_bytes = 512 * 1024 * 1024
    _apply_limits(cpu_seconds, memory_bytes)

    try:
        sandbox = _load_sandbox()
    except Exception as exc:
        return _respond({"ok": False, "kind": "render", "error": f"cannot load sandbox: {exc}"})

    mode = request.get("mode", "render")
    try:
        max_output = max(1, int(request.get("max_output", 1_000_000)))
    except (TypeError, ValueError):
        max_output = 1_000_000

    try:
        if mode == "validate":
            templates = request.get("templates", [])
            if not isinstance(templates, list):
                raise sandbox.TemplateSyntaxError("validate needs a templates list")
            sandbox._validate_in_process([str(item) for item in templates])
            return _respond({"ok": True})
        if mode != "render":
            raise sandbox.TemplateRenderError(f"unknown render mode {mode!r}")
        template = request.get("template", "")
        context = request.get("context", {})
        if not isinstance(template, str) or not isinstance(context, dict):
            raise sandbox.TemplateRenderError("render needs a template string and context object")
        html = sandbox._render_in_process(template, context, max_output=max_output)
        return _respond({"ok": True, "html": html})
    except sandbox.TemplateSyntaxError as exc:
        return _respond({"ok": False, "kind": "syntax", "error": str(exc)})
    except sandbox.TemplateSecurityError as exc:
        return _respond({"ok": False, "kind": "security", "error": str(exc)})
    except MemoryError:
        return _respond(
            {
                "ok": False,
                "kind": "render",
                "error": "template render exceeded its memory budget and was stopped",
            }
        )
    except sandbox.PrintTemplateError as exc:
        return _respond({"ok": False, "kind": "render", "error": str(exc)})
    except Exception as exc:
        return _respond(
            {"ok": False, "kind": "render", "error": f"template failed to render: {exc}"}
        )


if __name__ == "__main__":
    raise SystemExit(main())
