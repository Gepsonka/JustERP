"""UI-to-API contract test (issue #104, slice 1): nothing is UI-only.

Extracts every ``/api/v1/...`` URL the web client uses —
``packages/engine-web/src/api-client.ts`` (the typed client every view goes
through) plus any direct calls in ``apps/web/src`` — with the HTTP method of
each call, and checks that every one maps to a documented operation in the
committed static OpenAPI snapshot (method + path template). Placeholder
names are ignored (``${entity}`` matches ``{entity}``, ``:id`` matches
``{document_id}``); only the segment structure and the method must line up.

Deliberate exceptions live in ``apps/api/openapi/ui_allowlist.json`` with a
reason each; a stale entry (one that matches the snapshot again) fails, so
the allowlist can only shrink. Test doubles (``*.test.*``, ``test/``) are
never scanned: MSW handlers mirror the API on purpose and would hide gaps.

Limitations (documented, not silent): ``//`` and ``/* */`` comments are
stripped before scanning, so a commented-out URL is not checked; methods are
read from the nearest ``method: \"POST\"`` within the same call (default
``GET``).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
API_CLIENT = REPO_ROOT / "packages" / "engine-web" / "src" / "api-client.ts"
WEB_SRC = REPO_ROOT / "apps" / "web" / "src"
SNAPSHOT = REPO_ROOT / "apps" / "api" / "openapi" / "openapi.v1.json"
ALLOWLIST = REPO_ROOT / "apps" / "api" / "openapi" / "ui_allowlist.json"

_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")

_LITERAL = re.compile(r"""["'`]([^"'`]*?/api/v1[^"'`]*?)["'`]""")
_METHOD = re.compile(r"""method\s*:\s*["']([A-Z]+)["']""")
_CALL_START = re.compile(r"(request\s*<|fetch\s*\()")


def _strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return re.sub(r"//[^\n]*", "", text)


def _normalize(raw: str) -> str:
    """Cut one literal down to its path with ``{}`` placeholders."""
    start = raw.find("/api/v1")
    path = raw[start:]
    # Whole-segment interpolations first (``/${entity}/``); suffix builders
    # such as ``customizations${query}`` are not segments, so they survive
    # this pass and are cut below at the first remaining ``$`` or ``?``.
    path = re.sub(r"(?<=/)\$\{[A-Za-z_][A-Za-z0-9_]*\}", "{}", path)
    stop = len(path)
    for marker in ("?", "$", " ", "\n", "\t"):
        at = path.find(marker)
        if at != -1:
            stop = min(stop, at)
    path = path[:stop]
    # ':param' (MSW/router style) and '{name}' (OpenAPI/TS templates) unify.
    path = re.sub(r":([A-Za-z_][A-Za-z0-9_]*)", "{}", path)
    path = re.sub(r"\{[^}/]*\}", "{}", path)
    return path.rstrip("/") or "/"


def _method_after(text: str, at: int) -> str:
    """Method of the call holding the literal at ``at`` (default GET).

    Reads the nearest ``method: \"X\"`` before the next ``request<`` /
    ``fetch(`` call starts, within a small window: api-client calls declare
    the method in the options object right after the path.
    """
    window = text[at : at + 700]
    following = _CALL_START.search(window, 1)
    # A path built into a variable first (``const path = cond ? `/a` : `/b`;``)
    # is used by the call that follows the assignment: look past that call start.
    if following and re.search(r"(?:const|let|var)\s+\w+\s*=[^;(]*$", text[max(0, at - 200) : at]):
        following = _CALL_START.search(window, following.end())
    horizon = following.start() if following else len(window)
    match = _METHOD.search(window[:horizon])
    if match and match.group(1) in _METHODS:
        return match.group(1)
    return "GET"


def extract_ui_calls() -> list[tuple[str, str, str]]:
    """Every ``(method, path, source)`` the web client uses, deduplicated."""
    files = [API_CLIENT, *sorted(WEB_SRC.rglob("*.ts")), *sorted(WEB_SRC.rglob("*.tsx"))]
    calls: dict[tuple[str, str], str] = {}
    for path in files:
        if ".test." in path.name or "/test/" in path.as_posix():
            continue
        text = _strip_comments(path.read_text())
        for match in _LITERAL.finditer(text):
            normalized = _normalize(match.group(1))
            method = _method_after(text, match.start())
            calls.setdefault((method, normalized), path.name)
    return [(method, call_path, source) for (method, call_path), source in sorted(calls.items())]


def _snapshot_segments(path: str) -> list[str]:
    return [re.sub(r"\{[^}/]*\}", "{}", segment) for segment in path.split("/")]


def _matches(snapshot_path: str, ui_path: str) -> bool:
    expected = _snapshot_segments(snapshot_path)
    actual = ui_path.split("/")
    return len(expected) == len(actual) and all(
        want == "{}" or want == got for want, got in zip(expected, actual, strict=True)
    )


def test_every_ui_call_maps_to_a_documented_operation() -> None:
    spec = json.loads(SNAPSHOT.read_text())
    paths = spec.get("paths", {})
    assert isinstance(paths, dict) and paths, "snapshot has no paths"
    allowlist = json.loads(ALLOWLIST.read_text())
    allowed = {(entry["method"], entry["path"]) for entry in allowlist.get("allow", [])}

    uncovered: list[str] = []
    for method, ui_path, source in extract_ui_calls():
        documented = any(
            _matches(snapshot_path, ui_path) and isinstance(item, dict) and method.lower() in item
            for snapshot_path, item in paths.items()
        )
        if not documented and (method, ui_path) not in allowed:
            uncovered.append(f"{method} {ui_path} (from {source})")
    assert not uncovered, (
        "web client calls with no documented operation — add the endpoint to the API\n"
        "or justify it in apps/api/openapi/ui_allowlist.json:\n" + "\n".join(uncovered)
    )


def test_allowlist_entries_are_well_formed_and_needed() -> None:
    spec = json.loads(SNAPSHOT.read_text())
    paths = spec.get("paths", {})
    allowlist = json.loads(ALLOWLIST.read_text())
    assert isinstance(allowlist.get("allow", []), list)
    stale: list[str] = []
    for entry in allowlist.get("allow", []):
        assert set(entry) >= {"method", "path", "reason"}, f"malformed entry: {entry}"
        assert entry["method"] in _METHODS, f"bad method: {entry}"
        assert entry["reason"].strip(), f"missing reason: {entry}"
        documented = any(
            _matches(snapshot_path, entry["path"])
            and isinstance(item, dict)
            and entry["method"].lower() in item
            for snapshot_path, item in paths.items()
        )
        if documented:
            stale.append(f"{entry['method']} {entry['path']}")
    assert not stale, "allowlist entries now documented — remove them:\n" + "\n".join(stale)


def test_extractor_covers_the_known_client_surface() -> None:
    """The extractor must see the main call shapes, or it is silently blind."""
    calls = {(method, path) for method, path, _ in extract_ui_calls()}
    assert ("GET", "/api/v1/me") in calls
    assert ("POST", "/api/v1/session/switch-tenant") in calls
    assert ("GET", "/api/v1/resource/{}") in calls
    assert ("POST", "/api/v1/resource/{}") in calls
    assert ("PATCH", "/api/v1/resource/{}/{}") in calls
    assert ("PUT", "/api/v1/meta/theme") in calls
    assert ("DELETE", "/api/v1/meta/theme") in calls
    assert ("GET", "/api/v1/modules") in calls
    assert ("POST", "/api/v1/modules/{}/enable") in calls
