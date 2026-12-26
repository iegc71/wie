"""`wie update`: plugins, temas y WordPress. Por ahora solo lista lo pendiente."""

from __future__ import annotations

import re
import shlex
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import typer

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
from wie.cli import _aviso_echo, _exito_echo, app
from wie import finding, importar, inspectors, vulnerabilities  # pueden estar a medio importar
from wie.importar import _ImportarError as WieError  # una sola clase de error

if TYPE_CHECKING:
    from wie.session import Sitio

_CAMPOS = "name,title,status,version,update,update_version,requires_php"
# El nombre es el de una carpeta del sitio y acabará en una orden de WP-CLI: una que se
# llame «--all» sería una opción.
_NOMBRE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
_VERSION = re.compile(r"\d+(\.\d+)*(-[A-Za-z0-9.]+)?")
_PHP_PEDIDO = re.compile(r"(\d{1,3})(?:\.(\d{1,3}))?(?!\d)")

# Control de versiones en la carpeta de cada uno (`propia`) o en una superior
# (`arriba`), como lo busca WP-CLI 3. Solo mira. Sin respuesta: no se sabe.
_VCS_SCRIPT = r"""
marca() { for m in .git .svn .hg; do [ -e "$1/$m" ] && { printf %s "$m"; return 0; }; done; return 1; }
superior() {
  d=$1
  while case $d in /*) :;; *) false;; esac; do
    d=${d%/*}
    marca "${d:-/}" >/dev/null && return 0
  done
  return 1
}
mira() {
  case $2 in /*) [ -d "$2" ] || return 0;; *) return 0;; esac
  F=$(cd -P "$2/$3" 2>/dev/null && pwd -P) || F=$2/$3
  if M=$(marca "$2/$3"); then R_=$M
  elif superior "$2/$3" || superior "$F"; then R_=arriba
  else R_=no; fi
  printf 'WIE\tvcs%s\t%s\n' "$1" "$R_"
}
P=$(wpx plugin path --skip-plugins --skip-themes 2>/dev/null | tail -n 1)
T=$(wpx theme path --skip-plugins --skip-themes 2>/dev/null | tail -n 1)
"""


@dataclass
class Pendiente:
    tipo: str  # "plugin", "theme" o "core"
    slug: str
    titulo: str
    ahora: str
    nueva: str
    salta: str = ""  # por qué no se actualiza; vacío: se puede
    en_git: bool = False  # hay control de versiones en una carpeta superior


def _session():
    """`wie.session`, al usarlo: importa `salva`, que puede estar a medio cargar arriba."""
    from wie import session

    return session


def _listado(s: Sitio, que: str, orden: str, clave: str) -> list[dict[str, str]]:
    """Lo que lista WP-CLI, todo en texto. Lo que no se pueda leer entero es un error:
    nunca se confunde con no tener nada pendiente."""
    wordpress = inspectors.wordpress
    hecho = wordpress._correr(s, f"wpx {orden} --format=json {importar._WP_RAPIDO}")
    if hecho is None:
        motivo = "se cortó la conexión o no terminó a tiempo"
    else:
        codigo, salida, errores = hecho
        if codigo:
            fallo = subprocess.CompletedProcess([], codigo, "", errores)
            motivo = finding.limpio(importar._detalle(fallo))
        else:
            lista = wordpress._lista(salida, clave)
            if lista:
                return [{k: wordpress._texto(v) for k, v in e.items()} for e in lista]
            # Sin nada que listar: vacío, `[]` o, en `core check-update`, una frase.
            ultima = salida.replace("\ufeff", "").strip().split("\n")[-1].strip()
            if ultima in ("", "[]") or (clave == "version" and ultima.startswith("Success:")):
                return []
            motivo = "la respuesta de WP-CLI no se entiende"
    raise WieError(
        f"no pude leer {que} ({motivo}). Revisa el sitio con `wie check` y vuelve a intentarlo."
    )


def _version_php(s: Sitio) -> str | None:
    try:
        return inspectors.php.recoger(s)["version"]
    except Exception:  # sin ella solo falta ese aviso
        return None


def _exige_php(pedido: str, hay: str) -> str:
    """El motivo para saltarlo si pide un PHP mayor que el del sitio; si no, vacío."""
    m = _PHP_PEDIDO.match(pedido)
    if not m or (int(m[1]), int(m[2] or 0)) <= tuple(map(int, hay.split("."))):
        return ""
    return f"exige PHP {m[0]} y el sitio usa {hay}"


def _mirar_versiones(s: Sitio, lista: list[Pendiente]) -> None:
    """Salta los que tienen control de versiones propio y marca los que lo tienen encima."""
    miradas = [p for p in lista if p.tipo != "core" and not p.salta]
    if not miradas:
        return
    ordenes = "".join(
        f'mira {i} "${"T" if p.tipo == "theme" else "P"}" {shlex.quote(p.slug)}\n'
        for i, p in enumerate(miradas)
    )
    hecho = inspectors.wordpress._correr(s, _VCS_SCRIPT + ordenes)
    claves = importar._parse_claves(hecho[1]) if hecho else {}
    for i, p in enumerate(miradas):
        visto = claves.get(f"vcs{i}")
        if visto in (".git", ".svn", ".hg"):
            p.salta = f"su carpeta tiene {visto}"
        elif visto == "arriba":
            p.en_git = True
        elif visto != "no":
            p.salta = "no pude comprobar si está bajo control de versiones"


def pendientes(s: Sitio) -> list[Pendiente]:
    """Plugins, temas y WordPress con versión nueva, en ese orden. Solo lectura."""
    listados = {
        tipo: _listado(s, que, f"{tipo} list --fields={_CAMPOS}", "name")
        for tipo, que in (("plugin", "la lista de plugins"), ("theme", "la lista de temas"))
    }
    nucleo = _listado(s, "las actualizaciones de WordPress", "core check-update", "version")

    lista, pedidos = [], []
    for tipo, elementos in listados.items():
        for e in elementos:
            if e.get("update") not in ("available", "unavailable"):
                continue
            p = Pendiente(
                tipo, e["name"], e.get("title", ""), e.get("version", ""),
                e.get("update_version", ""),
            )
            if not _NOMBRE.fullmatch(p.slug):
                p.salta = "nombre de carpeta raro: actualízalo a mano"
            elif e["update"] == "unavailable":
                p.salta = "no disponible: pide un WordPress o un PHP más nuevo, o es de pago sin paquete"
            lista.append(p)
            pedidos.append((p, e.get("requires_php", "")))

    if any(pedido for _, pedido in pedidos):
        php = _version_php(s)
        if php is None:
            _aviso_echo(
                "Aviso: no pude saber qué PHP usa el sitio, así que no he comprobado qué PHP "
                "exige cada actualización.",
                err=True,
            )
        else:
            for p, pedido in pedidos:
                p.salta = _exige_php(pedido, php) or p.salta

    _mirar_versiones(s, lista)

    if nucleo:
        versiones = [e["version"] for e in nucleo]
        validas = [v for v in versiones if _VERSION.fullmatch(v)]
        lista.append(
            Pendiente(
                "core", "core", "WordPress", s.info.get("wp_version") or "?",
                vulnerabilities.ordenar(validas or versiones)[-1],
                "" if validas else "no entiendo la versión que ofrece WordPress",
            )
        )
    return lista


def _mostrar(lista: list[Pendiente]) -> None:
    """Una fila por pendiente, numeradas. Con `typer.echo`: los corchetes no son formato."""
    filas = [("#", "Qué", "Ahora", "Nueva", "")]
    for n, p in enumerate(lista, 1):
        que = {"core": "WordPress", "theme": f"{p.slug} (tema)"}.get(p.tipo, p.slug)
        salta = f"{p.salta}: se salta" if p.salta else ""
        filas.append(
            (str(n), *(finding.limpio(x) or "-" for x in (que, p.ahora, p.nueva)), salta)
        )
    anchos = [max(len(fila[i]) for fila in filas) for i in range(4)]
    for *celdas, salta in filas:
        linea = "  ".join(f"{celda:<{ancho}}" for celda, ancho in zip(celdas, anchos, strict=True))
        typer.echo(f" {linea}  {finding.limpio(salta)}".rstrip())


@app.command("update")
def actualizar_command(
    servidor: str = typer.Argument(None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config."),
    sitio: str = typer.Argument(None, help="Dominio del sitio; si falta, se pregunta."),
    identity: Path = typer.Option(None, "-i", "--identity", help="Clave privada SSH."),
    port: int = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535),
    as_json: bool = typer.Option(False, "--json", help="Salida JSON; no cambia nada."),
) -> None:
    """Lista los plugins, temas y WordPress con versión nueva. No cambia nada."""
    with _session().abrir_sitio(
        servidor, sitio, identity, port, comando="update", as_json=as_json
    ) as s:
        lista = pendientes(s)
        if any(p.en_git for p in lista):
            _aviso_echo(
                "Aviso: hay control de versiones en una carpeta superior: actualizar dejará "
                "cambios sin guardar en git.",
                err=True,
            )
        if as_json:
            _session().emitir(
                "update",
                sitio=s.dominio,
                pendientes=[
                    {k: finding.limpio(v) if isinstance(v, str) else v for k, v in asdict(p).items()}
                    for p in lista
                ],
            )
        elif not lista:
            _exito_echo("Todo al día.")
        else:
            _mostrar(lista)
