"""Punto de entrada del CLI `wie`."""

from __future__ import annotations

import json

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
    (
        "como-migrar",
        "Explica cómo preparar el respaldo (wp-config.php, wp-content y BD) para importar",
        "wie como-migrar",
    ),
]

# Pasos para preparar a mano el respaldo que luego consume `wie import`:
# es el paso manual del caso real (docs/caso-01.md) que el CLI automatizará.
MIGRAR_PASOS: list[dict[str, str]] = [
    {
        "titulo": "Localiza el fichero wp-config.php",
        "detalle": (
            "Normalmente está en la raíz del sitio (junto a wp-admin/, "
            "wp-includes/ y wp-content/) o inmediatamente fuera de la carpeta "
            "del sitio, un nivel por encima de la raíz pública. Comprueba "
            "ambas ubicaciones. Solo necesitas saber dónde está: no lo abras "
            "ni copies su contenido a informes o chats, porque contiene "
            "contraseñas y salts."
        ),
    },
    {
        "titulo": "Comprime la carpeta wp-content",
        "detalle": (
            "Comprime la carpeta wp-content de la raíz del sitio en un zip "
            "(por ejemplo, wp-content.zip). Es donde viven temas, plugins, "
            "mu-plugins y uploads."
        ),
    },
    {
        "titulo": "Exporta la base de datos",
        "detalle": (
            "Exporta la base de datos a un fichero .sql (o .sql.gz). Si tienes "
            "WP-CLI en el origen: wp db export respaldo.sql. Como alternativa, "
            "usa la herramienta de tu hosting (phpMyAdmin o el panel). Es solo "
            "una exportación: no modifica el sitio original."
        ),
    },
    {
        "titulo": "Junta las tres piezas en un único zip",
        "detalle": (
            "Crea un único zip del respaldo con wp-content comprimido, la "
            "exportación de la base de datos y wp-config.php juntos, por "
            "ejemplo: respaldo-sitio.zip."
        ),
    },
    {
        "titulo": "Pasa la ubicación del zip a wie import",
        "detalle": (
            "Copia la ruta completa del zip en este Mac y pásasela al comando "
            "de importación, por ejemplo: wie import \"/ruta/respaldo-sitio.zip\" "
            "--into <destino>. Sin --apply, import solo mostrará qué haría; "
            "con --apply sustituirá wp-content, la base de datos y los ajustes "
            "de wp-config.php en el destino (conservando las credenciales del "
            "destino). Este comando de importación está todavía pendiente de "
            "crear: esta ayuda describe el paso manual previo."
        ),
    },
]

MIGRAR_AVISOS: list[str] = [
    "El zip contiene wp-config.php, así que contiene secretos: guárdalo en un sitio local seguro, no lo subas a git ni lo compartas.",
    "Si falta alguna de las tres piezas (wp-config.php, wp-content o la base de datos), el respaldo no está completo y no se debe importar.",
    "No descomprimas el respaldo directamente sobre el sitio destino: wie import lo extraerá aislado y lo escaneará antes de tocar nada.",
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


@app.command("como-migrar")
def como_migrar_command(
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Muestra la guía en JSON estable (para scripts y otros asistentes).",
    ),
) -> None:
    """Explica cómo preparar el respaldo de un sitio para migrarlo e importarlo con wie."""
    if as_json:
        typer.echo(
            json.dumps(
                {
                    "command": "como-migrar",
                    "title": "Cómo migrar un sitio WordPress",
                    "steps": [
                        {
                            "number": number,
                            "title": paso["titulo"],
                            "detail": paso["detalle"],
                        }
                        for number, paso in enumerate(MIGRAR_PASOS, start=1)
                    ],
                    "backup_contents": [
                        "wp-config.php",
                        "wp-content (comprimido)",
                        "base de datos exportada (.sql o .sql.gz)",
                    ],
                    "warnings": MIGRAR_AVISOS,
                    "next_command": 'wie import "/ruta/respaldo-sitio.zip" --into <destino>',
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    typer.echo("Cómo migrar un sitio WordPress")
    typer.echo(
        "Prepara a mano el respaldo del sitio original en un único zip y "
        "pásaselo después a `wie import`. Son tres pasos de preparación "
        "y uno de entrega:"
    )
    for number, paso in enumerate(MIGRAR_PASOS, start=1):
        typer.echo("")
        typer.echo(f"{number}. {paso['titulo']}")
        typer.echo(f"   {paso['detalle']}")
    typer.echo("")
    typer.echo("Avisos:")
    for aviso in MIGRAR_AVISOS:
        typer.echo(f"- {aviso}")
