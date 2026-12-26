"""The child that compiles and renders templates (:mod:`erp_printing.sandbox`).

One JSON request, one JSON answer: ``{"parts": [...]}``, or ``{"error",
"kind"}`` for a template that is at fault. There is no database, no engine and
no settings in here: the request carries the templates and the already
permission-checked snapshot.
"""

from __future__ import annotations

import json

from erp_core.child_side import Work, bare_package, serve


def _load() -> Work:
    bare_package("erp_printing", __file__)
    from erp_printing import sandbox

    def render(request: bytes) -> bytes:
        asked = json.loads(request)
        try:
            if asked["context"] is None:
                sandbox._validate_in_process(asked["templates"])
                parts = []
            else:
                parts = [
                    sandbox._render_in_process(
                        template, asked["context"], max_output=asked["max_output"]
                    )
                    for template in asked["templates"]
                ]
        except sandbox.TemplateSyntaxError as exc:
            answer = {"kind": "syntax", "error": str(exc)}
        except sandbox.TemplateSecurityError as exc:
            answer = {"kind": "security", "error": str(exc)}
        except sandbox.PrintTemplateError as exc:
            answer = {"kind": "render", "error": str(exc)}
        else:
            return json.dumps({"parts": parts}, ensure_ascii=False).encode(errors="replace")
        return json.dumps(answer).encode()

    return render


if __name__ == "__main__":
    serve(_load)
