"""Allowlist HTML sanitizer for print previews (stdlib only).

The preview endpoint returns rendered HTML as JSON; the editor shows it
in a sandboxed ``<iframe sandbox="">`` (scripts never run there). This
module is the second layer: it strips everything a template should never
emit — scripts, event handlers, ``javascript:`` URLs, external
stylesheets, forms — so a pasted hostile template degrades to inert text
even outside the sandbox. No new dependency: ``html.parser`` plus strict
allow-lists of tags, attributes, and CSS.
"""

from __future__ import annotations

from html.parser import HTMLParser
from typing import Final

__all__ = ["PREVIEW_CSP", "sanitize_pdf_html", "sanitize_preview_html"]

#: Served as `<meta http-equiv>` inside preview HTML and documented for
#: the editor iframe: no scripts or plugins ever, inline styles only,
#: images from data URLs or https. The sandboxed iframe already blocks
#: scripts; this is defense in depth for embeddings that forget it.
PREVIEW_CSP: Final[str] = (
    "default-src 'none'; style-src 'unsafe-inline'; img-src data: https:; font-src data:;"
)

_ALLOWED_TAGS: Final[frozenset[str]] = frozenset(
    {
        "html",
        "head",
        "body",
        "meta",
        "title",
        "style",
        "div",
        "span",
        "p",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "table",
        "thead",
        "tbody",
        "tfoot",
        "tr",
        "td",
        "th",
        "caption",
        "colgroup",
        "col",
        "ul",
        "ol",
        "li",
        "dl",
        "dt",
        "dd",
        "br",
        "hr",
        "img",
        "a",
        "strong",
        "em",
        "b",
        "i",
        "u",
        "blockquote",
        "pre",
        "code",
        "section",
        "header",
        "footer",
        "article",
        "figure",
        "figcaption",
        "small",
        "sub",
        "sup",
        # Inline SVG from the allowlisted barcode/QR filters (slice 1):
        # static shapes only, no scripts or external refs.
        "svg",
        "g",
        "rect",
    }
)

#: Dropped entirely with their content (``script``, ``iframe``) versus
#: unwrapped (unknown inline tags keep their text).
_DROP_WITH_CONTENT: Final[frozenset[str]] = frozenset(
    {"script", "iframe", "object", "embed", "form", "input", "button", "link", "base", "noscript"}
)

#: Extra drops for the PDF path: ``meta`` (including ``http-equiv``
#: refresh/CSP, meaningless and risky for print) joins the preview set.
#: ``link``/``base`` (external stylesheets, file attachments) are already
#: dropped above — the PDF backend must never resolve them.
_PDF_EXTRA_DROPS: Final[frozenset[str]] = frozenset({"meta"})

#: Void elements never have an end tag: dropping them must not touch the
#: nesting depth, or everything after an ``<input>`` would vanish.
_VOID_ELEMENTS: Final[frozenset[str]] = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta"}
)

_ALLOWED_ATTRS: Final[dict[str, frozenset[str]]] = {
    "*": frozenset({"class", "style", "colspan", "rowspan", "align"}),
    "img": frozenset({"src", "alt", "width", "height"}),
    "a": frozenset({"href", "title"}),
    "td": frozenset({"colspan", "rowspan"}),
    "th": frozenset({"colspan", "rowspan"}),
    "col": frozenset({"span", "width"}),
    "table": frozenset({"width", "cellpadding", "cellspacing", "border"}),
    "svg": frozenset({"width", "height", "viewBox", "role", "aria-label", "xmlns"}),
    "rect": frozenset({"x", "y", "width", "height", "fill"}),
    "g": frozenset({"fill"}),
}

_SAFE_URL_SCHEMES: Final[frozenset[str]] = frozenset({"http", "https", "mailto"})


def _safe_url(value: str, *, allow_data_image: bool = False) -> bool:
    text = value.strip().lower()
    if text.startswith(("javascript:", "vbscript:", "data:text/html")):
        return False
    if allow_data_image and text.startswith("data:image/") and "," in text:
        return True
    if ":" not in text:
        # Relative references and anchors cannot exfiltrate or execute.
        return not text.startswith("//")
    scheme = text.split(":", 1)[0]
    return scheme in _SAFE_URL_SCHEMES


def _scrub_style(value: str) -> str:
    """Drop CSS exfiltration/execution vectors, keep the declarations."""
    lowered = value.lower()
    if "expression(" in lowered or "behavior:" in lowered or "@import" in lowered:
        return ""
    # `url(...)` can phone home (tracking pixels, SSRF-adjacent reads);
    # strip every declaration that carries one.
    declarations: list[str] = []
    for declaration in value.split(";"):
        if "url(" in declaration.lower():
            continue
        if declaration.strip():
            declarations.append(declaration.strip())
    return "; ".join(declarations)


def _is_data_url(value: str) -> bool:
    """Whether ``value`` is a ``data:`` URL (the only URL the PDF path keeps)."""
    return value.strip().lower().startswith("data:")


class _Sanitizer(HTMLParser):
    def __init__(self, *, for_pdf: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._drop_depth = 0
        self._for_pdf = for_pdf

    def _dropped(self, tag: str) -> bool:
        if tag in _DROP_WITH_CONTENT:
            return True
        return self._for_pdf and tag in _PDF_EXTRA_DROPS

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if self._dropped(tag):
            if tag not in _VOID_ELEMENTS:
                self._drop_depth += 1
            return
        if self._drop_depth:
            return
        if tag not in _ALLOWED_TAGS:
            return
        if tag == "style":
            self._parts.append("<style>")
            return
        allowed = _ALLOWED_ATTRS.get(tag, set()) | _ALLOWED_ATTRS["*"]
        cleaned: list[str] = []
        for name, value in attrs:
            name = name.lower()
            if name.startswith("on"):
                continue
            if name not in allowed:
                continue
            text = value or ""
            if name in ("href", "src") and not self._safe_link(tag, text):
                continue
            if name == "style":
                text = _scrub_style(text)
                if not text:
                    continue
            cleaned.append(f' {name}="{_escape_attr(text)}"')
        self._parts.append(f"<{tag}{''.join(cleaned)}>")

    def _safe_link(self, tag: str, text: str) -> bool:
        # PDF images resolve only as data: URIs (the fetcher enforces the
        # same rule at render time); links never fetch at render, so the
        # preview URL rules stand for them.
        if self._for_pdf and tag == "img":
            return _is_data_url(text)
        return _safe_url(text, allow_data_image=(tag == "img"))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self._dropped(tag):
            if self._drop_depth:
                self._drop_depth -= 1
            return
        if self._drop_depth:
            return
        if tag in _ALLOWED_TAGS and tag not in ("meta", "img", "br", "hr", "col"):
            self._parts.append(f"</{tag}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if not self._dropped(tag.lower()) and tag.lower() in _ALLOWED_TAGS:
            self.handle_endtag(tag)

    def handle_data(self, data: str) -> None:
        if self._drop_depth:
            return
        self._parts.append(_escape_text(data))

    def handle_comment(self, data: str) -> None:
        # Comments (conditional comments, tracking pixels) never survive.
        _ = data

    def result(self) -> str:
        return "".join(self._parts)


def _escape_text(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _escape_attr(text: str) -> str:
    return _escape_text(text).replace('"', "&quot;")


def _strip_at_rule(css: str, rule: str) -> str:
    """Remove ``@rule ...;`` statements (``@import``), paren- and quote-aware."""
    out: list[str] = []
    index = 0
    lowered = css.lower()
    while True:
        found = lowered.find(rule, index)
        if found < 0:
            out.append(css[index:])
            break
        out.append(css[index:found])
        pos = found + len(rule)
        depth = 0
        quote: str | None = None
        while pos < len(css):
            char = css[pos]
            if quote is not None:
                if char == quote:
                    quote = None
            elif char in ("'", '"'):
                quote = char
            elif char == "(":
                depth += 1
            elif char == ")":
                depth = max(0, depth - 1)
            elif char == ";" and depth == 0:
                pos += 1
                break
            pos += 1
        index = pos
    return "".join(out)


def _strip_font_face(css: str) -> str:
    """Remove ``@font-face`` blocks: web fonts fetch at render time."""
    out: list[str] = []
    index = 0
    lowered = css.lower()
    while True:
        found = lowered.find("@font-face", index)
        if found < 0:
            out.append(css[index:])
            break
        out.append(css[index:found])
        open_brace = css.find("{", found)
        if open_brace < 0:
            break
        depth = 1
        pos = open_brace + 1
        while pos < len(css) and depth:
            if css[pos] == "{":
                depth += 1
            elif css[pos] == "}":
                depth -= 1
            pos += 1
        index = pos
    return "".join(out)


def _scrub_style_block(css: str, *, for_pdf: bool = False) -> str:
    """Strip ``@import`` and ``url(...)`` from a `<style>` block.

    The PDF variant additionally strips ``@font-face`` and keeps only
    ``data:`` URLs: every other ``url()`` would make the renderer fetch
    at print time (the deny-all fetcher is the backstop).
    """
    css = _strip_at_rule(css, "@import")
    if for_pdf and "@font-face" in css.lower():
        css = _strip_font_face(css)
    out: list[str] = []
    remainder = css
    while True:
        index = remainder.lower().find("url(")
        if index < 0:
            out.append(remainder)
            break
        # Find the balanced end of url(...).
        depth = 1
        pos = index + 4
        while pos < len(remainder) and depth:
            if remainder[pos] == "(":
                depth += 1
            elif remainder[pos] == ")":
                depth -= 1
            pos += 1
        inner = remainder[index + 4 : pos - 1].strip().strip("\"'")
        if for_pdf and _is_data_url(inner):
            out.append(remainder[:pos])
        else:
            out.append(remainder[:index])
        remainder = remainder[pos:]
    return "".join(out)


def _sanitize(html: str, *, for_pdf: bool) -> str:
    parser = _Sanitizer(for_pdf=for_pdf)
    parser.feed(html)
    parser.close()
    cleaned = parser.result()
    # `<style>` bodies bypass the text escaper (they are raw CSS), so
    # scrub them separately after parsing.
    parts = cleaned.split("<style>")
    for index in range(1, len(parts)):
        head, sep, tail = parts[index].partition("</style>")
        parts[index] = _scrub_style_block(head, for_pdf=for_pdf) + sep + tail
    return "<style>".join(parts)


def sanitize_preview_html(html: str) -> str:
    """Strip active and exfiltrating content from rendered preview HTML."""
    return _sanitize(html, for_pdf=False)


def sanitize_pdf_html(html: str) -> str:
    """Scrub rendered HTML before it reaches the PDF backend.

    Stricter than the preview: ``meta``/``link``/``base`` go entirely
    (no http-equiv, no external stylesheets, no file attachments),
    ``@font-face`` and non-``data:`` ``url()`` are stripped from style
    blocks, and ``img src`` keeps only ``data:`` URIs. The deny-all URL
    fetcher enforces the same rule at render time; this is the first
    layer, so hostile markup degrades before the typesetter sees it.
    """
    return _sanitize(html, for_pdf=True)
