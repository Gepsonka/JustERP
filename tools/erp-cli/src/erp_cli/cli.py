"""Operator CLI: modules, tenants, metadata checks, dev runner.

Kernel command groups (``modules``, ``tenant``, ``metadata``, ...) are
always present. Optional modules contribute their own groups through the
``erp.cli`` entry-point group (issue #224): ``erp config ...`` only
exists when the ``config_as_code`` module is in the build. A minimal
build has no contributed group — ``erp --help`` shows no ``config``.
"""

from __future__ import annotations

from collections.abc import Mapping
from importlib.metadata import entry_points

import typer
from erp_core.data import Component, acting_as
from erp_core.db import MissingDatabaseUrlError
from erp_core.kernel.access_guards import register_kernel_guards

from erp_cli.build import build as build_command
from erp_cli.db import db_app
from erp_cli.dev import dev
from erp_cli.distributions import distributions_app
from erp_cli.i18n import i18n_app
from erp_cli.kernel import kernel_app
from erp_cli.metadata import metadata_app
from erp_cli.modules import modules_app
from erp_cli.records import records_app
from erp_cli.schema import check as check_schema
from erp_cli.schema import revision
from erp_cli.service_accounts import service_account_app
from erp_cli.tenant import tenant_app

__all__ = ["CLI_ENTRY_POINT_GROUP", "app", "build_cli", "discover_cli_groups"]

#: Entry-point group modules register a ``typer.Typer`` command group in
#: (``ARCHITECTURE.md`` §9.11: the kernel never names a module, so groups
#: are discovered, not imported). Entry-point names must match the
#: group's ``typer`` name.
CLI_ENTRY_POINT_GROUP = "erp.cli"


db_app.command("revision")(revision)
db_app.command("check")(check_schema)


class CliGroupError(ValueError):
    """A contributed CLI group that fails to load (startup error, fail fast)."""


def discover_cli_groups(group: str = CLI_ENTRY_POINT_GROUP) -> dict[str, typer.Typer]:
    """Load contributed ``typer.Typer`` command groups from ``group``.

    Entry-point names must match the loaded group's name; anything else
    fails fast with :class:`CliGroupError`. A group with no entry points
    yields an empty mapping (a minimal build has no ``config`` group).
    """
    found: dict[str, typer.Typer] = {}
    for entry_point in entry_points(group=group):
        try:
            loaded = entry_point.load()
        except Exception as exc:
            raise CliGroupError(
                f"Entry point '{entry_point.name}' ({entry_point.value}) in group "
                f"'{group}' failed to load: {exc}"
            ) from exc
        if not isinstance(loaded, typer.Typer):
            raise CliGroupError(
                f"Entry point '{entry_point.name}' in group '{group}' must expose a "
                f"typer.Typer group, got {type(loaded).__name__} "
                f"({entry_point.value}). Export 'config_app = typer.Typer(name=...)'. "
            )
        loaded_name = loaded.info.name
        if loaded_name != entry_point.name:
            raise CliGroupError(
                f"Entry point '{entry_point.name}' in group '{group}' loaded a group "
                f"named {loaded_name!r}: names must match."
            )
        if entry_point.name in found:
            raise CliGroupError(
                f"Duplicate CLI group '{entry_point.name}' in group '{group}': two "
                "distributions register the same entry-point name."
            )
        found[entry_point.name] = loaded
    return found


def build_cli(groups: Mapping[str, typer.Typer] | None = None) -> typer.Typer:
    """Build the ``erp`` CLI: kernel groups always, contributions when present.

    :param groups: Contributed command groups (``None`` discovers them
        from the ``erp.cli`` entry points; pass ``{}`` for the kernel-only
        minimal CLI, or explicit groups in tests).
    """
    # The kernel access and tenancy guards (issue #360), before any write.
    register_kernel_guards()
    cli = typer.Typer(
        name="erp",
        help=(
            "JustERP operator CLI: migrate the database, install/upgrade modules, "
            "provision tenants, "
            "check compiled metadata, run the dev loop."
        ),
    )
    cli.add_typer(db_app)
    cli.add_typer(i18n_app)
    cli.add_typer(distributions_app)
    cli.add_typer(kernel_app)
    cli.add_typer(modules_app)
    cli.add_typer(tenant_app)
    cli.add_typer(service_account_app)
    cli.add_typer(records_app)
    cli.add_typer(metadata_app)
    resolved_groups = groups if groups is not None else discover_cli_groups()
    for name in sorted(resolved_groups):
        cli.add_typer(resolved_groups[name])
    cli.command("dev")(dev)
    cli.command("build")(build_command)

    @cli.command()
    def version() -> None:
        typer.echo("erp 0.1.0")

    return cli


app = build_cli()


def main() -> None:
    """Console entry point: run :data:`app`, reporting a missing database URL plainly.

    :func:`erp_core.db.resolve_database_url` raises a plain
    :class:`~erp_core.db.MissingDatabaseUrlError` (the kernel does not
    depend on Typer); the CLI turns it into a usage error, exit code 2.
    """
    try:
        with acting_as(Component.CLI):
            app()
    except MissingDatabaseUrlError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise SystemExit(2) from exc


if __name__ == "__main__":
    main()
