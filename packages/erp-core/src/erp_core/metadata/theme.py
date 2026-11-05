"""Tenant theme validation: a Python port of ``packages/ui/src/theme/``.

The web editor validates with the TypeScript engine (``resolveTheme`` +
``checkContrast``); the API must reject what the editor rejects. This module
ports those two rules to pure Python (no new dependencies) so server-side
validation cannot drift: ``packages/ui/themes/vectors.json`` holds one shared
set of test vectors that BOTH the TypeScript tests and the Python tests run.

Only plain design tokens are accepted (hex colors, numeric lengths with
whitelisted units, strict box-shadows, plain font stacks). Anything else --
``url(``, ``expression(``, ``;``, ``{}``, comments, ``@import``, backslashes,
control characters -- is rejected, so a theme can never inject CSS. The CSS
itself is always built from the validated token table, never by concatenating
untrusted strings.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from erp_core import errors
from erp_core.errors import ValidationError

MODES = ("light", "dark")

_HEX = re.compile(r"^#(?:[0-9a-f]{3}|[0-9a-f]{6})$", re.IGNORECASE)
_ALIAS = re.compile(r"^\{([A-Za-z0-9][A-Za-z0-9_.-]*)\}$")
_LENGTH = re.compile(r"^(?:0|\d+(?:\.\d+)?(?:px|rem|em|%))$")
_NUMBER = re.compile(r"^\d+(?:\.\d+)?$")
# Shadows: lengths, hex colors and commas only; no var(), url() or functions.
_SHADOW = re.compile(
    r"^(?:none|(?:inset\s+)?(?:-?\d+(?:\.\d+)?(?:px)?\s+){2,4}"
    r"#[0-9a-f]{3,8}"
    r"(?:\s*,\s*(?:inset\s+)?(?:-?\d+(?:\.\d+)?(?:px)?\s+){2,4}#[0-9a-f]{3,8})*)$",
    re.IGNORECASE,
)
# Font stacks: names, quotes, commas, spaces and hyphens only.
_FONT_STACK = re.compile(r"^[A-Za-z0-9 ,\"'_-]{1,200}$")

_SCALAR_GROUPS = ("radius", "borderWidth", "spacing", "opacity")
_MAX_ALIAS_DEPTH = 8


@dataclass
class ThemeIssue:
    path: str
    message: str


@dataclass
class ContrastFailure:
    mode: str
    text: str
    on: str
    ratio: float
    min: float


@dataclass
class ResolvedTheme:
    id: str
    name: str
    colors: dict[str, dict[str, str]] = field(default_factory=dict)
    shadow: dict[str, dict[str, str]] = field(default_factory=dict)
    scalars: dict[str, str] = field(default_factory=dict)
    fonts: dict[str, str] = field(default_factory=dict)


def is_hex_color(value: object) -> bool:
    # Non-strings never reach a passing check: regex ``test`` in TypeScript
    # coerces, and every coercion of a non-string fails the hex grammar.
    return isinstance(value, str) and bool(_HEX.match(value))


def _channels(hex_color: str) -> tuple[float, float, float]:
    body = hex_color[1:]
    if len(body) == 3:
        body = "".join(c + c for c in body)
    out = []
    for i in (0, 2, 4):
        out.append(int(body[i : i + 2], 16) / 255)
    return (out[0], out[1], out[2])


def luminance(hex_color: str) -> float:
    """WCAG 2 relative luminance."""

    def linear(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = _channels(hex_color)
    return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b)


def contrast_ratio(a: str, b: str) -> float:
    """WCAG 2 contrast ratio between two hex colors, from 1 to 21."""
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def best_foreground(ground: str, candidates: list[str]) -> str:
    """Whichever of the candidates reads best on the ground."""
    best = candidates[0]
    for candidate in candidates[1:]:
        if contrast_ratio(candidate, ground) > contrast_ratio(best, ground):
            best = candidate
    return best


def _per_mode(value: str | dict[str, str]) -> dict[str, str]:
    if isinstance(value, str):
        return {"light": value, "dark": value}
    return dict(value)


def _resolve_aliases(colors: dict[str, str], mode: str, issues: list[ThemeIssue]) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in colors:
        value = colors[name] if isinstance(colors[name], str) else str(colors[name])
        depth = 0
        while True:
            alias = _ALIAS.match(value)
            if alias is None:
                break
            target = alias.group(1)
            nxt = colors.get(target)
            if nxt is None or depth >= _MAX_ALIAS_DEPTH:
                issues.append(
                    ThemeIssue(
                        path=f"colors.{name}.{mode}",
                        message=f"alias {{{target}}} does not resolve",
                    )
                )
                value = ""
                break
            value = nxt
            depth += 1
        if value and not is_hex_color(value):
            issues.append(
                ThemeIssue(
                    path=f"colors.{name}.{mode}",
                    message=f'"{value}" is not a hex color (#rgb or #rrggbb)',
                )
            )
        out[name] = value
    return out


def resolve_theme(base: dict[str, Any], override: dict[str, Any] | None) -> ResolvedTheme:
    """Merge a tenant override over its base and resolve every value.

    Raises :class:`ThemeValidationError` listing every invalid value or
    unknown token, so the editor and the API can report them all at once.
    Mirrors ``resolveTheme`` in ``packages/ui/src/theme/resolve.ts``.
    """
    issues: list[ThemeIssue] = []
    if override is not None and override.get("extends") != base["id"]:
        issues.append(
            ThemeIssue(
                path="extends",
                message=f'extends "{override.get("extends")}", expected "{base["id"]}"',
            )
        )
    override = override or {}

    base_colors: dict[str, Any] = base.get("colors", {})
    raw: dict[str, dict[str, str]] = {"light": {}, "dark": {}}
    for name, token in base_colors.items():
        raw["light"][name] = token["light"]
        raw["dark"][name] = token["dark"]
    override_colors: dict[str, Any] = override.get("colors", {}) or {}
    for name, value in override_colors.items():
        if name not in base_colors:
            issues.append(ThemeIssue(path=f"colors.{name}", message="unknown color token"))
            continue
        modes = _per_mode(value) if isinstance(value, (str, dict)) else {}
        for mode, v in modes.items():
            if mode in ("light", "dark"):
                raw[mode][name] = v
        # A recolored fill keeps readable text: pick the better of the base's
        # two candidates unless the user set it.
        fg = f"{name}-foreground"
        if fg in base_colors and fg not in override_colors:
            for mode in MODES:
                ground = raw[mode].get(name, "")
                if is_hex_color(ground):
                    raw[mode][fg] = best_foreground(
                        ground,
                        ["#ffffff", base_colors.get("foreground", {}).get("light", "#000000")],
                    )

    base_shadow: dict[str, Any] = base.get("shadow", {})
    shadow: dict[str, dict[str, str]] = {"light": {}, "dark": {}}
    for name, token in base_shadow.items():
        per = override.get("shadow", {}) or {}
        leaf = per.get(name, {})
        value = _per_mode(leaf) if isinstance(leaf, (str, dict)) else {}
        for mode in MODES:
            candidate = value.get(mode, token[mode])
            shadow[mode][name] = candidate if isinstance(candidate, str) else str(candidate)
    for name in override.get("shadow", {}) or {}:
        if name not in base_shadow:
            issues.append(ThemeIssue(path=f"shadow.{name}", message="unknown shadow token"))
    for mode in MODES:
        for name, value in shadow[mode].items():
            if not isinstance(value, str) or not _SHADOW.match(value):
                issues.append(
                    ThemeIssue(
                        path=f"shadow.{name}.{mode}",
                        message=f'"{value}" is not a plain box-shadow',
                    )
                )

    scalars: dict[str, str] = {}
    for group in _SCALAR_GROUPS:
        pattern = _NUMBER if group == "opacity" else _LENGTH
        kind = "number" if group == "opacity" else "length"
        group_base: dict[str, Any] = base.get(group, {})
        group_override: dict[str, Any] = override.get(group, {}) or {}
        for name, token in group_base.items():
            leaf = group_override.get(name, token["value"])
            scalars[name] = leaf if isinstance(leaf, str) else str(leaf)
        for name in group_override:
            if name not in group_base:
                issues.append(ThemeIssue(path=f"{group}.{name}", message=f"unknown {group} token"))
        for name in group_base:
            value = scalars.get(name, "")
            if not isinstance(value, str) or not pattern.match(value):
                issues.append(
                    ThemeIssue(
                        path=f"{group}.{name}",
                        message=f'"{value}" is not a valid {kind}',
                    )
                )

    base_fonts: dict[str, str] = base.get("fonts", {})
    override_fonts: dict[str, Any] = override.get("fonts", {}) or {}
    fonts = {**base_fonts}
    for name, stack in override_fonts.items():
        fonts[name] = stack if isinstance(stack, str) else str(stack)
    for name, stack in fonts.items():
        if name not in base_fonts:
            issues.append(ThemeIssue(path=f"fonts.{name}", message="unknown font token"))
        elif not isinstance(stack, str) or not _FONT_STACK.match(stack):
            issues.append(
                ThemeIssue(
                    path=f"fonts.{name}",
                    message="font stack may only hold names, quotes and commas",
                )
            )

    colors = {
        "light": _resolve_aliases(raw["light"], "light", issues),
        "dark": _resolve_aliases(raw["dark"], "dark", issues),
    }
    if issues:
        raise ThemeValidationError(issues)
    return ResolvedTheme(
        id=override.get("id", base["id"]),
        name=override.get("name", base["name"]),
        colors=colors,
        shadow=shadow,
        scalars=scalars,
        fonts=dict(fonts),
    )


def check_contrast(theme: ResolvedTheme, rules: list[dict[str, Any]]) -> list[ContrastFailure]:
    """Check every contrast rule; mirrors ``checkContrast`` in TypeScript."""
    failures: list[ContrastFailure] = []
    for mode in MODES:
        colors = theme.colors[mode]
        for rule in rules:
            for on in rule["on"]:
                text = colors.get(rule["text"], "")
                ground = colors.get(on, "")
                if not text or not ground:
                    continue
                ratio = contrast_ratio(text, ground)
                if ratio < rule["min"]:
                    failures.append(
                        ContrastFailure(
                            mode=mode,
                            text=rule["text"],
                            on=on,
                            ratio=ratio,
                            min=rule["min"],
                        )
                    )
    return failures


class ThemeValidationError(Exception):
    """resolve_theme failed; carries every issue at once."""

    def __init__(self, issues: list[ThemeIssue]) -> None:
        super().__init__("\n".join(f"{i.path}: {i.message}" for i in issues))
        self.issues = issues


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def load_base_theme() -> dict[str, Any]:
    """Load the built-in ``justerp`` theme (single source of truth)."""
    candidates = [
        _repo_root() / "packages" / "ui" / "themes" / "justerp.theme.json",
    ]
    for path in candidates:
        if not path.is_file():
            continue
        try:
            with path.open(encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError, UnicodeError) as exc:
            raise ThemeValidationError(
                [ThemeIssue(path="$", message=f"base theme is unreadable: {exc}")]
            ) from exc
        if not isinstance(data, dict):
            raise ThemeValidationError(
                [ThemeIssue(path="$", message="base theme is not an object")]
            )
        return data
    raise ThemeValidationError(
        [ThemeIssue(path="$", message="built-in justerp theme is not available")]
    )


def validate_theme_override(payload: Any) -> ResolvedTheme:
    """Validate a tenant theme override and return the resolved theme.

    Raises :class:`ValidationError` (mapped to HTTP 400) with one
    ``field_errors`` entry per problem, so the API returns every issue
    at once. Structural problems (wrong types) are reported before the
    token grammar and contrast rules run.
    """
    if not isinstance(payload, dict):
        raise ValidationError(
            "theme must be an object",
            path="theme",
            field_errors=[{"field": "theme", "message": "theme must be an object"}],
        )
    base = load_base_theme()
    structural: list[ThemeIssue] = []
    for group in ("colors", "radius", "borderWidth", "shadow", "spacing", "opacity", "fonts"):
        section = payload.get(group)
        if section is not None and not isinstance(section, dict):
            structural.append(
                ThemeIssue(path=group, message=f'"{group}" must be an object of tokens')
            )
    if structural:
        raise ValidationError(
            "theme has structural problems",
            path="theme",
            field_errors=[{"field": i.path, "message": i.message} for i in structural],
        )
    try:
        resolved = resolve_theme(base, payload)
    except ThemeValidationError as exc:
        raise ValidationError(
            "theme has invalid tokens",
            path="theme",
            field_errors=[{"field": i.path, "message": i.message} for i in exc.issues],
        ) from exc
    failures = check_contrast(resolved, base.get("contrast", []))
    if failures:
        raise ValidationError(
            "theme fails contrast rules",
            path="theme",
            field_errors=[
                {
                    "field": f"{f.mode}.{f.text}-on-{f.on}",
                    "message": (
                        f"{f.mode}: {f.text} on {f.on} is {f.ratio:.2f}:1, needs {f.min}:1"
                    ),
                }
                for f in failures
            ],
        ) from None
    return resolved


#: Token groups whose values vary per light/dark mode (issue #109).
#: A company layer merges per mode here, so a company can restyle dark
#: mode without touching light mode; every other group merges per token.
_MODE_GROUPS = ("colors", "shadow")

#: ``meta.customization`` target for the tenant theme row.
THEME_TARGET = "theme"

#: Prefix for company theme rows: ``theme/company/<company uuid>``.
COMPANY_THEME_PREFIX = "theme/company/"


def company_theme_target(company_id: str) -> str:
    """Customization target for one company's theme layer."""
    return f"{COMPANY_THEME_PREFIX}{company_id}"


def company_id_for_target(target: str) -> str | None:
    """Company uuid for a company theme target, else ``None``."""
    if not target.startswith(COMPANY_THEME_PREFIX):
        return None
    return target[len(COMPANY_THEME_PREFIX):] or None


def merge_theme_overrides(
    lower: dict[str, Any] | None, upper: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Layer a company override over the tenant override (issue #109).

    Token groups merge per token (per mode for colors/shadows), so a
    company layer with ``{"colors": {"primary": ...}}`` keeps every
    tenant token it does not touch. Identity (``id``/``name``/
    ``description``) comes from the upper layer when set, else the lower:
    a company without its own id inherits the tenant brand scope, so one
    ``<style>`` still carries the effective theme. ``None`` layers are
    skipped; two ``None`` layers merge to ``None`` (the built-in theme).
    """
    if lower is None:
        return dict(upper) if upper is not None else None
    if upper is None:
        return dict(lower)
    merged: dict[str, Any] = {}
    for key in ("id", "name", "description", "extends"):
        value = upper.get(key, lower.get(key))
        if value is not None:
            merged[key] = value
    for group in (
        "colors",
        "radius",
        "borderWidth",
        "shadow",
        "spacing",
        "opacity",
        "fonts",
    ):
        low_section = lower.get(group) or {}
        high_section = upper.get(group) or {}
        if not isinstance(low_section, dict) and not isinstance(high_section, dict):
            continue
        section: dict[str, Any] = {}
        if isinstance(low_section, dict):
            section.update(low_section)
        if isinstance(high_section, dict):
            if group in _MODE_GROUPS:
                for token, value in high_section.items():
                    base_value = section.get(token)
                    if (
                        isinstance(base_value, dict)
                        and isinstance(value, dict)
                    ):
                        section[token] = {**base_value, **value}
                    else:
                        section[token] = value
            else:
                section.update(high_section)
        if section:
            merged[group] = section
    return merged


def theme_layer_has_tokens(layer: dict[str, Any] | None) -> bool:
    """Whether a theme layer changes any token (identity alone is not a theme)."""
    if not layer:
        return False
    return any(
        isinstance(layer.get(group), dict) and bool(layer[group])
        for group in (
            "colors",
            "radius",
            "borderWidth",
            "shadow",
            "spacing",
            "opacity",
            "fonts",
        )
    )


#: Light-mode brand colors curated for print and email templates
#: (issue #109, §17.7): the letterhead set, not the whole token table.
BRAND_COLORS: tuple[str, ...] = (
    "primary",
    "primary-foreground",
    "highlight",
    "highlight-foreground",
)


def brand_tokens(
    tenant_layer: dict[str, Any] | None,
    company_layer: dict[str, Any] | None,
    *,
    company_id: str | None = None,
) -> dict[str, Any]:
    """Brand tokens for print and email templates (issue #109, §17.7).

    Merges the company layer over the tenant layer and returns the brand
    identity plus the light-mode letterhead colors. A corrupt stored
    layer degrades to the tenant theme (then the built-in theme) instead
    of raising — a bad theme row must never block a document or a
    notification — but an unreadable base theme still raises, exactly
    like the theme API: the whole tenant is broken then.
    """
    import logging

    merged = merge_theme_overrides(tenant_layer, company_layer)
    resolved = None
    if merged is not None:
        try:
            resolved = resolve_theme(load_base_theme(), merged)
        except (ThemeValidationError, errors.ValidationError):
            logging.getLogger(__name__).warning("print theme layer invalid; using tenant theme")
            try:
                resolved = (
                    resolve_theme(load_base_theme(), tenant_layer) if tenant_layer else None
                )
            except (ThemeValidationError, errors.ValidationError):
                resolved = None
    if resolved is None:
        resolved = resolve_theme(load_base_theme(), None)
    light = resolved.colors.get("light", {})
    return {
        "id": resolved.id,
        "name": resolved.name,
        "company_id": company_id,
        "colors": {token: light[token] for token in BRAND_COLORS if token in light},
    }


async def fetch_theme_layers(
    connection: Any,
    *,
    tenant_id: Any,
    company_id: Any | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Load the tenant and company theme layers for brand resolution.

    Returns ``(tenant_layer, company_layer)``; either is ``None`` when no
    row is stored (or the payload is not a mapping). Corrupt payloads
    read as absent — :func:`brand_tokens` degrades them — while the
    theme API itself reports them as server errors.
    """
    import json as _json

    async def layer(target: str) -> dict[str, Any] | None:
        try:
            row = await connection.fetchrow(
                "select payload from meta.customization"
                " where tenant_id = $1 and target = $2 and kind = 'theme'",
                tenant_id,
                target,
            )
        except Exception:
            return None
        if row is None:
            return None
        payload = row["payload"]
        if isinstance(payload, str):
            try:
                payload = _json.loads(payload)
            except ValueError:
                return None
        return dict(payload) if isinstance(payload, dict) else None

    tenant_layer = await layer(THEME_TARGET)
    company_layer: dict[str, Any] | None = None
    if company_id is not None:
        company_layer = await layer(company_theme_target(str(company_id)))
    return tenant_layer, company_layer


async def fetch_brand_asset(
    connection: Any,
    *,
    tenant_id: Any,
    kind: str,
    company_id: Any | None = None,
) -> dict[str, Any] | None:
    """Effective brand asset (issue #109): company row over tenant row.

    Returns ``{"media_type", "data", "company_id", "updated_at"}`` or
    ``None`` when neither scope stores the asset. ``data`` is raw bytes;
    callers encode (data URIs for print, bytes responses for the API).
    """
    for scope in ([str(company_id)] if company_id is not None else []) + [None]:
        try:
            if scope is None:
                row = await connection.fetchrow(
                    "select media_type, data, updated_at from core.tenant_asset"
                    " where tenant_id = $1 and kind = $2 and company_id is null",
                    tenant_id,
                    kind,
                )
            else:
                row = await connection.fetchrow(
                    "select media_type, data, updated_at from core.tenant_asset"
                    " where tenant_id = $1 and kind = $2 and company_id = $3",
                    tenant_id,
                    kind,
                    scope,
                )
        except Exception:
            return None
        if row is not None:
            return {
                "media_type": str(row["media_type"]),
                "data": bytes(row["data"]),
                "company_id": scope,
                "updated_at": row["updated_at"],
            }
    return None


def theme_to_css(resolved: ResolvedTheme) -> str:
    """Build the tenant ``<style>`` body from the validated token table.

    Mirrors ``themeToCss`` scoping: the built-in theme writes ``:root``; a
    tenant theme writes ``:root[data-brand="<id>"]`` so it can never leak to
    another tenant. The id is validated to the same grammar as TypeScript.
    """
    if not re.match(r"^[a-z0-9][a-z0-9-]{0,62}$", resolved.id):
        raise ThemeValidationError(
            [ThemeIssue(path="id", message="invalid theme id for CSS output")]
        )
    lines: list[str] = []
    is_default = resolved.id == "justerp"
    for mode in MODES:
        if is_default and mode == "light":
            selector = ":root"
        elif is_default:
            selector = ':root[data-theme="dark"]'
        else:
            selector = f':root[data-brand="{resolved.id}"]'
        block = [f"{selector} {{"]
        for name in sorted(resolved.colors[mode]):
            block.append(f"  --color-{name}: {resolved.colors[mode][name]};")
        for name in sorted(resolved.scalars):
            block.append(f"  --{name}: {resolved.scalars[name]};")
        for name in sorted(resolved.shadow[mode]):
            block.append(f"  --{name}: {resolved.shadow[mode][name]};")
        for name in sorted(resolved.fonts):
            block.append(f"  --font-{name}: {resolved.fonts[name]};")
        block.append("}")
        if mode == "dark" and not is_default:
            lines.append("@media (prefers-color-scheme: dark) {\n" + "\n".join(block) + "\n}")
            lines.append(
                f':root[data-brand="{resolved.id}"][data-theme="dark"] {{\n'
                + "\n".join(block[1:-1])
                + "\n}"
            )
        elif mode == "dark" and is_default:
            lines.append("@media (prefers-color-scheme: dark) {\n" + "\n".join(block) + "\n}")
        else:
            lines.append("\n".join(block))
    return "\n".join(lines) + "\n"
