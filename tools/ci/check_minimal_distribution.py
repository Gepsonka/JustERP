"""Verify a distribution build contains only its modules (issues #177, #219, #218, #221).

Reads the files ``erp build`` generated and fails with a readable message
when an unexpected module leaks in. For ``minimal`` no module code,
migration, entity, route, nav entry, or sample data may be present: the
kernel is not a module and never appears as one. For ``standard`` (or any
named distribution) only the distribution's listed modules may appear —
and every listed module must be fully present.

Strict absence (``ARCHITECTURE.md`` §9.11, issue #221) maps each absence
dimension to the build artifacts that prove it, derived from every
``modules/*/module.yaml`` in the repo rather than hardcoded per-module
regexes (the original hardcoded tripwires stay as an extra layer):

* tables/schemas (migrations ship with the module dir): no
  ``modules/<name>`` COPY or reference in any generated file;
* routes: no ``/api/v1/m/<name>`` mount and no declared ``api_prefix``
  string anywhere, and the committed ``kernel.v1.json`` carries none of
  them either (kernel snapshot is distribution-independent);
* worker jobs and event handlers: no ``erp_<name>`` backend package in
  the Dockerfile or ``./modules/<name>`` path dependency in
  ``backend-requirements.txt``;
* entities: no ``provides.entities`` key (``<module>.<Entity>``) anywhere;
* navigation entries: no module-qualified ``entity:`` ref from the
  module's manifest anywhere;
* OpenAPI paths: route patterns above, plus the kernel snapshot scan;
* settings: no environment variable that the module's manifest lists;
* UI bundle: no ``<Name>Module`` import and no ``@justerp/module-<name>``
  reference in the frontend index or the web Dockerfile.

``--distribution standard`` (or any other named distribution) runs the
same proof in the other direction: every listed module must be fully
present (its COPY line, compose and helm entries, frontend import when it
declares ``frontend_package``, backend requirement when it declares
``python_package``, and its ``modules/<name>.json`` OpenAPI snapshot when
it registers routers), and nothing else may appear.

Booting the stack stays a documented local check; this script is the
offline CI gate.

Manifest parsing uses PyYAML (plus stdlib tomllib for pyprojects), so this
script MUST run inside the project environment: `uv run python
tools/ci/check_minimal_distribution.py ...` after `uv sync`. A system
`python3` has no PyYAML and fails at import.

Exit codes: `0` clean, `1` a failure (each printed as `FAIL: ...`), and
`SystemExit` with a message when a named distribution chain is broken.
"""

from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

import yaml  # PyYAML; the CI jobs run this script with `uv run python` after `uv sync`.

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

#: The invoicing module (issue #60): a minimal boot has no sales or
#: purchase invoice, no invoice settings and no conversion route. The
#: pattern names the module, its entities and its stable prefix (not bare
#: "invoice": the kernel's attachment key example and user-facing error
#: prose legitimately mention invoices).
INVOICING_RE = re.compile(
    r"(?i)erp_invoicing|module-invoicing|invoicing\.SalesInvoice"
    r"|invoicing\.PurchaseInvoice|invoicing\.InvoiceSettings|sales_invoice"
    r"|purchase_invoice|/api/v1/invoicing"
)

#: The accounting module (issue #59): a minimal boot has no chart of
#: accounts, ledger table, trial-balance route, journal entry, fiscal
#: year, or accounting UI. The pattern names the module, its tables and
#: its stable prefix (not bare "account" or "balance": user accounts
#: and the kernel's ledger balance-cache vocabulary legitimately ship
#: in a minimal build).
ACCOUNTING_RE = re.compile(
    r"(?i)erp_accounting|module-accounting|accounting\.GLEntry"
    r"|accounting\.JournalEntry|accounting\.FiscalYear|gl_entry|journal_entry"
    r"|fiscal_year|fiscal_period|trial_balance|/api/v1/accounting"
)


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SystemExit(f"error: cannot read {path}: {exc}") from exc


def _module_facts(module_yaml: Path) -> dict[str, object]:
    """Skim one ``module.yaml`` for the absence-proof patterns (issue #221).

    Returns ``api_prefix``, ``frontend_package``, ``python_package``,
    ``entities`` (``provides.entities`` block or flow list) and
    ``nav_refs`` (module-qualified ``entity:`` and ``/api/`` ``path:``
    navigation refs). Unreadable files yield empty facts: the generic loop
    then still matches the module directory name itself.
    """
    facts: dict[str, object] = {
        "api_prefix": None,
        "frontend_package": None,
        "python_package": None,
        "entities": [],
        "nav_refs": [],
    }
    try:
        data = yaml.safe_load(module_yaml.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return facts
    if not isinstance(data, dict):
        return facts
    for key in ("api_prefix", "frontend_package", "python_package"):
        value = data.get(key)
        facts[key] = str(value) if isinstance(value, str) and value else None
    provides = data.get("provides")
    entities: list[str] = []
    if isinstance(provides, dict):
        raw_entities = provides.get("entities", [])
        if isinstance(raw_entities, list):
            entities.extend(str(item) for item in raw_entities if isinstance(item, str))
    facts["entities"] = [item for item in dict.fromkeys(entities) if item]
    nav_refs: list[str] = []
    navigation = data.get("navigation", [])
    if isinstance(navigation, list):
        for entry in navigation:
            if not isinstance(entry, dict):
                continue
            entity = entry.get("entity")
            if isinstance(entity, str) and entity:
                nav_refs.append(entity)
            path = entry.get("path")
            if isinstance(path, str) and path.startswith("/api/"):
                nav_refs.append(path)
    facts["nav_refs"] = nav_refs
    facts["python_deps"] = _pyproject_deps(module_yaml.parent)
    facts["debian"] = _module_debian(data)
    settings = data.get("settings")
    facts["settings"] = [
        str(item["name"])
        for item in (settings if isinstance(settings, list) else [])
        if isinstance(item, dict) and item.get("name")
    ]
    return facts


def _module_debian(data: dict[str, object]) -> list[str]:
    """Debian packages from a parsed ``system_dependencies: {debian: [...]}`` mapping."""
    system = data.get("system_dependencies")
    if not isinstance(system, dict):
        return []
    raw = system.get("debian", [])
    if not isinstance(raw, list):
        return []
    return sorted({str(item) for item in raw if isinstance(item, str) and item})


def _pyproject_deps(module_dir: Path) -> list[str]:
    """Third-party distribution names from a module's ``pyproject.toml``."""
    for candidate in (module_dir / "pyproject.toml", module_dir / "backend" / "pyproject.toml"):
        if not candidate.is_file():
            continue
        try:
            project = tomllib.loads(candidate.read_text(encoding="utf-8")).get("project", {})
        except (OSError, tomllib.TOMLDecodeError, ValueError):
            return []
        if not isinstance(project, dict):
            return []
        raw = project.get("dependencies", [])
        if not isinstance(raw, list):
            return []
        names: list[str] = []
        for item in raw:
            if not isinstance(item, str) or not item.strip():
                continue
            base = item.strip().split(";")[0].strip().split()[0].split("[")[0]
            match = re.match(r"^[A-Za-z0-9_.-]+", base)
            if match:
                names.append(match.group(0).lower().replace("_", "-").replace(".", "-"))
        return sorted(set(names))
    return []


def _module_has_routers(module_dir: Path) -> bool:
    """Whether the module registers API routers (needs an OpenAPI snapshot)."""
    src = module_dir / "src"
    if not src.is_dir():
        return False
    for path in sorted(src.rglob("*.py")):
        try:
            if "APIRouter(" in path.read_text(encoding="utf-8"):
                return True
        except OSError:
            continue
    return False


def _repo_module_facts(repo_root: Path) -> dict[str, dict[str, object]]:
    """Skimmed facts for every repo module, keyed by module name (sorted)."""
    facts: dict[str, dict[str, object]] = {}
    modules_dir = repo_root / "modules"
    if not modules_dir.is_dir():
        return facts
    for module_yaml in sorted(modules_dir.glob("*/module.yaml")):
        name = module_yaml.parent.name
        entry = _module_facts(module_yaml)
        entry["has_routers"] = _module_has_routers(module_yaml.parent)
        facts[name] = entry
    return facts


def _module_trace_patterns(
    name: str, facts: dict[str, object], owned: set[str] | None = None
) -> list[tuple[str, re.Pattern[str]]]:
    """``(dimension, pattern)`` pairs proving ``name`` leaks (issue #221).

    Dimensions map to the strict-absence list in §9.11: tables/schemas
    (module dir), routes (default mount and stable prefix), jobs/handlers
    (backend package), entities, navigation refs, OpenAPI paths (route
    patterns, scanned in the generated files and the kernel snapshot)
    and the UI bundle (frontend import). All case-insensitive like the
    hardcoded tripwires they generalize.
    """
    dashed = name.replace("_", "-")
    var = _frontend_var(name)
    patterns: list[tuple[str, re.Pattern[str]]] = [
        ("module name", re.compile(rf"(?i)\b{re.escape(name)}\b")),
        ("backend package", re.compile(rf"(?i)\berp_{re.escape(name)}\b")),
        ("frontend bundle", re.compile(rf"(?i)\bmodule-{re.escape(dashed)}\b")),
        ("frontend import", re.compile(rf"\b{re.escape(var)}\b")),
        ("default mount", re.compile(rf"/api/v1/m/{re.escape(name)}(?![\w])")),
        ("module dir", re.compile(rf"(?:^|[^\w])modules/{re.escape(name)}(?![\w])")),
    ]
    api_prefix = facts.get("api_prefix")
    if isinstance(api_prefix, str) and api_prefix:
        # A sub-path still counts (``/api/v1/webhooks/hooks``), but a
        # longer sibling (``/api/v1/webhooks2``) must not match.
        patterns.append(("stable prefix", re.compile(re.escape(api_prefix) + r"(?=$|[^\w])")))
    frontend_package = facts.get("frontend_package")
    if isinstance(frontend_package, str) and frontend_package:
        patterns.append(("frontend package", re.compile(re.escape(frontend_package) + r"(?![\w])")))
    # A backend package shared with a selected module is not a leak trace
    # (``owned`` holds the selected set's names: see ``_check_generic_traces``).
    python_package = facts.get("python_package")
    if (
        isinstance(python_package, str)
        and python_package
        and (owned is None or python_package not in owned)
    ):
        patterns.append(
            ("backend package name", re.compile(rf"(?i)\b{re.escape(python_package)}\b"))
        )
    python_deps = facts.get("python_deps")
    if isinstance(python_deps, list):
        for dep in sorted({str(item) for item in python_deps if isinstance(item, str)}):
            if owned is not None and dep in owned:
                continue
            patterns.append(("python dependency", re.compile(rf"(?i)\b{re.escape(dep)}\b")))
    debian = facts.get("debian")
    if isinstance(debian, list):
        for package in sorted({str(item) for item in debian if isinstance(item, str)}):
            if owned is not None and package in owned:
                continue
            patterns.append(("system package", re.compile(re.escape(package) + r"(?![\w.+-])")))
    settings = facts.get("settings")
    if isinstance(settings, list):
        for setting in sorted({str(item) for item in settings}):
            if owned is not None and setting in owned:
                continue
            patterns.append(("setting", re.compile(rf"\b{re.escape(setting)}\b")))
    entities = facts.get("entities")
    if isinstance(entities, list):
        for entity in sorted({str(item) for item in entities if isinstance(item, str)}):
            patterns.append(("entity", re.compile(rf"\b{re.escape(entity)}\b")))
    nav_refs = facts.get("nav_refs")
    if isinstance(nav_refs, list):
        for ref in sorted({str(item) for item in nav_refs if isinstance(item, str)}):
            patterns.append(("navigation ref", re.compile(re.escape(ref) + r"(?=$|[^\w])")))
    return patterns


def _repo_modules(repo_root: Path) -> list[str]:
    """Sorted module directory names (the absence proof is about these)."""
    modules_dir = repo_root / "modules"
    if not modules_dir.is_dir():
        return []
    return sorted(p.name for p in modules_dir.iterdir() if p.is_dir())


def _parse_named_modules(path: Path) -> tuple[str | None, list[str]]:
    """Parse a named distribution (PyYAML; CI runs this under ``uv run``).

    Returns ``(extends, [module names])``. Accepts ``- name: x``, ``- x``
    and mapping entries (anything else is ignored; schema validation
    happens in the CLI tests, not here).
    """
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return None, []
    if not isinstance(data, dict):
        return None, []
    extends = data.get("extends")
    extends_name = str(extends) if isinstance(extends, str) and extends else None
    modules: list[str] = []
    raw_modules = data.get("modules", [])
    if isinstance(raw_modules, list):
        for entry in raw_modules:
            if isinstance(entry, str) and re.fullmatch(r"[a-z0-9_]+", entry):
                modules.append(entry)
            elif isinstance(entry, dict):
                name = entry.get("name")
                if isinstance(name, str) and re.fullmatch(r"[a-z0-9_]+", name):
                    modules.append(name)
    return extends_name, modules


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
            accounting = ACCOUNTING_RE.search(text)
            if accounting:
                failures.append(
                    f"{label} mentions accounting ({accounting.group(0)!r}): "
                    "the optional accounting module must leave no trace"
                    " in a minimal build"
                )
            invoicing = INVOICING_RE.search(text)
            if invoicing:
                failures.append(
                    f"{label} mentions invoicing ({invoicing.group(0)!r}): "
                    "the optional invoicing module must leave no trace"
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
    req_text = _read(requirements) if requirements.is_file() else ""
    # Third-party pins live in a separate file from the module backend paths.
    thirdparty = build_dir / "backend-thirdparty-requirements.txt"
    thirdparty_text = _read(thirdparty) if thirdparty.is_file() else ""
    helm_text = _read(helm)
    entrypoint = build_dir / "entrypoint.sh"
    entrypoint_text = _read(entrypoint) if entrypoint.is_file() else ""
    scanned: list[tuple[str, str]] = [
        ("Dockerfile.backend", backend_text),
        ("Dockerfile.web", web_text),
        ("frontend index", index_text),
        ("compose file", compose_text),
        ("helm values", helm_text),
        ("backend requirements", req_text),
        ("backend third-party requirements", thirdparty_text),
        ("entrypoint", entrypoint_text),
    ]
    if distribution == "minimal":
        match = FORBIDDEN_RE.search(req_text)
        if match:
            failures.append(f"backend requirements mention {match.group(0)!r}")
        webhook = WEBHOOK_RE.search(req_text)
        if webhook:
            failures.append(f"backend requirements mention webhooks ({webhook.group(0)!r})")
        transfer = TRANSFER_RE.search(req_text)
        if transfer:
            failures.append(f"backend requirements mention import/export ({transfer.group(0)!r})")
        notification = NOTIFICATIONS_RE.search(req_text)
        if notification:
            failures.append(
                f"backend requirements mention notifications ({notification.group(0)!r})"
            )
        invoicing = INVOICING_RE.search(req_text)
        if invoicing:
            failures.append(f"backend requirements mention invoicing ({invoicing.group(0)!r})")
        if re.search(r"(?i)openpyxl", req_text):
            failures.append(
                "backend requirements mention openpyxl: the XLSX dependency is"
                " module-level (issue #223) and must not ship in a minimal build"
            )
        # Kernel-only images carry no module libraries and no system
        # packages: third-party pins and apt installs are selected-only.
        # Per-module leak dimensions come from the generic repo-derived
        # loop below (`python dependency` / `system package` trace
        # patterns); the two checks here are distribution-level invariants.
        if re.search(r"(?i)apt-get install", backend_text):
            failures.append(
                "Dockerfile.backend installs system libraries in a minimal build:"
                " system packages ship for selected modules only"
            )
        if thirdparty_text.strip():
            failures.append(
                "backend third-party requirements are non-empty in a minimal build:"
                " kernel-only images carry no module libraries"
            )
    elif req_text:
        for forbidden in forbidden_mods:
            if re.search(rf"(?i)\b{re.escape(forbidden)}\b", req_text):
                failures.append(f"backend requirements mention forbidden module {forbidden!r}")
                break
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
    else:
        for forbidden in forbidden_mods:
            if re.search(rf"(?i)\b{re.escape(forbidden)}\b", helm_text):
                failures.append(
                    f"helm values mention forbidden module {forbidden!r} "
                    f"(not in distribution '{distribution}')"
                )
                break
    failures.extend(_check_generic_traces(distribution, root, scanned))
    failures.extend(_check_kernel_snapshot(root))
    if distribution != "minimal":
        failures.extend(_check_presence(distribution, root, allowed, scanned))
    return failures


def _check_generic_traces(
    distribution: str, repo_root: Path, scanned: list[tuple[str, str]]
) -> list[str]:
    """Generic absence loop over every repo module (issue #221).

    The hardcoded tripwires above stay; this loop derives the module list
    and its trace patterns from ``modules/*/module.yaml`` instead, so a
    new module is covered without touching this script. For ``minimal``
    every repo module must leave no trace; otherwise only modules outside
    the distribution must not appear.
    """
    failures: list[str] = []
    facts = _repo_module_facts(repo_root)
    if distribution == "minimal":
        suspects = sorted(facts)
        allowed: set[str] = set()
        where = "in a minimal build"
    else:
        allowed = allowed_modules(distribution, repo_root)
        suspects = sorted(set(facts) - allowed)
        where = f"(not in distribution '{distribution}')"
    # Dependency, package and setting names owned by the selected modules are not
    # leak traces: two modules may legitimately share a library (for
    # example `openpyxl`, used by both import_export and reporting), so
    # suspect patterns skip names the allowed set already owns. Module
    # identity dimensions (name, dir, routes, entities, UI) stay strict.
    owned: set[str] = set()
    for mod in allowed:
        entry = facts.get(mod, {})
        for key in ("python_deps", "debian", "settings"):
            value = entry.get(key)
            if isinstance(value, list):
                owned.update(str(item) for item in value if isinstance(item, str))
        package = entry.get("python_package")
        if isinstance(package, str) and package:
            owned.add(package)
    # The sign-in service, part of every distribution, reads the mail relay's
    # settings under the same names as the notifications module.
    for source in sorted((repo_root / "apps" / "auth" / "src").glob("**/*.ts")):
        owned.update(re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", _read(source)))
    for name in suspects:
        for dimension, pattern in _module_trace_patterns(name, facts[name], owned):
            for label, text in scanned:
                if not text:
                    continue
                match = pattern.search(text)
                if match:
                    failures.append(
                        f"{label} mentions {name} ({dimension} {match.group(0)!r}) "
                        f"{where}: the optional {name} module must leave no trace"
                    )
                    break
    return failures


def _check_kernel_snapshot(repo_root: Path) -> list[str]:
    """The kernel snapshot carries no module surface, in any distribution.

    ``kernel.v1.json`` is built with no module routers, so any module
    trace in it means the split leaked: excluding a module must never
    change the kernel snapshot (issue #221 acceptance). The scan is
    structural — path keys, operation tags and schema names — because
    kernel descriptions may legitimately name modules as prose examples
    (for instance the enable endpoint documents the ``inventory`` bridge).
    """
    import json

    snapshot = repo_root / "apps" / "api" / "openapi" / "kernel.v1.json"
    if not snapshot.is_file():
        return []
    try:
        spec = json.loads(snapshot.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(spec, dict):
        return []
    paths = spec.get("paths", {})
    surface: list[str] = []
    if isinstance(paths, dict):
        surface.extend(str(path) for path in paths)
        for item in paths.values():
            if not isinstance(item, dict):
                continue
            for operation in item.values():
                if not isinstance(operation, dict):
                    continue
                tags = operation.get("tags", [])
                if isinstance(tags, list):
                    surface.extend(str(tag) for tag in tags)
    components = spec.get("components", {})
    if isinstance(components, dict):
        schemas = components.get("schemas", {})
        if isinstance(schemas, dict):
            surface.extend(str(name) for name in schemas)
    text = "\n".join(surface)
    failures: list[str] = []
    for name, facts in sorted(_repo_module_facts(repo_root).items()):
        for dimension, pattern in _module_trace_patterns(name, facts):
            match = pattern.search(text)
            if match:
                failures.append(
                    f"kernel snapshot mentions {name} "
                    f"({dimension} {match.group(0)!r}): kernel.v1.json must be "
                    "module-free in every distribution"
                )
                break
    return failures


def _check_presence(
    distribution: str,
    repo_root: Path,
    allowed: set[str],
    scanned: list[tuple[str, str]],
) -> list[str]:
    """Every listed module is fully present (the standard-direction proof).

    Mirrors the absence proof: a listed module must ship its migrations
    (backend COPY), its backend package (requirements path dep), its UI
    bundle (frontend import), its compose and helm entries, and its
    per-module OpenAPI snapshot when it registers routers. Anything else
    appearing is caught by the forbidden loops above.
    """
    texts = dict(scanned)
    facts = _repo_module_facts(repo_root)
    failures: list[str] = []
    for mod in sorted(allowed):
        if f"/src/modules/{mod} ./modules/{mod}" not in texts.get("Dockerfile.backend", ""):
            failures.append(
                f"Dockerfile.backend runtime misses allowed module {mod!r} "
                f"(distribution '{distribution}' must ship it fully)"
            )
        entry = facts.get(mod, {})
        if entry.get("python_package") and f"./modules/{mod}" not in texts.get(
            "backend requirements", ""
        ):
            failures.append(
                f"backend requirements miss allowed module {mod!r}: "
                f"its {entry['python_package']} backend (jobs, handlers, entities) "
                "must ship"
            )
        frontend_package = entry.get("frontend_package")
        if isinstance(frontend_package, str) and frontend_package:
            if _frontend_var(mod) not in texts.get("frontend index", ""):
                failures.append(
                    f"frontend index misses allowed module {mod!r}: "
                    f"its {frontend_package} UI bundle must ship"
                )
        elif _frontend_var(mod) in texts.get("frontend index", ""):
            failures.append(
                f"frontend index imports {_frontend_var(mod)} but module {mod!r} "
                "declares no frontend_package"
            )
        if not re.search(rf"(?i)\b{re.escape(mod)}\b", texts.get("helm values", "")):
            failures.append(
                f"helm values miss allowed module {mod!r} "
                f"(distribution '{distribution}' must list it)"
            )
        if entry.get("has_routers"):
            snapshot = repo_root / "apps" / "api" / "openapi" / "modules" / f"{mod}.json"
            if not snapshot.is_file():
                failures.append(
                    f"module OpenAPI snapshot missing: {snapshot.name} must be committed "
                    f"for module {mod!r} (it registers routers)"
                )
    return failures


def main(argv: list[str] | None = None) -> int:
    """Check a built distribution; return the exit code."""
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
