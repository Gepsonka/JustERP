"""Operator CLI: modules, tenants, metadata checks, dev runner."""

from __future__ import annotations

import typer

from erp_cli.build import build as build_command
from erp_cli.config import config_app
from erp_cli.dev import dev
from erp_cli.distributions import distributions_app
from erp_cli.i18n import i18n_app
from erp_cli.kernel import kernel_app
from erp_cli.metadata import metadata_app
from erp_cli.modules import modules_app
from erp_cli.tenant import tenant_app

app = typer.Typer(
    name="erp",
    help=(
        "JustERP operator CLI: install/upgrade modules, provision tenants, "
        "check compiled metadata, run the dev loop."
    ),
)
app.add_typer(config_app)
app.add_typer(i18n_app)
app.add_typer(distributions_app)
app.add_typer(kernel_app)
app.add_typer(modules_app)
app.add_typer(tenant_app)
app.add_typer(metadata_app)
app.command("dev")(dev)
app.command("build")(build_command)


@app.command()
def version() -> None:
    typer.echo("erp 0.1.0")


if __name__ == "__main__":
    app()
