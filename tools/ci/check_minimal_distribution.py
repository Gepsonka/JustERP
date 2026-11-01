"""Verify a distribution build contains only its modules (issues #177, #219, #218).

Reads the files ``erp build`` generated and fails with a readable message
when an unexpected module leaks in. For ``minimal`` no module code,
migration, entity, route, nav entry, or sample data may be present: the
kernel is not a module and never appears as one. For ``standard`` (or any
named distribution) only the distribution's listed modules may appear.
Booting the stack stays a documented local check; this script is the
offline CI gate.

Standard library only, so it runs before any dependency is installed.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

#: Modules that must never appear in a minimal build: the first business
#: module and the sales/accounting names from ARCHITECTURE.md §9.7 are the
#: regression tripwire (discovered repo modules are also checked below).
FORBIDDEN_RE = re.compile(r"(?i)\bcrm\b|customer|sales|inventory|accounting")

#: The first extracted optional module (issue #222): a minimal boot has no
#: webhook table, route, job, entity, navigation entry or UI, so every
#: generated file is also scanned for its traces.
WEBHOOK_RE = re.compile(r"(?i)webhook|erp_webhooks|module-webhooks")

#: The bulk import/export module (issue #223): a minimal boot has no
#: transfer route, table, job, dependency or UI. The pattern names the
#: module (not bare "transfer": stock transfers and drag-and-drop
#: ``dataTransfer`` are kernel vocabulary that a minimal build keeps).
TRANSFER_RE = re.compile(
    r"(?i)import_export|erp_import_export|module-import-export|transfer_job"
    r"|/api/v1/import_export|/api/v1/import\b|/api/v1/export\b"
)

#: The notifications module (issue #225): a minimal boot has no inbox
#: table, route, job, entity, navigation entry or bell. The pattern names
#: the module (not bare "notification": the kernel's comment mention
#: path calls the `notifications.send` feature id, which a minimal build
#: keeps as an unprovided feature string).
NOTIFICATIONS_RE = re.compile(
    r"(?i)erp_notifications|module-notifications|notification_template"
    r"|notifications\.notification|/api/v1/notifications"
)

#: Configuration as code (issue #224): a minimal boot has no ``erp config``
#: CLI group, no ``/api/v1/config`` route, no ``config.schema.json`` and no
#: engine library. The pattern names the module and its stable prefix
#: (not bare "config": deployment configuration and ``configure`` are
#: kernel vocabulary that a minimal build keeps). ``jsonschema`` is not
#: listed: the kernel still needs it for manifests and metadata sync, so
#: it legitimately ships in a minimal build.
CONFIG_RE = re.compile(
    r"(?i)config_as_code|erp_config_as_code|module-config-as-code"
    r"|/api/v1/config\b|config\.schema\.json"
)

#: The reporting module (issue #53): a minimal boot has no report table,
#: route, job, entity, navigation entry or dashboard. The pattern names
#: the module (not bare "report": the kernel's error and audit paths
#: say "report" for problem+json reports, which a minimal build keeps).
REPORTING_RE = re.compile(
    r"(?i)erp_reporting|module-reporting|reporting\.report"
    r"|reporting\.dashboard|/api/v1/reporting"
)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"error: cannot read {path}: {exc}") from exc


def _repo_modules(repo_root: Path) -> list[str]:
    """Sorted module directory names (the absence proof is about these)."""
    modules_dir = repo_root / "modules"
    if not modules_dir.is_dir():
        return []
    return sorted(p.name for p in modules_dir.iterdir() if p.is_dir())


def _parse_named_modules(path: Path) -> tuple[str | None, list[str]]:
    """Minimal YAML parse of a named distribution (stdlib only).

    Returns ``(extends, [module names])``. Supports ``- name: x``, ``- x``
    and ``{name: x}``/``{name: x, source: ...}`` spellings; anything else is
    ignored (schema validation happens in the CLI tests, not here).
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None, []
    extends: str | None = None
    modules: list[str] = []
    in_modules = False
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        stripped = line.strip()
        if stripped.startswith("extends:"):
            extends = stripped.split(":", 1)[1].strip().strip("'\"")
            in_modules = False
            continue
        if stripped.startswith("modules:"):
            rest = stripped.split(":", 1)[1].strip()
            if rest == "[]":
                in_modules = False
                continue
            in_modules = True
            continue
        if in_modules:
            if not (line.startswith(" ") or line.startswith("-") or stripped.startswith("-")):
                # Dedent: modules list ended (e.g. `image:` is never in named files).
                in_modules = False
                continue
            match = re.search(r"name\s*:\s*['\"]?([a-z0-9_]+)['\"]?", stripped)
            if match:
                modules.append(match.group(1))
                continue
            match = re.match(r"-\s*['\"]?([a-z0-9_]+)['\"]?\s*$", stripped)
            if match:
                modules.append(match.group(1))
    # Dedupe, preserve order.
    seen: set[str] = set()
    ordered: list[str] = []
    for name in modules:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return extends, ordered


def allowed_modules(distribution: str, repo_root: Path) -> set[str]:
    """The named distribution's members (following ``extends:``).

    The kernel is never listed (§9.11): ``minimal`` allows the empty set.
    """
    allowed: set[str] = set()
    current: str | None = distribution
    seen_chain: set[str] = set()
    while current is not None:
        if current in seen_chain:
            break
        seen_chain.add(current)
        extends, members = _parse_named_modules(repo_root / "distributions" / f"{current}.yaml")
        if "core" in members:
            raise SystemExit(
                f"error: distributions/{current}.yaml lists 'core': core is the kernel "
                "and is always present (§9.11, issue #218); remove it."
            )
        allowed.update(members)
        current = extends
    return allowed


def _frontend_var(name: str) -> str:
    return f"{name.replace('_', ' ').title().replace(' ', '')}Module"


def check_build(
    build_dir: Path,
    distribution: str = "minimal",
    repo_root: Path | None = None,
) -> list[str]:
    """Return failures (empty when the build contains only the distribution).

        ``minimal`` asserts no module exists at all; any other named
    distribution asserts only its listed modules do.
    """
    root = repo_root or Path(__file__).resolve().parents[2]
    allowed = allowed_modules(distribution, root)
    repo_mods = set(_repo_modules(root)) or (allowed | {"crm", "sales"})
    forbidden_mods = sorted(repo_mods - allowed)
    failures: list[str] = []
    backend = build_dir / "Dockerfile.backend"
    web = build_dir / "Dockerfile.web"
    index = build_dir / "frontend-modules" / "index.ts"
    compose = build_dir / "docker-compose.yml"
    helm = build_dir / "helm-values.yaml"
    for path in (backend, web, index, compose, helm):
        if not path.is_file():
            failures.append(f"missing generated file: {path.name}")
    if failures:
        return failures

    backend_text = _read(backend)
    web_text = _read(web)
    index_text = _read(index)
    compose_text = _read(compose)

    # Builder stages may COPY the whole workspace (lockfile resolution needs
    # every module source; the builder is discarded). Runtime stages must
    # carry exactly the selected modules, never a wholesale COPY.
    for label, text in (("Dockerfile.backend", backend_text), ("Dockerfile.web", web_text)):
        builder, _, runtime = text.partition("AS runtime")
        if "COPY modules ./modules" not in builder:
            failures.append(f"{label} builder misses the workspace COPY")
        if "COPY modules ./modules" in runtime:
            failures.append(f"{label} runtime copies every module (COPY modules ./modules)")
    # The kernel is not a module: no core COPY is ever expected.
    if re.search(r"/src/modules/core[\\s/]", backend_text):
        failures.append("Dockerfile.backend runtime references the kernel as a module (core)")
    # Every allowed module must be copied into the runtime; no other repo
    # module may be referenced anywhere in the generated file set.
    for mod in sorted(allowed):
        if f"/src/modules/{mod} ./modules/{mod}" not in backend_text:
            failures.append(f"Dockerfile.backend runtime misses allowed module {mod!r}")
    for label, text in (
        ("Dockerfile.backend", backend_text),
        ("Dockerfile.web", web_text),
        ("frontend index", index_text),
        ("compose file", compose_text),
    ):
        if distribution == "minimal":
            match = FORBIDDEN_RE.search(text)
            if match:
                failures.append(
                    f"{label} mentions a module ({match.group(0)!r}) in a minimal build"
                )
            webhook = WEBHOOK_RE.search(text)
            if webhook:
                failures.append(
                    f"{label} mentions webhooks ({webhook.group(0)!r}): "
                    "the optional webhooks module must leave no trace in a minimal build"
                )
            transfer = TRANSFER_RE.search(text)
            if transfer:
                failures.append(
                    f"{label} mentions import/export ({transfer.group(0)!r}): "
                    "the optional import_export module must leave no trace"
                    " in a minimal build"
                )
            notification = NOTIFICATIONS_RE.search(text)
            if notification:
                failures.append(
                    f"{label} mentions notifications ({notification.group(0)!r}): "
                    "the optional notifications module must leave no trace"
                    " in a minimal build"
                )
            config = CONFIG_RE.search(text)
            if config:
                failures.append(
                    f"{label} mentions config as code ({config.group(0)!r}): "
                    "the optional config_as_code module must leave no trace"
                    " in a minimal build"
                )
            reporting = REPORTING_RE.search(text)
            if reporting:
                failures.append(
                    f"{label} mentions reporting ({reporting.group(0)!r}): "
                    "the optional reporting module must leave no trace"
                    " in a minimal build"
                )
        else:
            for forbidden in forbidden_mods:
                if re.search(rf"(?i)\b{re.escape(forbidden)}\b", text):
                    failures.append(
                        f"{label} mentions forbidden module {forbidden!r} "
                        f"(not in distribution '{distribution}')"
                    )
                    break
        for mod in re.findall(r"(?:COPY |\./|/src/)modules/([a-z0-9_]+)(?=[\s/])", text):
            if mod not in allowed:
                failures.append(f"{label} references non-{distribution} module dir ({mod!r})")
                break
    allowed_vars = {_frontend_var(mod) for mod in allowed} | {"FrontendModule"}
    for imported in re.findall(r"import (\w+) from", index_text):
        # The type import is not a module; anything else must be allowed.
        if imported not in allowed_vars:
            failures.append(f"frontend index imports non-{distribution} module ({imported!r})")
            break
    # Compose lists the resolved set: exactly the allowed modules.
    compose_mods: set[str] = set()
    match = re.search(r"# Modules:\s*(.*)\.", compose_text)
    if match:
        raw = {m.strip() for m in match.group(1).split(",") if m.strip()}
        # An empty distribution renders "(none)".
        compose_mods = set() if raw in (set(), {"(none)"}) else raw
    # An empty distribution renders "(none)" or an empty list comment.
    if not allowed:
        if compose_mods:
            failures.append(
                f"compose file lists {sorted(compose_mods)}; "
                f"distribution '{distribution}' allows no modules"
            )
    elif compose_mods != allowed:
        failures.append(
            f"compose file lists {sorted(compose_mods) or '(none)'}; "
            f"distribution '{distribution}' allows {sorted(allowed)}"
        )

    requirements = build_dir / "backend-requirements.txt"
    if requirements.is_file():
        req_text = _read(requirements)
        if distribution == "minimal":
            match = FORBIDDEN_RE.search(req_text)
            if match:
                failures.append(f"backend requirements mention {match.group(0)!r}")
            webhook = WEBHOOK_RE.search(req_text)
            if webhook:
                failures.append(f"backend requirements mention webhooks ({webhook.group(0)!r})")
            transfer = TRANSFER_RE.search(req_text)
            if transfer:
                failures.append(
                    f"backend requirements mention import/export ({transfer.group(0)!r})"
                )
            notification = NOTIFICATIONS_RE.search(req_text)
            if notification:
                failures.append(
                    f"backend requirements mention notifications ({notification.group(0)!r})"
                )
            reporting = REPORTING_RE.search(req_text)
            if reporting:
                failures.append(f"backend requirements mention reporting ({reporting.group(0)!r})")
            if re.search(r"(?i)openpyxl", req_text):
                failures.append(
                    "backend requirements mention openpyxl: the XLSX dependency is"
                    " module-level (issue #223) and must not ship in a minimal build"
                )
            if re.search(r"(?i)sqlglot", req_text):
                failures.append(
                    "backend requirements mention sqlglot: the query-report SQL"
                    " validator is module-level (issue #53) and must not ship"
                    " in a minimal build"
                )
        else:
            for forbidden in forbidden_mods:
                if re.search(rf"(?i)\b{re.escape(forbidden)}\b", req_text):
                    failures.append(f"backend requirements mention forbidden module {forbidden!r}")
                    break
    helm_text = _read(helm)
    if distribution == "minimal":
        if FORBIDDEN_RE.search(helm_text):
            failures.append("helm values mention a module in a minimal build")
        if WEBHOOK_RE.search(helm_text):
            failures.append("helm values mention webhooks")
        if TRANSFER_RE.search(helm_text):
            failures.append("helm values mention import/export")
        if NOTIFICATIONS_RE.search(helm_text):
            failures.append("helm values mention notifications")
        if CONFIG_RE.search(helm_text):
            failures.append("helm values mention config as code")
        if REPORTING_RE.search(helm_text):
            failures.append("helm values mention reporting")
    else:
        for forbidden in forbidden_mods:
            if re.search(rf"(?i)\b{re.escape(forbidden)}\b", helm_text):
                failures.append(
                    f"helm values mention forbidden module {forbidden!r} "
                    f"(not in distribution '{distribution}')"
                )
                break
    return failures


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build-dir", required=True, help="Directory with generated files")
    parser.add_argument(
        "--distribution",
        default="minimal",
        help="Named distribution the build should contain (minimal, standard, crm).",
    )
    parser.add_argument(
        "--repo-root",
        default=None,
        help="Repository root holding distributions/ and modules/ (default: this checkout).",
    )
    args = parser.parse_args(argv)
    root = Path(args.repo_root) if args.repo_root else Path(__file__).resolve().parents[2]
    failures = check_build(Path(args.build_dir), args.distribution, root)
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    if args.distribution == "minimal":
        print("minimal distribution is clean: no module content found")
    else:
        allowed = sorted(allowed_modules(args.distribution, root))
        print(f"distribution '{args.distribution}' is clean: only {allowed} present")
    return 0


if __name__ == "__main__":
    sys.exit(main())
