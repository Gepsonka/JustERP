---
title: Adding a CLI command group
sidebar_position: 10
---

The `erp` operator CLI is kernel groups (`modules`, `tenant`,
`metadata`, `distributions`, `kernel`, …) plus command groups
contributed by optional modules through the `erp.cli` entry-point group
(issue #224). `erp config …` only exists when the `config_as_code`
module is in the build; a minimal build's `erp --help` has no `config`
group.

## The contract

In the module's `pyproject.toml`:

```toml
[project.entry-points."erp.cli"]
config = "erp_config_as_code.cli:config_app"
```

The target must be a `typer.Typer` group whose name matches the entry
point (`config_app = typer.Typer(name="config", …)`). Discovery
(`discover_cli_groups` in `tools/erp-cli/src/erp_cli/cli.py`) loads the
group, fails fast on a wrong type, a name mismatch or a duplicate, and
`build_cli` adds it after the kernel groups. Pass `{}` for the
kernel-only CLI (minimal-build proof), or explicit groups in tests —
`None` (the default) discovers from the installed entry points.

Group code lives in the module (like the module's API router lives with
the module): it runs in the operator process with the platform
virtualenv, so it imports `erp_cli.*` helpers and kernel libraries, but
never another module. Keep the group import-light — importing it must
not require the module's runtime behind it.
