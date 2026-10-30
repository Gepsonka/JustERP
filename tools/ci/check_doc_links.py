"""Check internal documentation links (issue #87).

Validates relative links and ``#anchor`` targets in ``README.md``,
``ARCHITECTURE.md``, ``docs/**/*.md`` and ``skills/*.md``. Standard library
only, so it runs in CI before any dependency is installed.

Rules:

- Relative link targets must resolve to an existing file or directory
  (relative to the linking file; a leading ``/`` is relative to the repo
  root). Links inside fenced code blocks are ignored.
- ``#anchor`` targets (own file or ``path.md#anchor``) must match a heading
  in the target file (GitHub slug rules) or an explicit ``<a id>`` anchor.
- External URLs (``http(s)://`` and friends) are syntax-checked only: they
  must parse with a scheme and, for ``http(s)``, a host. No network access.

Usage: ``python3 tools/ci/check_doc_links.py`` (exit 1 on broken links).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]

LINK_RE = re.compile(r"!?\[[^\]]*\]\(\s*([^)\s]+)(?:\s+\"[^\"]*\")?\s*\)")
FENCE_RE = re.compile(r"^\s*(```|~~~)")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
HTML_ANCHOR_RE = re.compile(r'<a\s+(?:[^>]*?\s+)?(?:id|name)="([^"]+)"', re.IGNORECASE)
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")


def slugify(heading: str) -> str:
    """GitHub heading-anchor slug: lowercase, drop punctuation, spaces to dashes."""
    text = re.sub(r"<[^>]+>", "", heading).strip().lower()
    text = re.sub(r"[^\w\s-]", "", text, flags=re.UNICODE)
    return re.sub(r"\s+", "-", text)


def anchors_in(path: Path) -> set[str]:
    """Heading slugs plus explicit <a id/name> anchors in a Markdown file."""
    anchors: set[str] = set()
    in_fence = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
        if in_fence:
            continue
        match = HEADING_RE.match(line)
        if match:
            anchors.add(slugify(match.group(2)))
        anchors.update(HTML_ANCHOR_RE.findall(line))
    return anchors


def strip_code_blocks(text: str) -> str:
    """Remove fenced code blocks so example links are not checked."""
    out: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if not in_fence:
            out.append(line)
    return "\n".join(out)


def collect_files(root: Path = ROOT) -> list[Path]:
    """Every Markdown file covered by the check, in sorted order."""
    files = [root / "README.md", root / "ARCHITECTURE.md"]
    files += sorted((root / "docs").rglob("*.md"))
    files += sorted((root / "skills").glob("*.md"))
    return [f for f in files if f.is_file()]


def check_target(source: Path, raw: str, root: Path = ROOT) -> str | None:
    """Return an error message for a broken link target, or None if it is fine."""
    if SCHEME_RE.match(raw):
        parts = urlsplit(raw)
        if parts.scheme in ("http", "https") and not parts.netloc:
            return f"{source}: external URL has no host: {raw}"
        if not parts.scheme:
            return f"{source}: malformed URL: {raw}"
        return None
    path_part, _, anchor = raw.partition("#")
    target = (
        (root / path_part.lstrip("/")).resolve()
        if path_part.startswith("/")
        else (source.parent / path_part).resolve()
        if path_part
        else source.resolve()
    )
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return f"{source}: link escapes the repo: {raw}"
    if not target.exists():
        return f"{source}: target does not exist: {raw}"
    if anchor and target.suffix == ".md" and anchor not in anchors_in(target):
        return f"{source}: anchor #{anchor} not found in {target.name} ({raw})"
    return None


def check_file(source: Path, root: Path = ROOT) -> list[str]:
    """All broken-link errors in one file."""
    text = strip_code_blocks(source.read_text(encoding="utf-8"))
    errors = []
    for raw in LINK_RE.findall(text):
        error = check_target(source, raw, root)
        if error:
            errors.append(error)
    return errors


def check_all(root: Path = ROOT) -> list[str]:
    """All broken-link errors across every covered file."""
    errors = []
    for source in collect_files(root):
        errors.extend(check_file(source, root))
    return sorted(errors)


def main() -> int:
    errors = check_all()
    for error in errors:
        print(error)
    if errors:
        print(f"{len(errors)} broken link(s) in docs.")
        return 1
    files = collect_files()
    print(f"OK: {len(files)} file(s) checked, no broken links.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
