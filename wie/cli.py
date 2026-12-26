"""Punto de entrada del CLI `wie`."""

from __future__ import annotations

import atexit
import json
import re
import shutil
import shlex
import signal
import subprocess
import tarfile
import time
import sys
import gzip
import zipfile
import zlib
import tempfile
from collections.abc import Callable
from pathlib import Path

import typer
from rich.console import Console
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
    TimeRemainingColumn,
)
from rich.table import Table
from rich.theme import Theme

from wie import __version__
from wie.plataforma import (
    ES_WINDOWS,
    carpeta_descargas,
    consejo_conexion,
    opciones_conexion,
    preparar_consola,
)

app = typer.Typer(
    name="wie",
    help="WordPress Integrity Engine: auditar, migrar, respaldar y mantener sitios WordPress.",
    add_completion=True,
    no_args_is_help=True,
)
preparar_consola()
console = Console()


# Paleta del CLI: preguntas, texto normal, secundario, éxito, advertencia,
# error. El color solo se aplica cuando la salida es un terminal; sin
# terminal (tests, --json, redirecciones) el texto va sin ANSI.
COLOR_PREGUNTA = "#56C8D8"
COLOR_TEXTO = "#E0E0E0"
COLOR_SECUNDARIO = "#9299A5"
COLOR_EXITO = "#50C878"
COLOR_ADVERTENCIA = "#E5A94D"
COLOR_ERROR = "#F16B6B"


def _colorear(texto: str, color: str, *, err: bool = False) -> str:
    """Envuelve el texto en el ANSI de color verdadero del hex dado.

    `typer.style` no acepta colores hexadecimales en esta versión, así que
    se construye el escape `38;2;R;G;B` a mano. Sin terminal: texto plano.
    """
    stream = sys.stderr if err else sys.stdout
    if not stream.isatty():
        return texto
    r = int(color[1:3], 16)
    g = int(color[3:5], 16)
    b = int(color[5:7], 16)
    return f"\x1b[38;2;{r};{g};{b}m{texto}\x1b[0m"


def _texto_echo(message: str, err: bool = False) -> None:
    """Texto normal, en color de texto si hay terminal."""
    typer.echo(_colorear(message, COLOR_TEXTO, err=err), err=err)


def _secundario_echo(message: str, err: bool = False) -> None:
    """Información secundaria, en gris azulado si hay terminal."""
    typer.echo(_colorear(message, COLOR_SECUNDARIO, err=err), err=err)


def _aviso_echo(message: str, err: bool = False) -> None:
    """Advertencia, en ámbar si hay terminal."""
    typer.echo(_colorear(message, COLOR_ADVERTENCIA, err=err), err=err)


def _exito_echo(message: str, err: bool = False) -> None:
    """Éxito, en verde si hay terminal."""
    typer.echo(_colorear(message, COLOR_EXITO, err=err), err=err)


def _error_echo(message: str, err: bool = True) -> None:
    """Error en rojo de la paleta cuando stderr es un terminal.

    Sin ANSI si no hay terminal (tests, redirecciones): el texto es el
    mismo, solo cambia el color. Acepta `err` como sustituto directo de
    `typer.echo(..., err=True)`, pero siempre va a stderr.
    """
    del err
    typer.echo(_colorear(message, COLOR_ERROR, err=True), err=True)


def _preguntar(
    question: str, default: str | None = None, show_default: bool = True
) -> str:
    """Pregunta al usuario en color de pregunta si stdout es un terminal."""
    return typer.prompt(
        _colorear(question, COLOR_PREGUNTA),
        default=default,
        show_default=show_default,
    )

# (comando, descripción, ejemplo). Se amplía cuando existan más comandos.
COMMANDS: list[tuple[str, str, str]] = [
    ("help", "Muestra esta ayuda con comandos y ejemplos", "wie help"),
    (
        "migration-guide",
        "Explica cómo preparar el respaldo (wp-config.php, wp-content y BD) para importar",
        "wie migration-guide",
    ),
    (
        "export",
        "Descubre por SSH los sitios WordPress de un servidor y los lista para elegir",
        "wie export usuario@servidor -i ~/.ssh/clave.key -p 22",
    ),
    (
        "import",
        "Importa el zip de export en un VPS con WordPress limpio (prefijo, URL, cachés, Redis y DNS)",
        "wie import ~/Downloads/sitio.com.zip usuario@IP -i ~/.ssh/clave.key --domain sitio.com",
    ),
    (
        "backup",
        "Salvas diarias, semanales y mensuales de los sitios del VPS, y restauración por fecha",
        "wie backup schedule usuario@IP -i ~/.ssh/clave.key",
    ),
    (
        "sites",
        "Sitios que wie recuerda al abrirlos: verlos (list) y olvidarlos (forget)",
        "wie sites list",
    ),
    (
        "undo",
        "Vuelve atrás un cambio de wie desde su copia, o borra la copia (--delete)",
        "wie undo usuario@IP ejemplo.com",
    ),
    (
        "check",
        "Dice qué está mal en un sitio y con qué comando se arregla, sin cambiar nada",
        "wie check usuario@IP ejemplo.com",
    ),
    (
        "update",
        "Actualiza plugins, temas y WordPress, y repone lo que rompa la web",
        "wie update usuario@IP ejemplo.com",
    ),
    (
        "cache",
        "Cachés de un solo sitio: ver qué capas tiene (status)",
        "wie cache status usuario@IP ejemplo.com",
    ),
    (
        "cache",
        "Vacía las cachés de un solo sitio (flush)",
        "wie cache flush usuario@IP ejemplo.com",
    ),
    (
        "cache",
        "Activa la caché de objetos en Redis, con una prueba real (redis-enable)",
        "wie cache redis-enable usuario@IP ejemplo.com",
    ),
    (
        "cache",
        "Quita la caché de objetos en Redis (redis-disable)",
        "wie cache redis-disable usuario@IP ejemplo.com",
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
            "La carpeta wp-content de la raíz del sitio se comprime una sola vez, "
            "como carpeta completa, al crear el zip del sitio. "
            "Es donde viven temas, plugins, mu-plugins y uploads."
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
        "titulo": "Junta las tres piezas en el zip del sitio",
        "detalle": (
            "Crea el zip completo del sitio (<nombre-del-sitio>.zip): primero se "
            "comprime la carpeta wp-content y después se agregan a ese mismo zip "
            "la exportación de la base de datos y wp-config.php."
        ),
    },
    {
        "titulo": "Pasa la ubicación del fichero a wie import",
        "detalle": (
            "Copia la ruta completa del fichero en tu computadora y pásasela al "
            "comando de importación: wie import \"/ruta/<sitio>.zip\" usuario@IP "
            "-d <dominio>. El destino es un VPS con un WordPress limpio. Primero "
            "comprueba el zip y el VPS en solo lectura y, con tu confirmación, "
            "guarda una copia del destino y sustituye wp-content y la base de "
            "datos (conserva las credenciales del destino)."
        ),
    },
]

MIGRAR_AVISOS: list[str] = [
    "El zip contiene wp-config.php, así que contiene secretos: guárdalo en un sitio local seguro, no lo subas a git ni lo compartas.",
    "Si falta alguna de las tres piezas (wp-config.php, wp-content o la base de datos), el respaldo no está completo y no se debe importar.",
    "No descomprimas el respaldo sobre el sitio destino: pásale el zip tal cual a wie import, que lo comprueba entero antes de tocar nada.",
]


def _version_callback(value: bool) -> None:
    if value:
        _texto_echo(f"wie {__version__}")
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


@app.command("como-migrar", hidden=True)
@app.command("migration-guide")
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
                    "next_command": 'wie import "/ruta/<sitio>.zip" usuario@IP -d <dominio>',
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    _texto_echo("Cómo migrar un sitio WordPress")
    _texto_echo(
        "Prepara a mano el respaldo del sitio original en un único zip y "
        "pásaselo después a `wie import`. Son tres pasos de preparación "
        "y uno de entrega:"
    )
    for number, paso in enumerate(MIGRAR_PASOS, start=1):
        typer.echo("")
        _texto_echo(f"{number}. {paso['titulo']}")
        _secundario_echo(f"   {paso['detalle']}")
    typer.echo("")
    _aviso_echo("Avisos:")
    for aviso in MIGRAR_AVISOS:
        _texto_echo(f"- {aviso}")


# Destino SSH válido: alias de ~/.ssh/config o usuario@host (sin espacios ni guiones iniciales).
_SSH_TARGET_RE = re.compile(r"^[A-Za-z0-9._-]+(@[A-Za-z0-9._-]+)?$")

# Script remoto de descubrimiento (solo lectura): busca wp-config.php bajo el
# home (saltando mail/ y .cache/, que en un shared hosting pueden ser enormes),
# deduce la raíz WordPress (el propio directorio o un subdirectorio con
# wp-content/), y emite una línea CANDIDATE por sitio. Nunca lee wp-config.php:
# solo comprueba que existe (-f) y lee la versión pública de wp-includes/version.php.
# Sin `du`: medir cada wp-content en el descubrimiento hacía esperar minutos en
# silencio; el tamaño se medirá solo del sitio elegido, en el siguiente paso.
_EXPORTAR_REMOTE_SCRIPT = """
find -H "$HOME" -maxdepth 5 \\
  \\( -path "$HOME/mail" -prune \\) -o \\
  \\( -path "$HOME/.cache" -prune \\) -o \\
  -type f -name wp-config.php -print 2>/dev/null | head -n 50 | while IFS= read -r cfg; do
  dir=$(dirname "$cfg")
  root=""
  if [ -d "$dir/wp-content" ]; then
    root="$dir"
  else
    for sub in "$dir"/*/; do
      if [ -d "$sub/wp-content" ] && [ -f "$sub/wp-includes/version.php" ]; then
        root=${sub%/}
        break
      fi
    done
  fi
  [ -n "$root" ] || continue
  ver=$(awk -F "'" '/\\$wp_version =/{print $2; exit}' "$root/wp-includes/version.php" 2>/dev/null)
  printf 'CANDIDATE\\t%s\\t%s\\t%s\\n' "$root" "$cfg" "$ver"
done
"""


def _domain_from_path(path: str) -> str | None:
    """Deduce el dominio de la ruta típica; None si la carpeta no lo revela."""
    parts = [part for part in path.rstrip("/").split("/") if part]
    if not parts:
        return None
    if parts[-1] in {"public_html", "www", "html", "htdocs"}:
        # ~/domains/<dominio>/public_html, /var/www/vhosts/<dominio>/httpdocs
        # o /var/www/<dominio>/htdocs: el dominio es el abuelo de la carpeta web.
        if len(parts) >= 3 and parts[-3] in {"domains", "vhosts", "www"}:
            return parts[-2]
        return None
    return parts[-1]


def _parse_exportar_candidates(output: str) -> list[dict[str, str | None]]:
    """Convierte las líneas CANDIDATE del script remoto en candidatos únicos por raíz."""
    by_path: dict[str, dict[str, str | None]] = {}
    for line in output.splitlines():
        if not line.startswith("CANDIDATE\t"):
            continue
        fields = line.split("\t")
        if len(fields) == 4:
            # Formato actual: CANDIDATE, raíz, wp-config.php, versión (sin tamaño).
            _, path, wp_config, version = fields
            size = ""
        elif len(fields) == 5:
            # Formato anterior, con tamaño de wp-content: se sigue aceptando.
            _, path, wp_config, version, size = fields
        else:
            continue
        if path in by_path:
            continue
        by_path[path] = {
            "domain": _domain_from_path(path),
            "path": path,
            "wp_config_path": wp_config,
            "wordpress_version": version or None,
            "wp_content_size": size or None,
        }
    return [by_path[path] for path in sorted(by_path)]


def _is_subsequence(needle: str, haystack: str) -> bool:
    """True si las letras de `needle` están en `haystack` en el mismo orden (puede faltar alguna)."""
    it = iter(haystack)
    return all(char in it for char in needle)


def _candidate_display(candidate: dict[str, str | None]) -> str:
    return candidate["domain"] or candidate["path"] or ""


def _exact_candidate(
    name: str, candidates: list[dict[str, str | None]]
) -> dict[str, str | None] | None:
    """Candidato cuyo dominio, ruta o carpeta coincide exactamente (sin distinguir mayúsculas)."""
    wanted = name.strip().lower()
    for candidate in candidates:
        fields = [candidate["domain"], candidate["path"]]
        if candidate["path"]:
            fields.append(candidate["path"].rstrip("/").rsplit("/", 1)[-1])
        if any(field and field.lower() == wanted for field in fields):
            return candidate
    return None


def _suggest_candidate(
    name: str, candidates: list[dict[str, str | None]]
) -> dict[str, str | None] | None:
    """Sugerencia para un nombre mal escrito.

    Busca entre los listados uno que contenga las letras escritas en el mismo
    orden, pensando en una letra omitida (codelito -> codelisto) o en haber
    escrito solo una parte (codelisto -> codelisto.com). Gana el dominio;
    entre varios, el de longitud más parecida a lo escrito.
    """
    wanted = name.strip().lower()
    if not wanted:
        return None
    scored: list[tuple[int, int, str, dict[str, str | None]]] = []
    for candidate in candidates:
        for rank, field in enumerate([candidate["domain"], candidate["path"]]):
            if field and _is_subsequence(wanted, field.lower()):
                scored.append((rank, abs(len(field) - len(wanted)), field.lower(), candidate))
                break
    if not scored:
        return None
    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return scored[0][3]


def _prompt_site_selection(
    candidates: list[dict[str, str | None]],
) -> dict[str, str | None] | None:
    """Pregunta qué sitio exportar hasta acertar, confirmar una sugerencia o salir.

    Si el nombre no está en la lista y hay sugerencia, pregunta
    «tal vez quisiste decir ... [s/n]»: con «s» se usa la sugerencia y con
    «n» (o Enter) se vuelve a preguntar el nombre. Vacío o Ctrl+D: sin selección.
    """
    while True:
        try:
            name = _preguntar(
                "Escribe el nombre del sitio que quieres exportar (déjalo vacío para salir)",
                default="",
                show_default=False,
            )
        except typer.Abort:
            return None
        name = name.strip()
        if not name:
            return None
        exact = _exact_candidate(name, candidates)
        if exact is not None:
            return exact
        suggestion = _suggest_candidate(name, candidates)
        if suggestion is None:
            _aviso_echo("Ese nombre no aparece en la lista. Inténtalo de nuevo.")
            continue
        try:
            answer = _preguntar(
                f'Ese nombre no aparece en la lista, tal vez quisiste decir '
                f'"{_candidate_display(suggestion)}" [s/n]',
                default="n",
                show_default=False,
            )
        except typer.Abort:
            return None
        if answer.strip().lower() in {"s", "si", "sí", "y", "yes"}:
            return suggestion
        # Con «n» se vuelve a preguntar el nombre del sitio.


def _ask_retry(question: str) -> bool:
    """¿Otra opción antes de salir por completo? «s» reintenta; «n», Enter o Ctrl+D: no."""
    try:
        answer = _preguntar(question, default="n", show_default=False)
    except typer.Abort:
        return False
    return answer.strip().lower() in {"s", "si", "sí", "y", "yes"}


class _ExportDownloadError(Exception):
    """Fallo al obtener una pieza del respaldo; el mensaje dice qué hacer."""


def _default_downloads_dir() -> Path:
    """Carpeta de descargas del sistema operativo del usuario (~/Downloads)."""
    return carpeta_descargas()


def _ssh_options(
    identity: Path | None,
    port: int | None,
    control_path: Path,
    *,
    for_scp: bool = False,
) -> list[str]:
    """Opciones SSH comunes, con multiplexión: la passphrase se pide una sola vez.

    Ojo: en `ssh` el puerto es `-p`, pero en `scp` es `-P` mayúscula (la `-p`
    minúscula ya significa «conservar tiempos»); si se pasa `-p` a scp, el
    número de puerto se interpreta como un fichero más y la copia falla.
    """
    opts = opciones_conexion(control_path)
    if identity is not None:
        opts += ["-i", str(identity.expanduser())]
    if port is not None:
        opts += ["-P" if for_scp else "-p", str(port)]
    return opts


def _close_control_master(control_path: Path, servidor: str) -> None:
    """Cierra la conexión maestra SSH y borra su directorio temporal.

    Sin esto, la maestra seguiría viva hasta `ControlPersist` en el servidor;
    en un hosting compartido con límite de sesiones SSH, la conexión
    siguiente puede cerrarse nada más abrirla («Connection closed by ...»).
    Best effort: si ya no existe, no pasa nada.
    """
    if ES_WINDOWS:  # sin multiplexión no hay conexión maestra que cerrar
        shutil.rmtree(control_path.parent, ignore_errors=True)
        return
    try:
        subprocess.run(
            [
                "ssh",
                "-o",
                f"ControlPath={control_path}",
                "-O",
                "exit",
                "--",
                servidor,
            ],
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass
    shutil.rmtree(control_path.parent, ignore_errors=True)


def _run_download(cmd: list[str], accion: str) -> None:
    """Ejecuta scp/rsync en silencio; su salida solo se ve si fallan.

    La conexión ya está multiplexada desde el descubrimiento, así que estas
    piezas no necesitan prompts. En pantalla quedan solo las líneas de acción.
    """
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    except FileNotFoundError as exc:
        raise _ExportDownloadError(
            f"no se encontró el comando '{cmd[0]}' al {accion}. "
            "Instálalo o ejecuta wie desde un terminal donde esté en el PATH."
        ) from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        hint = f": {' | '.join(detail[-3:])}" if detail else ""
        raise _ExportDownloadError(
            f"falló al {accion} (código {result.returncode}){hint}. "
            "Revisa la conexión, la clave (-i) y el puerto (-p) y vuelve a ejecutar."
        )


def _make_progress() -> Progress:
    """Barra de progreso para stderr; desactivada si stderr no es un terminal."""
    return Progress(
        SpinnerColumn(style=COLOR_PREGUNTA),
        TextColumn(
            "[progress.description]{task.description}", style=COLOR_TEXTO
        ),
        BarColumn(
            bar_width=24,
            style=COLOR_SECUNDARIO,
            complete_style=COLOR_PREGUNTA,
            finished_style=COLOR_EXITO,
        ),
        TaskProgressColumn(style=COLOR_TEXTO),
        TimeRemainingColumn(),
        TimeElapsedColumn(),
        console=Console(
            stderr=True,
            theme=Theme(
                {
                    "progress.description": COLOR_TEXTO,
                    "progress.percentage": COLOR_TEXTO,
                    "progress.elapsed": COLOR_SECUNDARIO,
                    "progress.time_remaining": COLOR_SECUNDARIO,
                    "progress.remaining": COLOR_SECUNDARIO,
                }
            ),
        ),
        disable=not sys.stderr.isatty(),
    )


def _parse_table_sizes(output: str) -> dict[str, int]:
    """Convierte las líneas `tabla<TAB>bytes` del servidor en {tabla: bytes}."""
    sizes: dict[str, int] = {}
    for line in output.splitlines():
        name, sep, size = line.rpartition("\t")
        if sep and name and size.strip().isdigit():
            sizes[name] = int(size)
    return sizes


class _DbDumpProgress:
    """Barra de la exportación, que avanza por las tablas reales del volcado.

    mysqldump anuncia cada tabla con «-- Table structure for table `x`». Cada
    tabla pesa lo que ocupan sus datos en el servidor; dentro de una tabla se
    avanza con los bytes recibidos, sin pasar de su peso. Así el 100 % es la
    última tabla: comparar el volcado con el tamaño en disco de la BD (que
    incluye índices y espacio reservado) dejaba la barra parada a mitad.
    La barra no aparece hasta `start()`. Sin lista de tablas, es indeterminada.
    """

    _MARKER = re.compile(rb"\n-- Table structure for table `([^`\n]+)`")
    _TAIL = 300  # más que la marca con el nombre de tabla más largo posible

    def __init__(self, sizes: dict[str, int]) -> None:
        # +1: que una tabla vacía también cuente.
        self._weights = {name: size + 1 for name, size in sizes.items()}
        self._total = sum(self._weights.values()) or None
        self._progress = _make_progress()
        self._task = self._progress.add_task(
            "Exportando BD", total=self._total, start=False
        )
        self._tail = b""
        self._seen = 0
        self._done = 0
        self._current = 0
        self._in_table = 0

    def start(self) -> None:
        self._progress.start_task(self._task)
        self._progress.start()

    def feed(self, chunk: bytes) -> None:
        buffer = self._tail + chunk
        end = 0
        for match in self._MARKER.finditer(buffer):
            self._done += self._current
            self._current = self._weights.get(match.group(1).decode("utf-8", "replace"), 0)
            self._seen += 1
            end = match.end()
        self._in_table = len(buffer) - end if end else self._in_table + len(chunk)
        self._tail = buffer[max(end, len(buffer) - self._TAIL) :]
        if self._total:
            self._progress.update(
                self._task,
                completed=self._done + min(self._in_table, self._current),
                description=f"Exportando BD {self._seen}/{len(self._weights)}",
            )

    def finish(self) -> None:
        """Volcado terminado con éxito: la barra queda completa."""
        if self._total:
            self._progress.update(self._task, completed=self._total)

    def stop(self) -> None:
        self._progress.stop()


def _parse_db_size_bytes(output: str) -> int | None:
    """Primer entero (bytes) de la salida de tamaño; None si no hay número."""
    match = re.search(r"\d{1,3}(?:,\d{3})+|\d+", output)
    if not match:
        return None
    return int(match.group().replace(",", ""))


def _remote_wp_content_size(
    servidor: str, ssh_opts: list[str], remote_root: str
) -> int | None:
    """Tamaño en bytes de wp-content en el servidor (para la barra), o None."""
    script = f"du -sb -- {shlex.quote(remote_root + '/wp-content')} 2>/dev/null | cut -f1"
    try:
        result = subprocess.run(
            ["ssh", *ssh_opts, "--", servidor, script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=60,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    return _parse_db_size_bytes(result.stdout)


def _zip_info_from_member(member: tarfile.TarInfo) -> zipfile.ZipInfo:
    """ZipInfo en destino a partir de un miembro del tar, conservando modo/fecha."""
    name = member.name
    if member.isdir() and not name.endswith("/"):
        name += "/"
    info = zipfile.ZipInfo(name)
    info.create_system = 3  # Unix: el modo en external_attr se respeta en Linux/macOS.
    if member.isdir():
        info.external_attr = (((member.mode & 0xFFFF) | 0o040000) << 16) | 0x10
    elif member.issym():
        info.external_attr = 0o120777 << 16
    else:
        info.external_attr = (member.mode & 0xFFFF) << 16
    try:
        when = time.localtime(member.mtime)[:6]
    except (OSError, OverflowError, ValueError):
        when = (1980, 1, 1, 0, 0, 0)
    info.date_time = when if when[0] >= 1980 else (1980, 1, 1, 0, 0, 0)
    return info


def _remote_has_tar_gzip(servidor: str, ssh_opts: list[str]) -> bool:
    """¿El servidor puede comprimir en streaming (tar + gzip + bash)?"""
    script = (
        "command -v tar >/dev/null 2>&1 && command -v gzip >/dev/null 2>&1 "
        "&& command -v bash >/dev/null 2>&1 && echo WIE_TAR_OK"
    )
    try:
        result = subprocess.run(
            ["ssh", *ssh_opts, "--", servidor, script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=60,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and "WIE_TAR_OK" in result.stdout


def _stream_wp_content_targz_to_zip(
    servidor: str,
    ssh_opts: list[str],
    remote_root: str,
    dest_zip: Path,
    progress: Progress | None = None,
    task_id=None,
    total: int | None = None,
) -> None:
    """Comprime en el servidor en streaming y guarda el flujo sin recomprimir.

    `tar cf - | gzip -1` (con pipefail vía bash) envía `wp-content.tar.gz`
    ya comprimido por SSH; en el Mac esos bytes se guardan tal cual como
    única entrada del zip destino. Ni el Mac comprime ni se crea fichero
    temporal alguno en el servidor.

    La barra usa valores reales: `total` es el tamaño sin comprimir en el
    servidor (`du -sb`) y aquí el flujo se descomprime solo para contar
    los bytes sin comprimir que van llegando — se descartan, no se guardan
    ni se recomprimen. Descomprimir para contar cuesta una fracción de
    comprimir. Si `total` es None, la barra cuenta sin porcentaje.
    """
    inner = (
        f"set -o pipefail; tar cf - -C {shlex.quote(remote_root)} wp-content "
        f"| gzip -1"
    )
    script = f"bash -c {shlex.quote(inner)}"
    try:
        with tempfile.TemporaryFile(mode="w+b") as err_file:
            proc = subprocess.Popen(
                ["ssh", *ssh_opts, "--", servidor, script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=err_file,
            )
            assert proc.stdout is not None
            info = zipfile.ZipInfo("wp-content.tar.gz")
            info.create_system = 3
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o644 << 16
            received = 0
            counted = 0
            counting = True
            decompressor = zlib.decompressobj(wbits=31)
            try:
                with zipfile.ZipFile(dest_zip, "w") as zf, zf.open(
                    info, mode="w", force_zip64=True
                ) as out:
                    while True:
                        chunk = proc.stdout.read1(65536)
                        if not chunk:
                            break
                        out.write(chunk)
                        received += len(chunk)
                        if counting:
                            try:
                                counted += len(decompressor.decompress(chunk))
                            except zlib.error:
                                counting = False
                        if (
                            counting
                            and progress is not None
                            and task_id is not None
                        ):
                            completed = counted
                            if total is not None:
                                # El tar añade cabeceras/padding sobre `du`:
                                # la barra no pasa del total real.
                                completed = min(completed, total)
                            progress.update(task_id, completed=completed)
                    if counting:
                        counted += len(decompressor.flush())
            except BaseException:
                proc.terminate()
                raise
            finally:
                proc.stdout.close()
            returncode = proc.wait()
            if returncode != 0:
                err_file.seek(0)
                detail = [
                    line.strip()
                    for line in err_file.read().decode("utf-8", "ignore").splitlines()
                    if line.strip()
                ]
                hint = f": {' | '.join(detail[-3:])}" if detail else ""
                raise _ExportDownloadError(
                    f"falló al comprimir wp-content en el servidor en streaming "
                    f"(código {returncode}){hint}. Revisa la conexión, el espacio "
                    "en el servidor y vuelve a ejecutar."
                )
            if (
                counting
                and total is not None
                and progress is not None
                and task_id is not None
            ):
                progress.update(task_id, completed=total)
    except FileNotFoundError as exc:
        raise _ExportDownloadError(
            "no se encontró el comando 'ssh' al leer wp-content del servidor. "
            "Instala OpenSSH o ejecuta wie desde un terminal donde esté en el PATH."
        ) from exc


def _stream_wp_content_to_zip(
    servidor: str,
    ssh_opts: list[str],
    remote_root: str,
    dest_zip: Path,
    progress: Progress | None = None,
    task_id=None,
) -> None:
    """Lee wp-content del servidor en streaming y lo comprime en el zip destino.

    `tar cf -` en el servidor envía la carpeta sin comprimir por el stdout de
    SSH; aquí se lee miembro a miembro y cada fichero se escribe comprimido
    en el zip, con memoria constante. No se crea ningún fichero temporal ni
    en el servidor ni en el Mac para la carpeta completa.
    """
    script = f"tar cf - -C {shlex.quote(remote_root)} wp-content"
    try:
        with tempfile.TemporaryFile(mode="w+b") as err_file:
            proc = subprocess.Popen(
                ["ssh", *ssh_opts, "--", servidor, script],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=err_file,
            )
            assert proc.stdout is not None
            try:
                with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
                    with zipfile.ZipFile(
                        dest_zip, "w", zipfile.ZIP_DEFLATED
                    ) as zf:
                        for member in tar:
                            info = _zip_info_from_member(member)
                            if member.isdir():
                                zf.writestr(info, b"")
                                continue
                            if member.issym():
                                zf.writestr(info, member.linkname.encode())
                                continue
                            if not (member.isfile() or member.islnk()):
                                continue
                            src = tar.extractfile(member)
                            if src is None:
                                raise _ExportDownloadError(
                                    f"no se pudo leer '{member.name}' del servidor "
                                    "al comprimir wp-content (¿enlace duro sin destino "
                                    "en la carpeta?). Vuelve a ejecutar y pega este error."
                                )
                            info.compress_type = zipfile.ZIP_DEFLATED
                            with zf.open(info, mode="w", force_zip64=True) as out:
                                shutil.copyfileobj(src, out, 65536)
                            if progress is not None and task_id is not None:
                                progress.update(task_id, advance=member.size)
            except _ExportDownloadError:
                proc.terminate()
                raise
            except (tarfile.TarError, EOFError, OSError) as exc:
                proc.terminate()
                raise _ExportDownloadError(
                    f"falló al crear el zip en destino o al leer wp-content del servidor en streaming ({exc}). "
                    "Revisa la conexión y vuelve a ejecutar; pega este mensaje si sigue."
                ) from exc
            except BaseException:
                proc.terminate()
                raise
            finally:
                proc.stdout.close()
            returncode = proc.wait()
            if returncode != 0:
                err_file.seek(0)
                detail = [
                    line.strip()
                    for line in err_file.read().decode("utf-8", "ignore").splitlines()
                    if line.strip()
                ]
                hint = f": {' | '.join(detail[-3:])}" if detail else ""
                raise _ExportDownloadError(
                    f"falló al leer wp-content del servidor en streaming "
                    f"(código {returncode}){hint}. Revisa que 'tar' exista en el "
                    "servidor y vuelve a ejecutar."
                )
    except FileNotFoundError as exc:
        raise _ExportDownloadError(
            "no se encontró el comando 'ssh' al leer wp-content del servidor. "
            "Instala OpenSSH o ejecuta wie desde un terminal donde esté en el PATH."
        ) from exc


def _add_to_site_zip(zip_path: Path, local_file: Path, arcname: str) -> None:
    """Agrega un fichero ya preparado al zip del sitio, sin recomprimirlo."""
    info = zipfile.ZipInfo(arcname)
    info.compress_type = zipfile.ZIP_STORED
    with zipfile.ZipFile(zip_path, "a") as zf:
        zf.writestr(info, local_file.read_bytes())



# Script remoto de comprobación previa: ¿hay WP-CLI en el servidor y qué
# herramienta nativa de volcado (mysqldump/mariadb-dump) existe si no lo hay?
# Emite una línea WIE_PREFLIGHT\t<wpbin>\t<dump> (campos vacíos si no existen).
_REMOTE_PREFLIGHT_SCRIPT = r"""
wpbin=""
for candidate in wp "$HOME/bin/wp" /usr/local/bin/wp; do
  if [ "$candidate" = "wp" ]; then
    if command -v wp >/dev/null 2>&1; then wpbin=wp; break; fi
  elif [ -x "$candidate" ]; then
    wpbin=$candidate; break
  fi
done
dump=""
if command -v mysqldump >/dev/null 2>&1; then
  dump=mysqldump
elif command -v mariadb-dump >/dev/null 2>&1; then
  dump=mariadb-dump
fi
printf 'WIE_PREFLIGHT\t%s\t%s\n' "$wpbin" "$dump"
"""

# Lee las credenciales del wp-config.php DENTRO del servidor y deja en "$@" las
# opciones de conexión. Lo comparten la consulta de tablas y mysqldump.
_REMOTE_DB_CREDENTIALS = r"""
extract() {
  line=$(grep -E "^[[:space:]]*define.*['\"]${1}['\"]" "$cfg" | head -n 1)
  v=$(printf %s "$line" | awk -F"'" '{print $4}')
  if [ -z "$v" ]; then
    v=$(printf %s "$line" | awk -F'"' '{print $4}')
  fi
  printf %s "$v"
}
dbname=$(extract DB_NAME)
dbuser=$(extract DB_USER)
dbpass=$(extract DB_PASSWORD)
dbhost=$(extract DB_HOST)
if [ -z "$dbname" ] || [ -z "$dbuser" ]; then
  echo "wie: no se pudieron leer DB_NAME/DB_USER de wp-config.php en el servidor" >&2
  exit 3
fi
[ -n "$dbhost" ] || dbhost=localhost
case "$dbhost" in
  *:/*) set -- --host="${dbhost%%:*}" --socket="${dbhost#*:}" ;;
  *:*) set -- --host="${dbhost%%:*}" --port="${dbhost##*:}" ;;
  *) set -- --host="$dbhost" ;;
esac
MYSQL_PWD=$dbpass
export MYSQL_PWD
"""

# Script remoto de exportación con la vía nativa (sin WP-CLI): mysqldump con
# las credenciales leídas del wp-config.php DENTRO del servidor. Nunca se
# imprimen ni salen del servidor; solo llega el volcado por stdout.
# --no-defaults (como hace WP-CLI): un ~/.my.cnf del hosting tendría prioridad
# sobre MYSQL_PWD y entraría con otra contraseña. --no-tablespaces: evita pedir
# el privilegio PROCESS, que un usuario de shared hosting no tiene.
_REMOTE_MYSQLDUMP_SCRIPT = _REMOTE_DB_CREDENTIALS + r"""
extra="--routines --events"
if ! "$dumpbin" --no-defaults --no-tablespaces --no-data --no-create-info $extra "$@" -u "$dbuser" "$dbname" >/dev/null 2>&1; then
  if "$dumpbin" --no-defaults --no-tablespaces --no-data --no-create-info "$@" -u "$dbuser" "$dbname" >/dev/null 2>&1; then
    echo "wie: sin permiso para exportar rutinas y eventos; se exportan solo tablas y triggers" >&2
    extra=""
  fi
fi
"$dumpbin" --no-defaults --no-tablespaces --single-transaction --triggers $extra "$@" -u "$dbuser" "$dbname"
"""


# Tablas de la BD y bytes de datos de cada una, para la barra de exportación.
_REMOTE_TABLE_SIZES_SCRIPT = _REMOTE_DB_CREDENTIALS + r"""
client=$(command -v mysql || command -v mariadb)
[ -n "$client" ] || exit 4
"$client" --no-defaults -N -B "$@" -u "$dbuser" -e "SELECT TABLE_NAME, COALESCE(DATA_LENGTH,0) FROM information_schema.TABLES WHERE TABLE_SCHEMA=DATABASE() AND TABLE_TYPE='BASE TABLE'" "$dbname"
"""


def _remote_table_sizes(
    servidor: str, ssh_opts: list[str], remote_config: str
) -> dict[str, int]:
    """Bytes de datos por tabla según el servidor; vacío si no se puede saber."""
    script = f"cfg={shlex.quote(remote_config)}\n" + _REMOTE_TABLE_SIZES_SCRIPT
    try:
        result = subprocess.run(
            ["ssh", *ssh_opts, "--", servidor, script],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=60,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {}
    if result.returncode != 0:
        return {}
    return _parse_table_sizes(result.stdout)


def _parse_preflight(output: str) -> tuple[str, str]:
    """Extrae (wpbin, dump) de la línea WIE_PREFLIGHT; valida ambos valores."""
    for line in output.splitlines():
        if line.startswith("WIE_PREFLIGHT\t"):
            fields = line.split("\t")
            wpbin = fields[1] if len(fields) > 1 else ""
            dump = fields[2] if len(fields) > 2 else ""
            if wpbin and not re.fullmatch(r"[A-Za-z0-9._/-]+", wpbin):
                wpbin = ""
            if dump not in {"mysqldump", "mariadb-dump"}:
                dump = ""
            return wpbin, dump
    return "", ""


def _remote_preflight(
    servidor: str, ssh_opts: list[str]
) -> tuple[str, str]:
    """Chequea en el servidor (primero) si hay WP-CLI o un volcado nativo."""
    cmd = ["ssh", *ssh_opts, "--", servidor, _REMOTE_PREFLIGHT_SCRIPT]
    try:
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    except FileNotFoundError as exc:
        raise _ExportDownloadError(
            "no se encontró el comando 'ssh' al comprobar el servidor. "
            "Instala OpenSSH o ejecuta wie desde un terminal donde esté en el PATH."
        ) from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        hint = f": {' | '.join(detail[-3:])}" if detail else ""
        raise _ExportDownloadError(
            f"falló al comprobar el servidor (código {result.returncode}){hint}. "
            "Revisa la conexión, la clave (-i) y el puerto (-p) y vuelve a ejecutar."
        )
    return _parse_preflight(result.stdout)


def _remote_db_export_script(
    remote_root: str, remote_config: str, wpbin: str, dump_tool: str
) -> str:
    """Script remoto para exportar la BD por stdout, según la comprobación previa."""
    if wpbin:
        return f"{shlex.quote(wpbin)} db export - --path={shlex.quote(remote_root)}"
    return (
        f"cfg={shlex.quote(remote_config)}\n"
        f"dumpbin={shlex.quote(dump_tool)}\n"
        + _REMOTE_MYSQLDUMP_SCRIPT
    )


def _dump_db(
    db_cmd: list[str],
    local_db: Path,
    on_chunk: Callable[[bytes], None] | None = None,
) -> tuple[str | None, list[str]]:
    """Vuelca la BD por SSH a `local_db` (.sql.gz).

    Devuelve (motivo del fallo o None, líneas de stderr del servidor). Un
    volcado vacío cuenta como fallo aunque el comando termine con código 0.
    `on_chunk` recibe cada bloque en cuanto llega (para la barra).
    """
    try:
        with tempfile.TemporaryFile(mode="w+b") as err_file:
            proc = subprocess.Popen(db_cmd, stdout=subprocess.PIPE, stderr=err_file)
            assert proc.stdout is not None
            with local_db.open("wb") as raw, gzip.GzipFile(
                filename="", mode="wb", fileobj=raw, mtime=0
            ) as gz:
                try:
                    while True:
                        chunk = proc.stdout.read1(65536)
                        if not chunk:
                            break
                        gz.write(chunk)
                        if on_chunk is not None:
                            on_chunk(chunk)
                except BaseException:
                    proc.terminate()
                    raise
                dumped = gz.tell()
            proc.stdout.close()
            returncode = proc.wait()
            err_file.seek(0)
            detail = [
                line.strip()
                for line in err_file.read().decode("utf-8", "ignore").splitlines()
                if line.strip()
            ]
    except FileNotFoundError as exc:
        raise _ExportDownloadError(
            "no se encontró el comando 'ssh' al exportar la base de datos. "
            "Instala OpenSSH o ejecuta wie desde un terminal donde esté en el PATH."
        ) from exc
    if returncode == 0 and dumped:
        return None, detail
    code = f"código {returncode}" if returncode else "volcado vacío"
    message = " | ".join(detail[-3:]) or "el servidor no dio ningún mensaje"
    return f"{code}: {message}", detail


def _export_db(
    servidor: str,
    ssh_opts: list[str],
    remote_root: str,
    remote_config: str,
    local_db: Path,
) -> None:
    """Exporta la BD con WP-CLI y, si no está o falla, con mysqldump."""
    wpbin, dump_tool = _remote_preflight(servidor, ssh_opts)
    if not wpbin and not dump_tool:
        raise _ExportDownloadError(
            "el servidor no tiene WP-CLI ni mysqldump/mariadb-dump para exportar "
            "sin mostrar credenciales. Instala WP-CLI en el servidor (o pide a tu "
            "hosting que lo active) o exporta la BD desde el panel (phpMyAdmin) "
            "como .sql.gz y pásamelo para importarlo."
        )

    # (nombre, WP-CLI, herramienta nativa) en orden de preferencia.
    methods: list[tuple[str, str, str]] = []
    if wpbin:
        methods.append(("WP-CLI", wpbin, ""))
    if dump_tool:
        methods.append((dump_tool, "", dump_tool))

    # Primero se encuentra un método que funcione; hasta que no llega el primer
    # byte de un volcado no se anuncia el método ni se dibuja la barra.
    _secundario_echo("Buscando la forma de exportarla en este servidor...")
    sizes = _remote_table_sizes(servidor, ssh_opts, remote_config)
    failures: list[str] = []
    for name, method_wp, method_dump in methods:
        if method_wp:
            label = name
        elif failures:
            label = f"{name} (vía nativa; WP-CLI está, pero no pudo exportar)"
        else:
            label = f"{name} (vía nativa; no hay WP-CLI)"
        bar = _DbDumpProgress(sizes)
        started = False

        def on_chunk(chunk: bytes) -> None:
            nonlocal started
            if not started:
                started = True
                _secundario_echo(f"Método: {label}")
                bar.start()
            bar.feed(chunk)

        script = _remote_db_export_script(
            remote_root, remote_config, method_wp, method_dump
        )
        try:
            failure, detail = _dump_db(
                ["ssh", *ssh_opts, "--", servidor, script], local_db, on_chunk
            )
            if failure is None:
                bar.finish()
        finally:
            bar.stop()
        if failure is None:
            # Avisos propios del script remoto (p. ej. exportación sin rutinas).
            for line in detail:
                if line.startswith("wie: "):
                    _aviso_echo(f"Aviso: {line.removeprefix('wie: ')}")
            return
        failures.append(f"{name} ({failure})")

    # Que no quede un .sql.gz vacío o a medias que parezca un respaldo válido.
    local_db.unlink(missing_ok=True)
    raise _ExportDownloadError(
        "falló al exportar la base de datos con " + "; con ".join(failures) + ". "
        "Pega este mensaje para diagnosticarlo, o exporta la BD desde el panel "
        "del hosting (phpMyAdmin)."
    )


def _download_pieces(
    selected: dict[str, str | None],
    servidor: str,
    identity: Path | None,
    port: int | None,
    dest_zip: Path,
    control_path: Path,
) -> None:
    """Descarga las piezas y deja el zip completo en `dest_zip`.

    `wp-config.php` y la BD van a un temporal local mínimo (directorio
    temporal del sistema, borrado siempre al salir). `wp-content` no se
    descarga como carpeta: se lee del servidor en streaming y se comprime
    en destino al vuelo. Muestra una línea por acción, tal como ocurre.
    """
    remote_root = selected["path"] or ""
    remote_config = selected["wp_config_path"] or ""
    ssh_opts = _ssh_options(identity, port, control_path)

    with tempfile.TemporaryDirectory(prefix="wie-exportar-piezas-") as tmp:
        workdir = Path(tmp)
        local_config = workdir / "wp-config.php"
        _texto_echo("Buscando fichero de configuración wp-config.php")
        _run_download(
            [
                "scp",
                *_ssh_options(identity, port, control_path, for_scp=True),
                "--",
                f"{servidor}:{remote_config}",
                str(local_config),
            ],
            "guardar wp-config.php",
        )

        _texto_echo("Exportando base de datos")
        local_db = workdir / "respaldo.sql.gz"
        _export_db(servidor, ssh_opts, remote_root, remote_config, local_db)

        # Lo lento va al final y con aviso: streamed desde el servidor y
        # comprimido en destino, sin carpeta intermedia en el Mac.
        _texto_echo("Comprimiendo wp-content, suele demorar unos minutos...")
        with _make_progress() as progress:
            if _remote_has_tar_gzip(servidor, ssh_opts):
                # Comprime el hosting en streaming; el Mac solo guarda los
                # bytes ya comprimidos (CPU local casi nula, red comprimida).
                # La barra cuenta bytes sin comprimir reales: total con
                # `du -sb` en el servidor y conteo descomprimiendo aquí.
                total = _remote_wp_content_size(servidor, ssh_opts, remote_root)
                task = progress.add_task(
                    "Descargando y comprimiendo wp-content", total=total
                )
                _stream_wp_content_targz_to_zip(
                    servidor, ssh_opts, remote_root, dest_zip, progress, task, total
                )
            else:
                total = _remote_wp_content_size(servidor, ssh_opts, remote_root)
                task = progress.add_task(
                    "Descargando y comprimiendo wp-content", total=total
                )
                _stream_wp_content_to_zip(
                    servidor, ssh_opts, remote_root, dest_zip, progress, task
                )
        _secundario_echo("Agregando base de datos y wp-config.php al zip del sitio...")
        _add_to_site_zip(dest_zip, local_db, "respaldo.sql.gz")
        _add_to_site_zip(dest_zip, local_config, "wp-config.php")

@app.command("exportar", hidden=True)
@app.command("export")
def exportar_command(
    servidor: str | None = typer.Argument(
        None,
        help="Destino SSH: alias de ~/.ssh/config o usuario@host (ejemplo: usuario@mi-servidor).",
    ),
    identity: Path | None = typer.Option(
        None,
        "-i",
        "--identity",
        help="Fichero de clave privada SSH. SSH te pedirá su clave en el terminal si la tiene.",
    ),
    port: int | None = typer.Option(
        None,
        "-p",
        "--port",
        help="Puerto SSH (por defecto, el de ~/.ssh/config o el 22).",
        min=1,
        max=65535,
    ),
    as_json: bool = typer.Option(
        False,
        "--json",
        help="Muestra el resultado en JSON estable (para scripts y otros asistentes).",
    ),
) -> None:
    """Descubre por SSH los sitios WordPress de un servidor, eliges uno y descarga sus piezas.

    El descubrimiento busca wp-config.php bajo el home remoto (nunca lo lee),
    sin dar el dominio. Al elegir un sitio, descarga wp-config.php, wp-content
    y la base de datos (vía WP-CLI en el servidor), comprime la carpeta en un zip
    con el nombre del sitio (`<sitio>.zip`), le agrega la BD y el wp-config.php,
    y lo copia a la ubicación que indiques (por defecto, Descargas).
    """
    if not servidor:
        examples = [
            "wie export usuario@mi-servidor -i ~/.ssh/mi-clave.key -p 19199",
            "wie export mi-alias-ssh",
            "wie export usuario@mi-servidor --json",
        ]
        if as_json:
            typer.echo(
                json.dumps(
                    {
                        "command": "exportar",
                        "error": (
                            "Falta el destino SSH. Estructura correcta: "
                            "wie export <usuario@host|alias> [-i clave] [-p puerto] [--json]"
                        ),
                        "examples": examples,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            _error_echo("Error: falta el destino SSH (servidor).", err=True)
            _secundario_echo(
                "Estructura correcta: wie export <usuario@host|alias> [-i clave] [-p puerto] [--json]",
                err=True,
            )
            _secundario_echo("Ejemplos:", err=True)
            for example in examples:
                _secundario_echo(f"  {example}", err=True)
            _secundario_echo("Usa `wie export --help` para ver todas las opciones.", err=True)
        raise typer.Exit(code=1)
    if not _SSH_TARGET_RE.match(servidor):
        _error_echo(
            f"Error: '{servidor}' no parece un destino SSH válido. "
            "Usa un alias de ~/.ssh/config o usuario@host, sin espacios.",
            err=True,
        )
        raise typer.Exit(code=1)
    if identity is not None and not identity.expanduser().is_file():
        _error_echo(
            f"Error: no existe el fichero de clave '{identity}'. "
            "Comprueba la ruta con -i (por ejemplo, -i ~/.ssh/mi-clave.key).",
            err=True,
        )
        raise typer.Exit(code=1)

    # Una sola conexión SSH multiplexada para descubrimiento y descarga:
    # la passphrase se pide una vez y el resto de piezas la reutilizan.
    control_dir = Path(tempfile.mkdtemp(prefix="wie-exportar-"))
    control_path = control_dir / "control"
    atexit.register(_close_control_master, control_path, servidor)
    ssh_cmd: list[str] = [
        "ssh",
        *_ssh_options(identity, port, control_path),
        "--",
        servidor,
        _EXPORTAR_REMOTE_SCRIPT,
    ]

    # Progreso a stderr (no ensucia el --json) y stderr de ssh HEREDADO: si se
    # capturara, el prompt de confianza del host quedaría invisible y el
    # terminal parecería bloqueado tras teclear la passphrase. Solo se captura
    # stdout, que trae las líneas CANDIDATE del script remoto.
    _secundario_echo(
        f"Buscando WordPress en {servidor} por SSH (solo lectura; "
        "si la clave está cifrada, SSH te pedirá la passphrase)...",
        err=True,
    )
    # Paso 1: conectar (aquí SSH pide la passphrase si la clave está cifrada,
    # sin spinner de por medio para que el prompt se vea limpio). La conexión
    # queda multiplexada para el escaneo. El comando es `:` (builtin del
    # shell): no necesita ningún binario en el servidor, frecuente en shells
    # limitados de hosting compartido donde `true` puede no existir.
    auth_cmd = ["ssh", *_ssh_options(identity, port, control_path), "--", servidor, ":"]
    while True:
        try:
            auth_result = subprocess.run(auth_cmd, stdin=subprocess.DEVNULL, check=False)
            if auth_result.returncode != 0:
                # Un «Connection closed by ...» al abrir la conexión puede ser
                # un corte transitorio del servidor (carga, límite de
                # sesiones): un reintento tras una pausa lo distingue de un
                # fallo permanente.
                time.sleep(3)
                auth_result = subprocess.run(auth_cmd, stdin=subprocess.DEVNULL, check=False)
        except FileNotFoundError:
            _error_echo(
                "Error: no se encontró el comando 'ssh'. Instala OpenSSH o ejecuta wie "
                "desde un terminal con ssh en el PATH.",
                err=True,
            )
            raise typer.Exit(code=1) from None
        if auth_result.returncode == 0:
            break
        if _ask_retry("¿Reintentar la conexión? [s/n]"):
            continue
        manual = "ssh"
        if identity is not None:
            manual += f" -i {identity}"
        if port is not None:
            manual += f" -p {port}"
        manual += f" {servidor} :"
        _error_echo(
            f"Error: falló la conexión SSH con '{servidor}' (ver el mensaje de "
            "SSH justo arriba). Comprueba que el alias o usuario@host, la "
            "clave (-i) y el puerto (-p) son los correctos. Si el mensaje es "
            "«Connection closed by ...», el servidor cortó la conexión al "
            "abrirla: espera un minuto —los intentos repetidos pueden "
            "bloquear temporalmente la IP— y vuelve a intentarlo. Para "
            f"probar la conexión a mano: {manual}"
            + consejo_conexion(),
            err=True,
        )
        raise typer.Exit(code=1)

    # Paso 2: escanear. Ya autenticados no hay prompts: spinner seguro.
    _secundario_echo("Buscando sitios...", err=True)
    while True:
        try:
            with _make_progress() as progress:
                progress.add_task("Buscando sitios", total=None)
                result = subprocess.run(
                    ssh_cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace",
                    timeout=300,
                    check=False,
                )
        except FileNotFoundError:
            _error_echo(
                "Error: no se encontró el comando 'ssh'. Instala OpenSSH o ejecuta wie "
                "desde un terminal con ssh en el PATH.",
                err=True,
            )
            raise typer.Exit(code=1) from None
        except subprocess.TimeoutExpired:
            if _ask_retry("¿Reintentar la búsqueda? [s/n]"):
                continue
            _error_echo(
                "Error: el descubrimiento por SSH tardó demasiado (300 s). "
                "Prueba con menos sitios en el servidor o revisa la conexión.",
                err=True,
            )
            raise typer.Exit(code=1) from None

        if result.returncode == 0:
            break
        if _ask_retry("¿Reintentar la búsqueda? [s/n]"):
            continue
        # El stderr de ssh ya se ha visto en el terminal (heredado); solo queda
        # resumirlo y decir qué comprobar. stdout puede traer texto del script.
        detail = (result.stdout or "").strip().splitlines()
        hint = f" ({detail[-1]})" if detail else ""
        _error_echo(
            f"Error: falló la conexión SSH con '{servidor}'{hint}. "
            "Comprueba que el alias o usuario@host, la clave (-i) y el puerto (-p) "
            "son los correctos y vuelve a intentarlo.",
            err=True,
        )
        raise typer.Exit(code=1)

    candidates = _parse_exportar_candidates(result.stdout)
    if as_json:
        typer.echo(
            json.dumps(
                {
                    "command": "exportar",
                    "mode": "discovery",
                    "server": servidor,
                    "candidates": candidates,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    elif candidates:
        table = Table(
            title=f"Sitios WordPress en {servidor}",
            title_style=COLOR_TEXTO,
            header_style=COLOR_PREGUNTA,
            style=COLOR_TEXTO,
        )
        table.add_column("Dominio", style="bold")
        table.add_column("Ruta")
        table.add_column("WordPress")
        for candidate in candidates:
            table.add_row(
                candidate["domain"] or "(sin dominio en la ruta)",
                candidate["path"] or "",
                candidate["wordpress_version"] or "?",
            )
        console.print(table)
        selected = _prompt_site_selection(candidates)
        if selected is None:
            _aviso_echo("Sin selección: no se ha exportado nada. Vuelve a ejecutar `wie export` cuando quieras elegir un sitio.")
            raise typer.Exit(code=2)
        _texto_echo(
            f'Sitio seleccionado: "{_candidate_display(selected)}" ({selected["path"]}). '
            "Voy a preparar la descarga de las piezas:"
        )

        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", _candidate_display(selected)).strip("-") or "sitio"

        # Primero la ubicación: si se cancela aquí, no se ha descargado nada
        # ni en el servidor ni en el Mac, y el destino queda validado antes
        # de gastar minutos en transferir. Un destino no válido no sale:
        # avisa en rojo y vuelve a preguntar la ubicación.
        default_downloads = _default_downloads_dir()
        final_dest: Path | None = None
        while final_dest is None:
            try:
                location = _preguntar(
                    f"Agrega la ubicación donde quieres descargarlo [{default_downloads}]",
                    default=str(default_downloads),
                    show_default=False,
                )
            except typer.Abort:
                _aviso_echo("Sin descarga: no se ha descargado nada.")
                raise typer.Exit(code=2) from None
            if location.strip().lower() in {"n", "no"}:
                _aviso_echo("Sin descarga: no se ha descargado nada.")
                raise typer.Exit(code=2)
            dest_dir = Path(location).expanduser()
            if dest_dir.is_file():
                _error_echo(
                    f"Error: '{dest_dir}' es un fichero, no una carpeta. "
                    "Elige otra ubicación.",
                    err=True,
                )
                continue
            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                _error_echo(
                    f"Error: no se pudo crear la carpeta de destino '{dest_dir}' ({exc}). "
                    "Elige otra ubicación.",
                    err=True,
                )
                continue
            candidate_dest = dest_dir / f"{slug}.zip"
            if not candidate_dest.exists():
                final_dest = candidate_dest
                break
            _error_echo(
                f"Error: ya existe '{candidate_dest}'. No se ha descargado nada todavía.",
                err=True,
            )
            if _ask_retry(
                f"El fichero '{candidate_dest.name}' ya existe, ¿quieres sobreescribirlo? [s/n]"
            ):
                final_dest = candidate_dest
            else:
                _aviso_echo("Sin descarga: no se ha descargado nada.")
                raise typer.Exit(code=2)

        def _cancel_cleanup(signum, frame):
            # Cierre del terminal (SIGHUP) o SIGTERM durante la descarga/
            # compresión: fuera el zip parcial, sin quedarse a medias.
            try:
                final_dest.unlink(missing_ok=True)
            except OSError:
                pass
            raise SystemExit(128 + signum)

        previous_handlers = {}
        for signal_name in ("SIGTERM", "SIGHUP"):
            sig = getattr(signal, signal_name, None)
            if sig is not None:
                previous_handlers[sig] = signal.signal(sig, _cancel_cleanup)
        try:
            while True:
                try:
                    _download_pieces(
                        selected, servidor, identity, port, final_dest, control_path
                    )
                    break
                except KeyboardInterrupt:
                    final_dest.unlink(missing_ok=True)
                    _aviso_echo("Exportación cancelada. Fichero parcial borrado.")
                    raise typer.Exit(code=130) from None
                except _ExportDownloadError as exc:
                    final_dest.unlink(missing_ok=True)
                    _error_echo(
                        f"Error: {exc} No se ha creado el fichero final; el parcial se ha borrado.",
                        err=True,
                    )
                except OSError as exc:
                    final_dest.unlink(missing_ok=True)
                    _error_echo(
                        f"Error: falló al preparar la descarga ({exc}). "
                        "El fichero parcial se ha borrado; revisa el espacio en disco.",
                        err=True,
                    )
                if not _ask_retry("¿Intentar la descarga otra vez? [s/n]"):
                    raise typer.Exit(code=1)
        finally:
            for sig, previous in previous_handlers.items():
                signal.signal(sig, previous)

        _exito_echo("Fichero de descarga listo.")
        _exito_echo(f"Descarga lista en: {final_dest}")
        _aviso_echo(
            "Contiene wp-config.php (secretos): guárdalo en un lugar seguro y no lo subas a git."
        )
    else:
        _aviso_echo(
            f"Sin resultados: no se encontró ningún WordPress bajo el home remoto de '{servidor}'. "
            "Si sabes el dominio o la carpeta, el siguiente paso lo buscará directamente ahí."
        )

    if not candidates:
        raise typer.Exit(code=2)


# Registra `wie import` (módulo aparte; reutiliza los helpers de arriba).
from wie import importar as _importar  # noqa: E402,F401
# `wie backup` usa los helpers de importar: se registra después.
from wie import salva as _salva  # noqa: E402,F401
# `wie sites` usa los dos anteriores.
from wie import sites as _sites  # noqa: E402,F401
# `wie undo` usa todo lo anterior.
from wie import undo as _undo  # noqa: E402,F401
from wie import cache as _cache  # noqa: E402,F401
from wie import check as _check  # noqa: E402,F401
from wie import update as _update  # noqa: E402,F401
