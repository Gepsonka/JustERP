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
import logging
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
# Font stacks: names, quotes, commas, spaces and hyphens only. Quotes
# must pair up: a stray `"` would leave a broken `font-family` behind.
_FONT_STACK = re.compile(r"^[A-Za-z0-9 ,\"'_-]{1,200}$")
# Theme ids scope CSS selectors (`:root[data-brand="<id>"]`); anything
# else could break out of the stylesheet.
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")

#: Every top-level key a theme override may carry (issue #109). Anything
#: else is a 400 naming the key, so typos never silently do nothing.
#: ``$schema`` is file metadata (the JSON schema pointer in committed
#: theme files), not a token: both engines ignore it.
_THEME_KEYS = frozenset(
    {
        "id",
        "name",
        "description",
        "extends",
        "colors",
        "radius",
        "borderWidth",
        "shadow",
        "spacing",
        "opacity",
        "fonts",
    }
)

#: Identity size caps: a 5 MB name is echoed to every user at boot.
_MAX_NAME_LENGTH = 200
_MAX_DESCRIPTION_LENGTH = 2000

_SCALAR_GROUPS = ("radius", "borderWidth", "spacing", "opacity")
_MAX_ALIAS_DEPTH = 8


@dataclass
class ThemeIssue:
    """One validation problem in a theme document."""

    path: str
    message: str


@dataclass
class ContrastFailure:
    """A token pair whose contrast is below the required ratio."""

    mode: str
    text: str
    on: str
    ratio: float
    min: float


@dataclass
class ResolvedTheme:
    """A theme with every layer merged and every token resolved."""

    id: str
    name: str
    colors: dict[str, dict[str, str]] = field(default_factory=dict)
    shadow: dict[str, dict[str, str]] = field(default_factory=dict)
    scalars: dict[str, str] = field(default_factory=dict)
    fonts: dict[str, str] = field(default_factory=dict)


def is_hex_color(value: object) -> bool:
    """Whether ``value`` is a ``#rgb`` or ``#rrggbb`` colour string."""
    # Non-strings never reach a passing check: regex ``test`` in TypeScript
    # coerces, and every coercion of a non-string fails the hex grammar.
    return isinstance(value, str) and bool(_HEX.fullmatch(value))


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
            alias = _ALIAS.fullmatch(value)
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
    has_override = override is not None
    override = override or {}
    for key in override:
        if key == "$schema":
            continue
        if key not in _THEME_KEYS:
            issues.append(ThemeIssue(path=str(key), message=f"unknown theme key {key!r}"))
    identity = _check_identity(override, base, issues)
    if has_override and override.get("extends") != base["id"]:
        issues.append(
            ThemeIssue(
                path="extends",
                message=f'extends "{override.get("extends")}", expected "{base["id"]}"',
            )
        )

    base_colors: dict[str, Any] = base.get("colors", {})
    raw: dict[str, dict[str, str]] = {"light": {}, "dark": {}}
    for name, token in base_colors.items():
        raw["light"][name] = token["light"]
        raw["dark"][name] = token["dark"]
    override_colors: dict[str, Any] = _mapping_section(override, "colors", issues)
    for name, value in override_colors.items():
        if name not in base_colors:
            issues.append(ThemeIssue(path=f"colors.{name}", message="unknown color token"))
            continue
        if value is None:
            continue  # explicit null means absent, like an unset token
        modes = _per_mode(value) if isinstance(value, (str, dict)) else {}
        for mode, v in modes.items():
            if mode in ("light", "dark") and isinstance(v, str):
                raw[mode][name] = v
            elif mode in ("light", "dark"):
                issues.append(
                    ThemeIssue(
                        path=f"colors.{name}.{mode}",
                        message=f'"{v}" is not a hex color (#rgb or #rrggbb)',
                    )
                )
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
    override_shadow: dict[str, Any] = _mapping_section(override, "shadow", issues)
    for name, token in base_shadow.items():
        leaf = override_shadow.get(name, {})
        if leaf is None:
            leaf = {}
        value = _per_mode(leaf) if isinstance(leaf, (str, dict)) else {}
        for mode in MODES:
            candidate = value.get(mode, token[mode])
            if candidate is None:
                candidate = token[mode]
            shadow[mode][name] = candidate if isinstance(candidate, str) else str(candidate)
    for name in override_shadow:
        if name not in base_shadow:
            issues.append(ThemeIssue(path=f"shadow.{name}", message="unknown shadow token"))
    for mode in MODES:
        for name, value in shadow[mode].items():
            if not isinstance(value, str) or not _SHADOW.fullmatch(value):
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
        group_override: dict[str, Any] = _mapping_section(override, group, issues)
        for name, token in group_base.items():
            leaf = group_override.get(name, token["value"])
            if leaf is None:
                leaf = token["value"]
            scalars[name] = leaf if isinstance(leaf, str) else str(leaf)
        for name in group_override:
            if name not in group_base:
                issues.append(ThemeIssue(path=f"{group}.{name}", message=f"unknown {group} token"))
        for name in group_base:
            value = scalars.get(name, "")
            if not isinstance(value, str) or not pattern.fullmatch(value):
                issues.append(
                    ThemeIssue(
                        path=f"{group}.{name}",
                        message=f'"{value}" is not a valid {kind}',
                    )
                )

    base_fonts: dict[str, str] = base.get("fonts", {})
    override_fonts: dict[str, Any] = _mapping_section(override, "fonts", issues)
    fonts = {**base_fonts}
    for name, stack in override_fonts.items():
        if stack is None:
            continue  # explicit null means absent, like an unset token
        fonts[name] = stack if isinstance(stack, str) else str(stack)
    for name, stack in fonts.items():
        if name not in base_fonts:
            issues.append(ThemeIssue(path=f"fonts.{name}", message="unknown font token"))
        elif not isinstance(stack, str) or not _FONT_STACK.fullmatch(stack):
            issues.append(
                ThemeIssue(
                    path=f"fonts.{name}",
                    message="font stack may only hold names, quotes and commas",
                )
            )
        elif stack.count('"') % 2 or stack.count("'") % 2:
            issues.append(
                ThemeIssue(
                    path=f"fonts.{name}",
                    message="font stack quotes must pair up",
                )
            )

    colors = {
        "light": _resolve_aliases(raw["light"], "light", issues),
        "dark": _resolve_aliases(raw["dark"], "dark", issues),
    }
    if issues:
        raise ThemeValidationError(issues)
    return ResolvedTheme(
        id=identity["id"],
        name=identity["name"],
        colors=colors,
        shadow=shadow,
        scalars=scalars,
        fonts=dict(fonts),
    )


_KNOWN_GROUPS = frozenset(
    {"colors", "radius", "borderWidth", "shadow", "spacing", "opacity", "fonts"}
)


def _mapping_section(
    override: dict[str, Any], group: str, issues: list[ThemeIssue]
) -> dict[str, Any]:
    """One token group of an override, or ``{}`` with an issue.

    A non-object group (a list, a string, a number) is a 400 naming the
    group, never a crash: ``dict(list)`` and ``.items()`` below would
    raise ``TypeError`` on it.
    """
    section = override.get(group, {})
    if section is None:
        return {}
    if not isinstance(section, dict):
        issues.append(ThemeIssue(path=group, message=f'"{group}" must be an object of tokens'))
        return {}
    return section


def _check_identity(
    override: dict[str, Any], base: dict[str, Any], issues: list[ThemeIssue]
) -> dict[str, str]:
    """Validate ``id``/``name``/``description``; fall back to the base.

    Identity problems are 400s naming the field (a 5 MB name is echoed
    to every user at boot; a newline id breaks out of the CSS
    selector). Falling back keeps resolution running so token issues
    are reported in the same pass instead of hiding behind the first
    identity error. Explicit ``None`` counts as absent.
    """
    raw_id = override.get("id")
    if raw_id is None:
        theme_id = base["id"]
    elif not isinstance(raw_id, str) or not _ID.fullmatch(raw_id):
        issues.append(
            ThemeIssue(
                path="id",
                message="id must be 1-63 lowercase letters, digits and hyphens",
            )
        )
        theme_id = base["id"]
    else:
        theme_id = raw_id
    raw_name = override.get("name")
    if raw_name is None:
        theme_name = base["name"]
    elif not isinstance(raw_name, str) or not 1 <= len(raw_name) <= _MAX_NAME_LENGTH:
        issues.append(
            ThemeIssue(
                path="name",
                message=f"name must be 1-{_MAX_NAME_LENGTH} characters of text",
            )
        )
        theme_name = base["name"]
    else:
        theme_name = raw_name
    raw_description = override.get("description")
    if raw_description is not None and (
        not isinstance(raw_description, str) or len(raw_description) > _MAX_DESCRIPTION_LENGTH
    ):
        issues.append(
            ThemeIssue(
                path="description",
                message=f"description must be at most {_MAX_DESCRIPTION_LENGTH} characters",
            )
        )
    return {"id": theme_id, "name": theme_name}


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
    at once: identity, token grammar and contrast rules run in one pass.
    """
    if not isinstance(payload, dict):
        raise ValidationError(
            "theme must be an object",
            path="theme",
            field_errors=[{"field": "theme", "message": "theme must be an object"}],
        )
    base = load_base_theme()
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
    return target[len(COMPANY_THEME_PREFIX) :] or None


def merge_theme_overrides(
    lower: dict[str, Any] | None, upper: dict[str, Any] | None
) -> dict[str, Any] | None:
    """Layer a company override over the tenant override (issue #109).

    Token groups merge per token (per mode for colors/shadows), so a
    company layer with ``{"colors": {"primary": ...}}`` keeps every
    tenant token it does not touch. Identity (``id``/``name``/
    ``description``) comes from the upper layer when set, else the lower:
    a company without its own id inherits the tenant brand scope, so one
    ``<style>`` still carries the effective theme. Explicit ``None``
    counts as absent on both layers (a cleared field falls back),
    matching the TypeScript mirror. ``None`` layers are skipped; two
    ``None`` layers merge to ``None`` (the built-in theme).
    """
    if lower is None:
        # A lone upper layer still normalizes (nulls dropped) through the
        # same path as a real merge.
        return merge_theme_overrides({}, upper) if upper is not None else None
    if upper is None:
        return dict(lower)
    merged: dict[str, Any] = {}
    for key in ("id", "name", "description", "extends"):
        value = upper.get(key)
        if value is None:
            value = lower.get(key)
        if value is not None:
            merged[key] = value
    for group in _KNOWN_GROUPS:
        low_section = lower.get(group) or {}
        high_section = upper.get(group) or {}
        if not isinstance(low_section, dict) and not isinstance(high_section, dict):
            continue
        section: dict[str, Any] = {}
        if isinstance(low_section, dict):
            section.update({k: v for k, v in low_section.items() if v is not None})
        if isinstance(high_section, dict):
            if group in _MODE_GROUPS:
                for token, value in high_section.items():
                    if value is None:
                        continue
                    base_value = section.get(token)
                    if isinstance(base_value, dict) and isinstance(value, dict):
                        section[token] = {
                            k: v for d in (base_value, value) for k, v in d.items() if v is not None
                        }
                    else:
                        section[token] = value
            else:
                section.update({k: v for k, v in high_section.items() if v is not None})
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
    merged = merge_theme_overrides(tenant_layer, company_layer)
    resolved = None
    if merged is not None:
        try:
            resolved = resolve_theme(load_base_theme(), merged)
        except (ThemeValidationError, errors.ValidationError):
            logging.getLogger(__name__).warning("print theme layer invalid; using tenant theme")
            try:
                resolved = resolve_theme(load_base_theme(), tenant_layer) if tenant_layer else None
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
    theme API itself reports them as server errors. Storage errors
    propagate (a failed statement would abort the caller's transaction,
    so swallowing them would lie); only data decoding is defensive.
    """

    async def layer(target: str) -> dict[str, Any] | None:
        row = await connection.fetchrow(
            "select payload from meta.customization"
            " where tenant_id = $1 and target = $2 and kind = 'theme'",
            tenant_id,
            target,
        )
        if row is None:
            return None
        payload = row["payload"]
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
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
    exact: bool = False,
) -> dict[str, Any] | None:
    """Effective brand asset (issue #109): company row over tenant row.

    Returns ``{"media_type", "data", "byte_size", "sha256", "company_id",
    "updated_at"}`` or ``None`` when neither scope stores the asset.
    ``data`` is raw bytes; callers encode (data URIs for print, bytes
    responses for the API). Storage errors propagate so a broken
    transaction never renders a fallback as if it were real.
    With ``exact=True`` only the requested scope is read (no tenant
    fallback): the company admin UI needs the layer itself, not the
    effective file.
    """
    company = str(company_id) if company_id is not None else None
    scopes = [company] if exact else ([company] if company is not None else []) + [None]
    for scope in scopes:
        if scope is None:
            row = await connection.fetchrow(
                "select media_type, data, byte_size, sha256, updated_at"
                " from core.tenant_asset"
                " where tenant_id = $1 and kind = $2 and company_id is null",
                tenant_id,
                kind,
            )
        else:
            row = await connection.fetchrow(
                "select media_type, data, byte_size, sha256, updated_at"
                " from core.tenant_asset"
                " where tenant_id = $1 and kind = $2 and company_id = $3",
                tenant_id,
                kind,
                scope,
            )
        if row is None:
            continue
        data = bytes(row["data"])
        return {
            "media_type": str(row["media_type"]),
            "data": data,
            "byte_size": int(row.get("byte_size", len(data))),
            "sha256": str(row.get("sha256", "")),
            "company_id": scope,
            "updated_at": row["updated_at"],
        }
    return None


def theme_to_css(resolved: ResolvedTheme) -> str:
    """Build the tenant ``<style>`` body from the validated token table.

    Byte-for-byte mirror of ``themeToCss`` in ``packages/ui`` (the
    TypeScript engine is the reference; shared ``css`` vectors pin both):
    the built-in theme writes ``:root``; any other theme writes
    ``:root[data-brand="<id>"]`` so it can never leak to another tenant.
    Mode follows the OS (``:not([data-theme="light"])`` guard) unless
    ``data-theme" is set on ``<html>``. The id is validated to the same
    grammar as TypeScript.
    """
    if not isinstance(resolved.id, str) or not _ID.fullmatch(resolved.id):
        raise ThemeValidationError(
            [ThemeIssue(path="id", message=f'theme id "{resolved.id}" must be lowercase')]
        )
    is_default = resolved.id == "justerp"
    root = ":root" if is_default else f':root[data-brand="{resolved.id}"]'
    fonts = {f"font-{name}": value for name, value in resolved.fonts.items()}
    light: dict[str, str] = {}
    light.update(resolved.colors["light"])
    light.update(resolved.shadow["light"])
    light.update(resolved.scalars)
    light.update(fonts)
    dark: dict[str, str] = {}
    dark.update(resolved.colors["dark"])
    dark.update(resolved.shadow["dark"])

    def block(selector: str, values: dict[str, str], color_scheme: str) -> str:
        lines = "\n".join(f"  --{name}: {value};" for name, value in values.items())
        return f"{selector} {{\n  color-scheme: {color_scheme};\n{lines}\n}}"

    safe_name = str(resolved.name).replace("*/", "* /")
    header = (
        f"/* {safe_name}: generated by @justerp/ui theme engine."
        " Do not edit; change the theme config. */"
    )
    light_block = block(root, light, "light")
    dark_inner = block(f'{root}:not([data-theme="light"])', dark, "dark")
    media_block = "@media (prefers-color-scheme: dark) {\n" + "\n".join(
        f"  {line}" for line in dark_inner.split("\n")
    )
    media_block += "\n}"
    dark_block = block(f'{root}[data-theme="dark"]', dark, "dark")
    return f"{header}\n\n{light_block}\n\n{media_block}\n\n{dark_block}\n\n"
