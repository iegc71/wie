"""Punto de entrada del CLI `wie`."""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

from wie import __version__

app = typer.Typer(
    name="wie",
    help="WordPress Integrity Engine: auditar, migrar, respaldar y mantener sitios WordPress.",
    add_completion=True,
    no_args_is_help=True,
)
console = Console()

# (comando, descripción, ejemplo). Se amplía cuando existan más comandos.
COMMANDS: list[tuple[str, str, str]] = [
    ("help", "Muestra esta ayuda con comandos y ejemplos", "wie help"),
]


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"wie {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        help="Muestra la versión y sale.",
        callback=_version_callback,
        is_eager=True,
    ),
) -> None:
    """WordPress Integrity Engine."""


@app.command("help")
def help_command() -> None:
    """Lista los comandos disponibles con descripción y ejemplos."""
    table = Table(title="Comandos de wie")
    table.add_column("Comando", style="bold")
    table.add_column("Descripción")
    table.add_column("Ejemplo", style="cyan")
    for name, description, example in COMMANDS:
        table.add_row(name, description, example)
    console.print(table)
    console.print("Usa [bold]wie <comando> --help[/bold] para ver las opciones de cada uno.")
