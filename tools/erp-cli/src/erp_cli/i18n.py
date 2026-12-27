"""Kernel and module message catalogs: extract, check, stats, pseudo (issue #254).

One catalog format (ICU MessageFormat in JSON) shared by the web app and
the API, English as the source. ``erp i18n extract`` lists the catalog
keys code uses; ``erp i18n check`` gates CI (every used key exists in
English, every *complete* non-pseudo language matches English per key,
incomplete languages fall back per key to English and report a warning
with a count, no module string in kernel catalogs, no stale
pseudo-locales, no hard-coded English in converted frontend files);
``erp i18n stats`` prints coverage; ``erp i18n pseudo`` regenerates the
test-only pseudo-locales from English.

While the English keys settle (slice 2), wave-1 translations are filled
by a bulk pass afterwards: a non-English catalog whose ``_meta``
``completeness`` is not ``"complete"`` may be missing keys, which fall
back to English at runtime and surface as ``WARN`` with a count, never
as ``FAIL``. Marking a catalog ``"complete"`` re-enables the strict
per-key match.
"""

from __future__ import annotations

import functools
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import typer

from erp_cli.common import repo_root

#: A catalog marked complete may still carry this many legitimately identical
#: values (codes, brand names, symbols) before check warns about coverage.
IDENTICAL_WARNING_THRESHOLD = 10
_IDENTICAL_ALLOWLIST = frozenset(
    {
        "—",
        "— ",
        "JustERP",
        "PDF",
        "CSV",
        "XLSX",
        "JSON",
        "URL",
        "ID",
        "API",
        "HTTP",
        "HTTPS",
        "IBAN",
        "SKU",
        "UOM",
        "VAT",
        "ÁFA",
        "EUR",
        "USD",
        "HUF",
        "JPY",
        "KWD",
    }
)
_HTML_RE = re.compile(r"</?[A-Za-z][^>]*>")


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

_JSX_TEXT_RE = re.compile(
    r">([^<>{}][^<>{}]*[\w\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff\u3040-\u30ff\u4e00-\u9fff][^<>{}]*)<"
)
_USER_ATTR_RE = re.compile(
    r"""(?:aria-label|title|placeholder|alt)=["']([^"']*[\w\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff\u3040-\u30ff\u4e00-\u9fff][^"']*)["']"""
)
_TOAST_RE = re.compile(r"""\btoast(?:\.\w+)?\(\s*["']([^"']+)["']""")
_PUSH_TOAST_RE = re.compile(r"""\bpushToast\(\s*\{[^}]*title:\s*["']([^"']+)["']""")

_PSEUDO_ACCENTS = "́̂̃̄̅̆̇̈̉̊̋̌̏̽"


@dataclass
class KeyUse:
    """One use of a catalog key in the source."""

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
        rel = path.relative_to(root).as_posix()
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
    parsed: Any = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError(f"{path} must hold a JSON object")
    return parsed


def catalog_namespaces(root: Path) -> dict[str, Path]:
    """Namespace → directory holding its ``<lang>.json`` catalogs."""
    namespaces: dict[str, Path] = {"kernel": root / _CATALOG_DIR}
    for module_dir in sorted((root / "modules").glob("*")):
        i18n_dir = module_dir / "src" / f"erp_{module_dir.name}" / "i18n"
        if (i18n_dir / "en.json").is_file():
            namespaces[module_dir.name] = i18n_dir
    return namespaces


def _namespace_of(key: str, modules: set[str]) -> str:
    namespace = key.split(".", maxsplit=1)[0] if "." in key else ""
    return namespace if namespace in modules else "kernel"


def _humanize_field(name: str) -> str:
    text = name.replace("_", " ")
    return text[:1].upper() + text[1:]


def metadata_label_keys(metadata_dir: Path, module: str) -> set[str]:
    """Catalog label paths a metadata directory exposes (issue #64).

    Entity titles, every field label (the compiled default is the source
    text when YAML omits one), help texts, select choices, explicit view-node
    labels, and the states and steps of workflows.
    Used by ``erp i18n check`` so a new field cannot ship without its
    English source key and, for a complete language, its translation.
    """
    import yaml

    keys: set[str] = set()

    def walk(node: Any, entity: str, view_type: str) -> None:
        if isinstance(node, dict):
            if isinstance(node.get("id"), str) and isinstance(node.get("label"), str):
                keys.add(f"{entity}.views.{view_type}.{node['id']}.label")
            for child in node.values():
                walk(child, entity, view_type)
        elif isinstance(node, list):
            for child in node:
                walk(child, entity, view_type)

    entities_dir = metadata_dir / "entities"
    for path in sorted(entities_dir.glob("*.yaml")) if entities_dir.is_dir() else ():
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        entity = f"{module}.{document.get('entity', path.stem)}"
        if document.get("label"):
            keys.add(f"{entity}.label")
        for field_def in document.get("fields", []) or []:
            if not isinstance(field_def, dict) or not isinstance(field_def.get("name"), str):
                continue
            name = field_def["name"]
            keys.add(f"{entity}.fields.{name}.label")
            options = field_def.get("options") or {}
            if isinstance(options.get("help"), str):
                keys.add(f"{entity}.fields.{name}.help")
            choices = options.get("choices", options.get("options", []))
            if isinstance(choices, list):
                for choice in choices:
                    if isinstance(choice, str):
                        keys.add(f"{entity}.fields.{name}.options.{choice}")
    views_dir = metadata_dir / "views"
    for path in sorted(views_dir.glob("*.yaml")) if views_dir.is_dir() else ():
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        view_entity = document.get("entity")
        view_type = document.get("type")
        if isinstance(view_entity, str) and isinstance(view_type, str):
            walk(document.get("layout"), view_entity, view_type)
    for document in _workflows(metadata_dir):
        prefix = f"{document.get('entity')}.workflow"
        keys.update(f"{prefix}.states.{state['name']}" for state in document.get("states") or ())
        keys.update(
            f"{prefix}.actions.{step['name']}" for step in document.get("transitions") or ()
        )
    return keys


def _workflows(metadata_dir: Path) -> list[dict[str, Any]]:
    import yaml

    paths = sorted((metadata_dir / "workflows").glob("*.yaml"))
    return [yaml.safe_load(path.read_text(encoding="utf-8")) or {} for path in paths]


def metadata_roles(metadata_dir: Path) -> set[str]:
    """The roles that a module's permissions and workflows name (issue #538)."""
    import yaml

    path = metadata_dir / "permissions.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    roles = {str(row["role"]) for row in (document or {}).get("permissions") or ()}
    for workflow in _workflows(metadata_dir):
        for item in (*(workflow.get("states") or ()), *(workflow.get("transitions") or ())):
            for named in ("roles", "edit_roles", "notify_roles"):
                roles.update(item.get(named) or ())
    return roles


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
    """The pseudo-locale catalog derived from the English one."""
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
    """Candidate hard-coded user-visible strings in one TS/TSX file.

    JSX-text and attribute checks only apply to ``.tsx`` files: in plain
    ``.ts`` files ``>…<`` spans are generics and comparisons, never
    rendered text. Toast calls are checked everywhere.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    is_tsx = path.suffix == ".tsx"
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
        if is_tsx:
            # Keyboard shortcuts (`<kbd>⌘K</kbd>`) are symbols, not prose.
            line = re.sub(r"<kbd[^>]*>.*?</kbd>", "", line)
            # Arrow tokens (`=> Promise<void>`) are not tag closers.
            line = line.replace("=>", "= ")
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


def _nav_section_slug(section: str) -> str:
    """Same slug rule as the API's navigation section key (``Master data``)."""
    cleaned = section.strip().lower()
    return cleaned.replace("-", "_").replace(" ", "_").replace("/", ".")


def _emitted_navigation_sections(
    root: Path, module: str, title: str, navigation: object
) -> set[str]:
    """Every section the API can emit for one module's navigation.

    Manifest entries use their declared section (or the module title), and
    non-child entities without a manifest entry fall back to that title.
    """
    import yaml

    sections: set[str] = set()
    listed: set[str] = set()
    entries = navigation if isinstance(navigation, (list, tuple)) else ()
    for entry in entries:
        section = getattr(entry, "section", None) or title
        sections.add(str(section))
        entity = getattr(entry, "entity", None)
        if entity:
            listed.add(str(entity))
    entities_dir = root / "modules" / module / "metadata" / "entities"
    for path in sorted(entities_dir.glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or data.get("is_child"):
            continue
        entity = data.get("entity")
        if isinstance(entity, str) and f"{module}.{entity}" not in listed:
            sections.add(title)
    return sections


def _sample_args(kinds: dict[str, str]) -> dict[str, Any]:
    """Safe sample values from the parser's argument kinds."""
    args: dict[str, Any] = {}
    for name, kind in kinds.items():
        if kind in ("plural", "selectordinal", "number", "integer", "percent"):
            args[name] = 1
        elif kind == "select":
            args[name] = "other"
        elif kind == "date":
            args[name] = "2026-03-04"
        elif kind == "time":
            args[name] = "12:30"
        else:
            args[name] = f"sample-{name}"
    return args


@functools.cache
def _plural_categories_for(language: str) -> frozenset[str]:
    from erp_core.i18n.formats import plural_category

    return frozenset(
        {plural_category(number, locale=language) for number in range(201)} | {"other"}
    )


def _validate_message(
    *, namespace: str, language: str, key: str, pattern: str, english: str
) -> list[str]:
    """Parse one translated message and compare its ICU arguments to English."""
    from erp_core.i18n.messageformat import (
        MessageFormatError,
        analyze_message_details,
        format_message,
    )

    if not isinstance(pattern, str) or not pattern.strip():
        return [f"{namespace}: {language}.json key {key!r} is empty"]
    problems: list[str] = []
    if _HTML_RE.search(pattern):
        problems.append(f"{namespace}: {language}.json key {key!r} contains HTML")
    try:
        arguments, categories, kinds = analyze_message_details(pattern)
        english_args, _english_categories, _english_kinds = analyze_message_details(english)
        if arguments != english_args:
            problems.append(
                f"{namespace}: {language}.json key {key!r} has different ICU placeholders"
            )
        allowed = _plural_categories_for(language)
        for block in categories:
            if "other" not in block:
                problems.append(
                    f"{namespace}: {language}.json key {key!r} plural is missing 'other'"
                )
            bad = sorted(
                category
                for category in block
                if not category.startswith("=") and category not in allowed
            )
            if bad:
                problems.append(
                    f"{namespace}: {language}.json key {key!r} has invalid plural "
                    f"categor{'y' if len(bad) == 1 else 'ies'} {bad}"
                )
        format_message(pattern, language, _sample_args(kinds))
    except MessageFormatError as exc:
        problems.append(f"{namespace}: {language}.json key {key!r} is not valid ICU: {exc}")
    return problems


def _identical_count(english: dict[str, str], messages: dict[str, str]) -> int:
    """Values byte-identical to English, excluding reviewed brand/technical tokens."""
    return sum(
        1
        for key, value in messages.items()
        if key in english and value == english[key] and value.strip() not in _IDENTICAL_ALLOWLIST
    )


def _catalog_completeness(path: Path) -> str:
    """The catalog's ``_meta.completeness`` (``"complete"`` when absent).

    While the English keys settle, wave-1 translations are filled by a
    bulk pass afterwards: an ``incomplete`` catalog may be missing keys,
    which fall back per key to English at runtime (registry ``beta``
    semantics) and surface as warnings, never as check failures.
    """
    try:
        document = _read_json(path)
    except (OSError, ValueError):
        return "complete"
    meta = document.get("_meta")
    if isinstance(meta, dict):
        completeness = meta.get("completeness")
        if isinstance(completeness, str):
            return completeness
    return "complete"


def catalog_fallback_warnings(root: Path) -> list[str]:
    """Missing keys (incomplete) and English-copy warnings (complete catalogs).

    An incomplete catalog falls back per key to English and reports the
    missing count. A complete catalog with more than a small threshold of
    values byte-identical to English warns that it is not really translated
    (brand codes and symbols are allowlisted).
    """
    warnings: list[str] = []
    namespaces = catalog_namespaces(root)
    for namespace, directory in sorted(namespaces.items()):
        en_path = directory / "en.json"
        try:
            english = {k: v for k, v in _read_json(en_path).items() if k != "_meta"}
        except (OSError, ValueError):
            continue
        english_keys = set(english)
        for catalog_path in sorted(directory.glob("*.json")):
            if catalog_path.name in ("en.json", "en-XA.json", "ar-XB.json"):
                continue
            try:
                document = {k: v for k, v in _read_json(catalog_path).items() if k != "_meta"}
            except (OSError, ValueError):
                continue
            if _catalog_completeness(catalog_path) != "complete":
                missing = len(english_keys - set(document))
                if missing:
                    warnings.append(
                        f"{namespace}: {catalog_path.name} falls back to English"
                        f" for {missing} keys (bulk translation pass pending)"
                    )
            else:
                identical = _identical_count(english, document)
                if identical > IDENTICAL_WARNING_THRESHOLD:
                    warnings.append(
                        f"{namespace}: {catalog_path.name} has {identical} values "
                        "identical to English (mark the catalog partial or translate them)"
                    )
    return warnings


def check_catalogs(root: Path) -> list[str]:
    """Catalog completeness/namespacing problems (empty = green)."""
    problems: list[str] = []
    namespaces = catalog_namespaces(root)
    module_names = {name for name in namespaces if name != "kernel"}
    from erp_core.i18n.registry import SUPPORTED_LANGUAGES

    kernel_languages = [entry.code for entry in SUPPORTED_LANGUAGES if not entry.pseudo]
    try:
        from erp_core.modules.discovery import load_repo_manifests

        manifests = load_repo_manifests(root / "modules")
    except Exception:
        manifests = {}
    required: dict[str, list[str]] = {"kernel": kernel_languages}
    for name in module_names:
        manifest = manifests.get(name)
        declared = list(manifest.i18n_languages) if manifest is not None else []
        required[name] = ["en", *[code for code in declared if code != "en"]]
    used = extract_keys(root)
    kernel_catalog = namespaces.get("kernel")
    kernel_english = (
        {k: v for k, v in _read_json(kernel_catalog / "en.json").items() if k != "_meta"}
        if kernel_catalog is not None
        else {}
    )
    try:
        from erp_core.kernel.navigation import KERNEL_NAVIGATION
    except Exception:
        KERNEL_NAVIGATION = ()
    kernel_sections = {str(entry.section or "Core") for entry in KERNEL_NAVIGATION}
    for name, manifest in manifests.items():
        if name in namespaces:
            continue
        kernel_sections.update(
            _emitted_navigation_sections(root, name, manifest.title or name, manifest.navigation)
        )
    for section in sorted(kernel_sections):
        key = f"nav.section.{_nav_section_slug(section)}"
        if key not in kernel_english:
            problems.append(f"kernel: navigation section {section!r} needs {key!r} in en.json")
    for namespace, directory in namespaces.items():
        en_path = directory / "en.json"
        english = {k: v for k, v in _read_json(en_path).items() if k != "_meta"}
        section_keys: set[str] = set()
        if namespace != "kernel":
            manifest = manifests.get(namespace)
            if manifest is not None:
                title = manifest.title or namespace
                for section in _emitted_navigation_sections(
                    root, namespace, title, manifest.navigation
                ):
                    section_key = f"{namespace}.nav.section.{_nav_section_slug(section)}"
                    if section_key not in english:
                        problems.append(
                            f"{namespace}: navigation section {section!r} needs"
                            f" {section_key!r} in en.json"
                        )
                    else:
                        section_keys.add(section_key)
        for key, value in sorted(english.items()):
            problems.extend(
                _validate_message(
                    namespace=namespace,
                    language="en",
                    key=key,
                    pattern=value,
                    english=value,
                )
            )
        # Metadata labels are catalog keys too: a new field, option or view
        # label missing from en.json would silently stay untranslated.
        if namespace == "kernel":
            metadata_dir = root / "packages/erp-core/src/erp_core/kernel/metadata"
            label_module = "core"
        else:
            metadata_dir = root / "modules" / namespace / "metadata"
            label_module = namespace
        for key in sorted(metadata_label_keys(metadata_dir, label_module) - set(english)):
            problems.append(f"{namespace}: metadata label {key!r} is missing from en.json")
        # A role is known by its name alone, so every module that names one
        # brings its text, unless the kernel does.
        for role in sorted(metadata_roles(metadata_dir)):
            key = f"{namespace}.roles.{role}"
            if f"roles.{role}" not in kernel_english and key not in english:
                problems.append(f"{namespace}: role {role!r} needs {key!r} in en.json")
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
        # Every *complete* declared language must match English exactly (no
        # missing, no stale). An incomplete catalog (``_meta.completeness``
        # not ``"complete"``) may be missing keys while the English keys
        # settle: those fall back per key to English at runtime and are
        # reported by ``catalog_fallback_warnings`` (WARN with a count),
        # never as FAIL. Stale keys stay errors in both cases. Modules
        # declare theirs in module.yaml (English plus i18n.languages); the
        # kernel covers every wave-1 language.
        for language in required.get(namespace, ["en"]):
            if language == "en":
                continue
            path = directory / f"{language}.json"
            if not path.is_file():
                hint = " (declared in module.yaml i18n.languages)" if namespace != "kernel" else ""
                problems.append(f"{namespace}: missing catalog {language}.json{hint}")
                continue
            messages = {k: v for k, v in _read_json(path).items() if k != "_meta"}
            for key in sorted(section_keys - set(messages)):
                problems.append(
                    f"{namespace}: {language}.json is missing navigation section key {key!r}"
                )
            if _catalog_completeness(path) == "complete":
                for key in sorted(set(english) - set(messages)):
                    problems.append(f"{namespace}: {language}.json is missing key {key!r}")
            for key in sorted(set(messages) - set(english)):
                problems.append(f"{namespace}: {language}.json has stale key {key!r}")
            for key in sorted(set(messages) & set(english)):
                problems.extend(
                    _validate_message(
                        namespace=namespace,
                        language=language,
                        key=key,
                        pattern=messages[key],
                        english=english[key],
                    )
                )
        # No undeclared catalog files: a shipped language must be declared
        # (module.yaml i18n.languages), so coverage stays intentional.
        declared_files = {f"{code}.json" for code in required.get(namespace, ["en"])}
        if namespace == "kernel":
            declared_files |= {"en-XA.json", "ar-XB.json"}
        for catalog_path in sorted(directory.glob("*.json")):
            if catalog_path.name not in declared_files:
                problems.append(
                    f"{namespace}: {catalog_path.name} is not a declared language"
                    " (add it to module.yaml i18n.languages)"
                )
        # Pseudo-locales must be freshly generated from English.
        for pseudo in ("en-XA", "ar-XB"):
            if namespace != "kernel":
                continue
            pseudo_path = directory / f"{pseudo}.json"
            expected = pseudo_catalog(pseudo, english)
            if not pseudo_path.is_file():
                problems.append(f"kernel: missing {pseudo}.json (run `erp i18n pseudo --write`)")
                continue
            actual = _read_json(pseudo_path)
            if actual != expected:
                problems.append(f"kernel: {pseudo}.json is stale (run `erp i18n pseudo --write`)")
    if kernel_catalog is not None:
        kernel_hu = {
            k: v for k, v in _read_json(kernel_catalog / "hu.json").items() if k != "_meta"
        }
        for section in sorted(kernel_sections):
            key = f"nav.section.{_nav_section_slug(section)}"
            if key not in kernel_hu:
                problems.append(f"kernel: hu.json is missing navigation section key {key!r}")
    return problems


def check_hardcoded(root: Path) -> list[str]:
    """Hard-coded strings in converted frontend files (empty = green)."""
    problems: list[str] = []
    manifest = root / "apps/web/src/i18n/unconverted.json"
    allowlisted: set[str] = set()
    if manifest.is_file():
        raw: Any = json.loads(manifest.read_text(encoding="utf-8"))
        if not isinstance(raw, list) or not all(isinstance(item, str) for item in raw):
            return ["i18n: unconverted.json must hold a JSON list of paths"]
        allowlisted = set(raw)
    stale = [entry for entry in allowlisted if not (root / entry).is_file()]
    for entry in stale:
        problems.append(f"i18n: unconverted.json lists missing file {entry} (remove it)")
    checked = 0
    for base in _ts_roots(root):
        for path in sorted(base.rglob("*.tsx")) + sorted(base.rglob("*.ts")):
            if ".test." in path.name or path.name.endswith(".d.ts"):
                continue
            rel = path.relative_to(root).as_posix()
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
    """Gate CI: catalog completeness, pseudo freshness, no hard-coded strings.

    Missing keys in incomplete catalogs (``_meta.completeness`` not
    ``"complete"``) are WARN with a count (fallback to English, bulk
    translation pass pending), never FAIL.
    """
    root = repo_root()
    problems = check_catalogs(root) + check_hardcoded(root)
    for problem in problems:
        typer.echo(f"FAIL {problem}")
    for warning in catalog_fallback_warnings(root):
        typer.echo(f"WARN {warning}")
    if problems:
        typer.echo(f"{len(problems)} problem(s)")
        raise typer.Exit(code=1)
    typer.echo("i18n check: green")


@i18n_app.command("stats")
def stats_command() -> None:
    """Print per-language catalog coverage (keys, missing, stale).

    Missing keys in incomplete catalogs fall back per key to English
    (bulk translation pass pending after the English keys settle).
    """
    root = repo_root()
    namespaces = catalog_namespaces(root)
    for namespace, directory in sorted(namespaces.items()):
        english = {k for k in _read_json(directory / "en.json") if k != "_meta"}
        typer.echo(f"[{namespace}] en: {len(english)} keys")
        for path in sorted(directory.glob("*.json")):
            if path.name == "en.json":
                continue
            document = {k: v for k, v in _read_json(path).items() if k != "_meta"}
            messages = set(document)
            missing = len(english - messages)
            stale = len(messages - english)
            english_values = {
                k: v for k, v in _read_json(directory / "en.json").items() if k != "_meta"
            }
            identical = _identical_count(english_values, document)
            translated = len(messages & english) - identical
            fallback = ""
            if missing and _catalog_completeness(path) != "complete":
                fallback = " (fallback to English)"
            typer.echo(
                f"[{namespace}] {path.stem}: {len(messages)} keys,"
                f" translated {translated}, identical {identical},"
                f" missing {missing}, stale {stale}{fallback}"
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
