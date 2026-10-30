"""Typer CLI: erp modules install/upgrade, tenant create."""

from __future__ import annotations

import typer

from erp_cli.modules import modules_app

app = typer.Typer(name="erp")
app.add_typer(modules_app)


@app.command()
def version() -> None:
    typer.echo("erp 0.1.0")


if __name__ == "__main__":
    app()
