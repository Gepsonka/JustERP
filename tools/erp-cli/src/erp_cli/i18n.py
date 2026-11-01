"""Kernel and module message catalogs: extract, check, stats, pseudo (issue #254).

One catalog format (ICU MessageFormat in JSON) shared by the web app and
the API, English as the source. ``erp i18n extract`` lists the catalog
keys code uses; ``erp i18n check`` gates CI (every used key exists in
English, every non-pseudo language is complete per key, no module string
in kernel catalogs, no stale pseudo-locales, no hard-coded English in
converted frontend files); ``erp i18n stats`` prints coverage;
``erp i18n pseudo`` regenerates the test-only pseudo-locales from English.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import typer

from erp_cli.common import repo_root

i18n_app = typer.Typer(
    name="i18n",
    help="Extract, check and report translation catalog keys.",
)

_CATALOG_DIR = Path("packages/erp-core/src/erp_core/i18n/catalogs")

_TS_KEY_RE = re.compile(r"""\bt\s*\(\s*(?:"([^"]+)"|'([^']+)')""")
_TS_TRANSLATE_RE = re.compile(r"""\btranslate\s*\(\s*(?:"([^"]+)"|'([^']+)')""")
_PY_KEY_RES = (
    re.compile(r"""\btranslate\s*\(\s*"([^"]+)" """),
    re.compile(r"""\bkernel_translate\s*\(\s*"([^"]+)" """),
    re.compile(r"""\bmodule_translate\s*\(\s*"[^"]+"\s*,\s*"([^"]+)" """),
)

_JSX_TEXT_RE = re.compile(r">([^<>{}][^<>{}]*[\w\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff\u3040-\u30ff\u4e00-\u9fff][^<>{}]*)<")
_USER_ATTR_RE = re.compile(
    r"""(?:aria-label|title|placeholder|alt)=["']([^"']*[\w\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff\u3040-\u30ff\u4e00-\u9fff][^"']*)["']"""
)
_TOAST_RE = re.compile(r"""\btoast(?:\.\w+)?\(\s*["']([^"']+)["']""")
_PUSH_TOAST_RE = re.compile(r"""\bpushToast\(\s*\{[^}]*title:\s*["']([^"']+)["']""")

_PSEUDO_ACCENTS = "́̂̃̄̅̆̇̈̉̊̋̌̏̽"


@dataclass
class KeyUse:
    key: str
    files: list[str] = field(default_factory=list)


def _ts_roots(root: Path) -> list[Path]:
    roots = [root / "apps/web/src", root / "packages/engine-web/src", root / "packages/ui/src"]
    for module_dir in sorted((root / "modules").glob("*/frontend/src")):
        roots.append(module_dir)
    return [path for path in roots if path.is_dir()]


def _py_roots(root: Path) -> list[Path]:
    candidates = [
        root / "packages/erp-core/src",
        root / "apps/api/src",
        root / "apps/worker/src",
        root / "apps/mcp/src",
    ]
    for module_dir in sorted((root / "modules").glob("*/src")):
        candidates.append(module_dir)
    return [path for path in candidates if path.is_dir()]


def extract_keys(root: Path) -> dict[str, KeyUse]:
    """Every catalog key the code references, mapped to the files using it."""
    found: dict[str, KeyUse] = {}

    def add(key: str, path: Path) -> None:
        if not key or key.startswith("_meta"):
            return
        use = found.setdefault(key, KeyUse(key=key))
        rel = str(path.relative_to(root))
        if rel not in use.files:
            use.files.append(rel)

    for base in _ts_roots(root):
        for path in sorted(base.rglob("*.tsx")) + sorted(base.rglob("*.ts")):
            if ".test." in path.name or path.name.endswith(".d.ts"):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for match in _TS_KEY_RE.finditer(text):
                add(match.group(1) or match.group(2) or "", path)
            for match in _TS_TRANSLATE_RE.finditer(text):
                add(match.group(1) or match.group(2) or "", path)
    for base in _py_roots(root):
        for path in sorted(base.rglob("*.py")):
            if "/tests/" in str(path) or path.name.startswith("test_"):
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except OSError:
                continue
            for pattern in _PY_KEY_RES:
                for match in pattern.finditer(text):
                    add(match.group(1), path)
    return found


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def catalog_namespaces(root: Path) -> dict[str, Path]:
    """Namespace → directory holding its ``<lang>.json`` catalogs."""
    namespaces: dict[str, Path] = {"kernel": root / _CATALOG_DIR}
    for module_dir in sorted((root / "modules").glob("*")):
        i18n_dir = module_dir / "src" / f"erp_{module_dir.name}" / "i18n"
        if (i18n_dir / "en.json").is_file():
            namespaces[module_dir.name] = i18n_dir
    return namespaces


def _namespace_of(key: str, modules: set[str]) -> str:
    namespace = key.split(".")[0] if "." in key else ""
    return namespace if namespace in modules else "kernel"


def pseudo_from_english(messages: dict[str, str], *, rtl: bool) -> dict[str, str]:
    """Build a pseudo-locale catalog from English (test-only, never hand-edit)."""
    out: dict[str, str] = {}
    for key, pattern in messages.items():
        transformed = _pseudo_pattern(pattern, rtl=rtl)
        out[key] = transformed
    return out


def _pseudo_pattern(pattern: str, *, rtl: bool) -> str:
    segments: list[str] = []
    for literal, is_code in _split_pattern(pattern):
        segments.append(literal if is_code else _pseudo_text(literal, rtl=rtl))
    body = "".join(segments)
    if rtl:
        return "\u202b" + body + "\u202c"
    return "⟦" + body + "⟧"


def _split_pattern(pattern: str) -> list[tuple[str, bool]]:
    """Split a pattern into (text, is_code) segments; code = ICU syntax."""
    segments: list[tuple[str, bool]] = []
    literal: list[str] = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "'":
            if pattern.startswith("''", index):
                literal.append("''")
                index += 2
                continue
            end = pattern.find("'", index + 1)
            if end == -1:
                literal.append(pattern[index:])
                break
            literal.append(pattern[index : end + 1])
            index = end + 1
            continue
        if char == "{":
            if literal:
                segments.append(("".join(literal), False))
                literal = []
            depth = 0
            start = index
            while index < len(pattern):
                if pattern[index] == "{":
                    depth += 1
                elif pattern[index] == "}":
                    depth -= 1
                    if depth == 0:
                        index += 1
                        break
                index += 1
            segments.append((pattern[start:index], True))
            continue
        literal.append(char)
        index += 1
    if literal:
        segments.append(("".join(literal), False))
    return segments


def _pseudo_text(text: str, *, rtl: bool) -> str:
    out: list[str] = []
    accent = 0
    for char in text:
        if "a" <= char <= "z" or "A" <= char <= "Z":
            out.append(char + _PSEUDO_ACCENTS[accent % len(_PSEUDO_ACCENTS)])
            accent += 1
        elif rtl and char == "(":
            out.append(")")
        elif rtl and char == ")":
            out.append("(")
        else:
            out.append(char)
    if not rtl:
        pad = max(2, len(text) // 3)
        out.append("~" * pad)
    return "".join(out)


def pseudo_catalog(language: str, english: dict[str, str]) -> dict[str, Any]:
    rtl = language == "ar-XB"
    meta = {
        "language": language,
        "source": "en",
        "provenance": "generated from en by `erp i18n pseudo`; never hand-edit",
        "completeness": "complete",
        "cldr": "47",
    }
    return {"_meta": meta, **pseudo_from_english(english, rtl=rtl)}


def hardcoded_strings(path: Path) -> list[str]:
    """Candidate hard-coded user-visible strings in one TS/TSX file."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    stripped: list[str] = []
    in_block = False
    for line in text.splitlines():
        if in_block:
            if "*/" in line:
                in_block = False
                line = line.split("*/", 1)[1]
            else:
                continue
        while "/*" in line:
            before, _, after = line.partition("/*")
            if "*/" in after:
                line = before + after.split("*/", 1)[1]
            else:
                in_block = True
                line = before
                break
        line = line.split("//", 1)[0] if "://" not in line else _strip_line_comment(line)
        stripped.append(line)
    findings: list[str] = []
    for lineno, line in enumerate(stripped, start=1):
        for match in _JSX_TEXT_RE.finditer(line):
            snippet = match.group(1).strip()
            if snippet and not snippet.startswith("{") and _has_letter(snippet):
                findings.append(f"{lineno}: jsx text {snippet[:60]!r}")
        for match in _USER_ATTR_RE.finditer(line):
            findings.append(f"{lineno}: attribute {match.group(0)[:70]!r}")
        for match in _TOAST_RE.finditer(line):
            findings.append(f"{lineno}: toast {match.group(1)[:60]!r}")
        for match in _PUSH_TOAST_RE.finditer(line):
            findings.append(f"{lineno}: toast {match.group(1)[:60]!r}")
    return findings


def _strip_line_comment(line: str) -> str:
    in_string: str | None = None
    index = 0
    while index < len(line) - 1:
        char = line[index]
        if in_string is not None:
            if char == "\\":
                index += 2
                continue
            if char == in_string:
                in_string = None
        elif char in "\"'`":
            in_string = char
        elif char == "/" and line[index + 1] == "/":
            return line[:index]
        index += 1
    return line


def _has_letter(text: str) -> bool:
    return any(unicodedata.category(char).startswith("L") for char in text)


def check_catalogs(root: Path) -> list[str]:
    """Catalog completeness/namespacing problems (empty = green)."""
    problems: list[str] = []
    namespaces = catalog_namespaces(root)
    module_names = {name for name in namespaces if name != "kernel"}
    try:
        from erp_core.i18n.registry import SUPPORTED_LANGUAGES

        languages = [entry.code for entry in SUPPORTED_LANGUAGES if not entry.pseudo]
    except ImportError:
        languages = ["en", "es", "fr", "de", "pt-BR", "zh-Hans", "ja"]
    used = extract_keys(root)
    for namespace, directory in namespaces.items():
        en_path = directory / "en.json"
        english = {k: v for k, v in _read_json(en_path).items() if k != "_meta"}
        # Used keys must exist in the English authority catalog.
        for key, use in sorted(used.items()):
            if _namespace_of(key, module_names) != namespace:
                continue
            if namespace != "kernel" and not key.startswith(f"{namespace}."):
                continue
            if key not in english:
                problems.append(
                    f"{namespace}: key {key!r} used by {', '.join(use.files)}"
                    " is missing from en.json"
                )
        # Kernel catalogs must not carry module strings.
        if namespace == "kernel":
            for key in english:
                if key.split(".")[0] in module_names:
                    problems.append(f"kernel: key {key!r} belongs to a module namespace")
        else:
            for key in english:
                if not key.startswith(f"{namespace}."):
                    problems.append(
                        f"{namespace}: key {key!r} is outside the {namespace}. namespace"
                    )
        # Every other language must match English exactly (no missing, no stale).
        for language in languages:
            if language == "en":
                continue
            path = directory / f"{language}.json"
            if not path.is_file():
                problems.append(f"{namespace}: missing catalog {language}.json")
                continue
            messages = {k: v for k, v in _read_json(path).items() if k != "_meta"}
            for key in sorted(set(english) - set(messages)):
                problems.append(f"{namespace}: {language}.json is missing key {key!r}")
            for key in sorted(set(messages) - set(english)):
                problems.append(f"{namespace}: {language}.json has stale key {key!r}")
        # Pseudo-locales must be freshly generated from English.
        for pseudo in ("en-XA", "ar-XB"):
            path = directory / f"{pseudo}.json" if namespace == "kernel" else None
            if path is None:
                continue
            expected = pseudo_catalog(pseudo, english)
            if not path.is_file():
                problems.append(f"kernel: missing {pseudo}.json (run `erp i18n pseudo --write`)")
                continue
            actual = _read_json(path)
            if actual != expected:
                problems.append(
                    f"kernel: {pseudo}.json is stale (run `erp i18n pseudo --write`)"
                )
    return problems


def check_hardcoded(root: Path) -> list[str]:
    """Hard-coded strings in converted frontend files (empty = green)."""
    problems: list[str] = []
    manifest = root / "apps/web/src/i18n/unconverted.json"
    allowlisted: set[str] = set()
    if manifest.is_file():
        allowlisted = set(_read_json(manifest))
    stale = [entry for entry in allowlisted if not (root / entry).is_file()]
    for entry in stale:
        problems.append(f"i18n: unconverted.json lists missing file {entry} (remove it)")
    checked = 0
    for base in _ts_roots(root):
        for path in sorted(base.rglob("*.tsx")) + sorted(base.rglob("*.ts")):
            if ".test." in path.name or path.name.endswith(".d.ts"):
                continue
            rel = str(path.relative_to(root))
            if rel in allowlisted:
                # A converted file must leave the allowlist (it only shrinks).
                findings = hardcoded_strings(path)
                if not findings:
                    problems.append(
                        f"i18n: {rel} is clean but still in unconverted.json (remove it)"
                    )
                continue
            for finding in hardcoded_strings(path):
                problems.append(f"i18n: {rel}: hard-coded string: {finding}")
            checked += 1
    return problems


@i18n_app.command("extract")
def extract_command() -> None:
    """List every catalog key the code references (JSON: key → files)."""
    root = repo_root()
    used = extract_keys(root)
    typer.echo(
        json.dumps(
            {key: use.files for key, use in sorted(used.items())},
            indent=2,
            ensure_ascii=False,
        )
    )


@i18n_app.command("check")
def check_command() -> None:
    """Gate CI: catalog completeness, pseudo freshness, no hard-coded strings."""
    root = repo_root()
    problems = check_catalogs(root) + check_hardcoded(root)
    for problem in problems:
        typer.echo(f"FAIL {problem}")
    if problems:
        typer.echo(f"{len(problems)} problem(s)")
        raise typer.Exit(code=1)
    typer.echo("i18n check: green")


@i18n_app.command("stats")
def stats_command() -> None:
    """Print per-language catalog coverage (keys, missing, stale)."""
    root = repo_root()
    namespaces = catalog_namespaces(root)
    for namespace, directory in sorted(namespaces.items()):
        english = {k for k in _read_json(directory / "en.json") if k != "_meta"}
        typer.echo(f"[{namespace}] en: {len(english)} keys")
        for path in sorted(directory.glob("*.json")):
            if path.name == "en.json":
                continue
            messages = {k for k in _read_json(path) if k != "_meta"}
            missing = len(english - messages)
            stale = len(messages - english)
            typer.echo(
                f"[{namespace}] {path.stem}: {len(messages)} keys,"
                f" missing {missing}, stale {stale}"
            )


@i18n_app.command("pseudo")
def pseudo_command(
    write: bool = typer.Option(
        False, "--write", help="Regenerate en-XA/ar-XB catalogs from en.json"
    ),
) -> None:
    """Regenerate the test-only pseudo-locales from the English catalog."""
    root = repo_root()
    directory = root / _CATALOG_DIR
    english = {k: v for k, v in _read_json(directory / "en.json").items() if k != "_meta"}
    for pseudo in ("en-XA", "ar-XB"):
        catalog = pseudo_catalog(pseudo, english)
        if write:
            (directory / f"{pseudo}.json").write_text(
                json.dumps(catalog, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            typer.echo(f"wrote {pseudo}.json ({len(catalog) - 1} keys)")
        else:
            typer.echo(json.dumps(catalog, indent=2, ensure_ascii=False))
