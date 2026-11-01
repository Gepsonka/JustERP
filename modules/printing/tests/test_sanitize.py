"""Preview HTML sanitizer tests (issue #51). Pure tests: no database.

The editor shows preview HTML in a sandboxed iframe; the sanitizer is the
second layer, stripping active and exfiltrating content so a pasted
hostile template degrades to inert text.
"""

from __future__ import annotations

from erp_printing.sanitize import PREVIEW_CSP, sanitize_preview_html


def test_clean_html_survives() -> None:
    html = '<div class="letter"><h1>Hi</h1><p>Total <strong>$5</strong></p></div>'
    assert sanitize_preview_html(html) == html


def test_script_dropped_with_content() -> None:
    out = sanitize_preview_html("<p>Hi</p><script>alert(1)</script><p>Bye</p>")
    assert out == "<p>Hi</p><p>Bye</p>"


def test_iframe_and_form_dropped() -> None:
    out = sanitize_preview_html('<iframe src="https://evil.example"></iframe><p>x</p>')
    assert "iframe" not in out
    out = sanitize_preview_html('<form action="/x"><input></form><p>x</p>')
    assert "form" not in out
    assert "<p>x</p>" in out


def test_event_handlers_stripped() -> None:
    out = sanitize_preview_html('<p onclick="alert(1)" style="color:red">Hi</p>')
    assert "onclick" not in out
    assert "color:red" in out


def test_javascript_urls_stripped() -> None:
    out = sanitize_preview_html('<a href="javascript:alert(1)">click</a>')
    assert "javascript" not in out
    assert ">click</a>" in out


def test_safe_links_survive() -> None:
    out = sanitize_preview_html('<a href="https://acme.example/inv">invoice</a>')
    assert "https://acme.example/inv" in out


def test_text_escaped_but_tags_kept() -> None:
    out = sanitize_preview_html("<p>a &lt; b &amp; c</p>")
    assert "a &lt; b &amp; c" in out


def test_style_block_url_stripped() -> None:
    out = sanitize_preview_html(
        "<style>.a { background: url(https://evil.example/pixel.gif); color: red; }</style>"
    )
    assert "evil.example" not in out
    assert "color: red" in out


def test_style_import_stripped() -> None:
    out = sanitize_preview_html(
        "<style>@import url(https://evil.example/x.css); .a { color: red; }</style>"
    )
    assert "evil.example" not in out


def test_img_data_urls_allowed() -> None:
    out = sanitize_preview_html('<img src="data:image/png;base64,iVBORw0KGgo=" alt="logo">')
    assert "data:image/png" in out


def test_img_external_src_survives_as_https() -> None:
    out = sanitize_preview_html('<img src="https://acme.example/logo.png">')
    assert "https://acme.example/logo.png" in out


def test_comments_stripped() -> None:
    out = sanitize_preview_html("<p>Hi</p><!-- track --><p>Bye</p>")
    assert "track" not in out


def test_preview_csp_is_restrictive() -> None:
    assert "default-src 'none'" in PREVIEW_CSP
    assert "script-src" not in PREVIEW_CSP


# ---------------------------------------------------------------------------
# PDF variant: nothing the typesetter resolves may reach the network or disk.
# ---------------------------------------------------------------------------

from erp_printing.sanitize import sanitize_pdf_html  # noqa: E402


def test_pdf_drops_link_base_and_meta() -> None:
    out = sanitize_pdf_html(
        '<head><meta charset="utf-8"><meta http-equiv="refresh" content="0;url=http://x/">'
        '<link rel="attachment" href="file:///etc/passwd">'
        '<link rel="stylesheet" href="https://x.example/a.css">'
        '<base href="http://x.example/"></head><p>Hi</p>'
    )
    assert "link" not in out
    assert "meta" not in out
    assert "base" not in out
    assert "file:///etc/passwd" not in out
    assert "<p>Hi</p>" in out


def test_pdf_img_keeps_only_data_uris() -> None:
    out = sanitize_pdf_html(
        '<img src="http://internal.example/logo.png" alt="lan">'
        '<img src="data:image/png;base64,iVBORw0KGgo=" alt="logo">'
        '<img src="file:///etc/passwd" alt="local">'
    )
    assert "internal.example" not in out
    assert "file:///etc/passwd" not in out
    assert "data:image/png;base64,iVBORw0KGgo=" in out


def test_pdf_style_strips_import_font_face_and_http_urls() -> None:
    out = sanitize_pdf_html(
        "<style>"
        "@import url(https://evil.example/x.css);"
        "@font-face { font-family: X; src: url(https://evil.example/x.woff2); }"
        ".a { background: url(http://evil.example/pixel.gif); color: red; }"
        ".b { background: url(data:image/png;base64,AAAA); color: blue; }"
        "</style><p>x</p>"
    )
    assert "evil.example" not in out
    assert "@font-face" not in out
    assert "color: red" in out
    assert "url(data:image/png;base64,AAAA)" in out
    assert "color: blue" in out


def test_pdf_keeps_safe_anchors_and_drops_javascript() -> None:
    out = sanitize_pdf_html(
        '<a href="https://acme.example/inv">invoice</a>'
        '<a href="javascript:alert(1)">x</a>'
        '<a href="file:///etc/passwd">y</a>'
    )
    assert "https://acme.example/inv" in out
    assert "javascript" not in out
    assert "file:///etc/passwd" not in out


def test_pdf_iframe_and_event_handlers_dropped() -> None:
    out = sanitize_pdf_html(
        '<iframe src="https://evil.example"></iframe><p onclick="alert(1)">Hi</p>'
    )
    assert "iframe" not in out
    assert "onclick" not in out
    assert "<p>Hi</p>" in out


def test_pdf_keeps_page_css() -> None:
    out = sanitize_pdf_html(
        "<style>@page { size: 210mm 297mm; margin: 15mm; }</style><p>x</p>"
    )
    assert "@page" in out
    assert "210mm" in out
