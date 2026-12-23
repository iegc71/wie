"""Sitios recordados (`~/.wie/sites.json`) y el grupo `wie sites`.

Nada de esto toca el servidor. Si no se puede leer o escribir, se avisa y el
comando sigue: un `sites.json` dañado no se borra ni se sobrescribe.
"""

from __future__ import annotations

import json
import os
import tempfile
from contextlib import suppress
from datetime import date
from pathlib import Path

import typer

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
from wie.cli import (
    _SSH_TARGET_RE,
    _aviso_echo,
    _error_echo,
    _exito_echo,
    _secundario_echo,
    _texto_echo,
    app,
)
from wie import finding, salva  # los módulos: pueden estar aún a medio importar
from wie.importar import _DOMINIO_RE, _si

sites_app = typer.Typer(help="Sitios que wie recuerda de veces anteriores.", no_args_is_help=True)
app.add_typer(sites_app, name="sites")


# La ruta se calcula en cada uso: los tests cambian la carpeta personal.
def carpeta() -> Path:
    return Path.home() / ".wie"


def _fichero() -> Path:
    return carpeta() / "sites.json"


def leer() -> dict[str, dict] | None:
    """Lo guardado; vacío si no hay fichero. None, con un aviso, si está dañado."""
    try:
        datos = json.loads(_fichero().read_text(encoding="utf-8-sig"))
        if not isinstance(datos, dict) or not all(isinstance(e, dict) for e in datos.values()):
            raise ValueError("no tiene la forma esperada")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        _aviso_echo(
            f"Aviso: no puedo leer {_fichero()} (dañado o sin permiso). No lo toco ni guardo "
            "nada en él: revísalo o bórralo tú.",
            err=True,
        )
        return None
    return datos


def conexion(
    dominio: str, entrada: dict, identity: Path | None, port: int | None
) -> tuple[str, Path | None, int | None] | None:
    """Servidor, clave y puerto para entrar en un sitio guardado; None si no valen.

    `identity` y `port` son lo escrito en la orden: mandan sobre lo guardado.
    """
    servidor = entrada.get("servidor")
    if not _DOMINIO_RE.match(dominio):
        return None
    if not isinstance(servidor, str) or not _SSH_TARGET_RE.fullmatch(servidor):
        return None
    if servidor.startswith("-"):  # ssh lo tomaría por una opción
        return None
    clave = entrada.get("identity")
    if identity is None and clave is not None:
        try:
            existe = isinstance(clave, str) and os.path.isfile(os.path.expanduser(clave))
        except ValueError:  # un carácter nulo en la ruta
            existe = False
        if not existe:
            return None
        identity = Path(clave)
    puerto = entrada.get("port")
    if port is None and puerto is not None:
        if type(puerto) is not int or not 1 <= puerto <= 65535:  # `True` no es un puerto
            return None
        port = puerto
    return servidor, identity, port


def _escribir(datos: dict) -> None:
    carpeta().mkdir(mode=0o700, exist_ok=True)
    # mkstemp crea el fichero ya con permisos 600.
    descriptor, temporal = tempfile.mkstemp(dir=carpeta(), prefix="sites-", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as f:
            try:
                json.dump(datos, f, indent=2)
            except RecursionError:  # se pudo leer, pero no volver a escribir
                raise OSError("tiene datos demasiado anidados") from None
        Path(temporal).replace(_fichero())
    finally:
        with suppress(OSError):
            Path(temporal).unlink(missing_ok=True)  # solo queda si algo ha fallado


def recordar(dominio: str, servidor: str, identity: Path | None, port: int | None) -> None:
    """Guarda cómo se ha entrado en un sitio. Si no puede, avisa y sigue."""
    datos = leer()
    if datos is None:
        return
    if dominio in datos and conexion(dominio, datos[dominio], None, None) is None:
        _aviso_echo(
            f"Aviso: conservo lo guardado de «{dominio}» aunque no es válido (¿sigue estando la "
            f"clave?). Para sustituirlo, ejecuta antes `wie sites forget {dominio}`.",
            err=True,
        )
        return
    datos[dominio] = {
        "servidor": servidor,
        "identity": None if identity is None else os.path.abspath(os.path.expanduser(identity)),
        "port": port,
        "visto": date.today().isoformat(),
    }
    try:
        _escribir(datos)
    except OSError as exc:
        _aviso_echo(f"Aviso: no pude guardar el sitio en {_fichero()} ({exc.strerror or exc}).", err=True)


def _describir(servidor: str, identity: Path | str | None, port: int | None) -> str:
    partes = [servidor]
    if port is not None:
        partes.append(f"puerto {port}")
    if identity is not None:
        partes.append(f"clave {identity}")
    return finding.limpio("  ".join(partes))


@sites_app.command("list")
def listar(
    as_json: bool = typer.Option(False, "--json", help="Salida JSON."),
) -> None:
    """Muestra los sitios guardados y cómo se entra en cada uno."""
    sitios = []
    for dominio, entrada in sorted((leer() or {}).items()):
        if conexion(dominio, entrada, None, None) is None:
            _aviso_echo(
                f"Aviso: ignoro «{finding.limpio(dominio)}»: lo guardado no es válido (¿sigue "
                "estando la clave?). `wie sites forget` lo quita.",
                err=True,
            )
            continue
        visto = entrada.get("visto")
        sitios.append(
            {
                "dominio": dominio,
                "servidor": entrada["servidor"],
                "identity": entrada.get("identity"),
                "port": entrada.get("port"),
                "visto": finding.limpio(visto) if isinstance(visto, str) else None,
            }
        )
    if as_json:
        salva._json("sites list", sitios=sitios)
        return
    if not sitios:
        _texto_echo("No hay sitios guardados. Se guardan al abrirlos.")
        return
    for s in sitios:
        _texto_echo(f"{s['dominio']}  {_describir(s['servidor'], s['identity'], s['port'])}")
        if s["visto"]:
            _secundario_echo(f"  visto el {s['visto']}")


@sites_app.command("forget")
def olvidar(
    dominio: str = typer.Argument(..., help="Dominio guardado (ver `wie sites list`)."),
) -> None:
    """Olvida un sitio guardado. En el servidor no cambia nada."""
    guardados = leer()
    if guardados is None:
        raise typer.Exit(code=1)
    nombre = dominio if dominio in guardados else dominio.strip().lower()
    if nombre not in guardados:
        _error_echo(f"Error: no hay ningún sitio guardado como «{finding.limpio(nombre)}».")
        raise typer.Exit(code=1)
    entrada = guardados[nombre]
    datos = _describir(str(entrada.get("servidor")), entrada.get("identity"), entrada.get("port"))
    _texto_echo(f"Se quitará de {_fichero()}: {finding.limpio(nombre)}  {datos}")
    _secundario_echo("En el servidor no se cambia nada.")
    if not _si("¿Olvidarlo? [s/n]"):
        _aviso_echo("Cancelado: no se ha cambiado nada.")
        raise typer.Exit(code=2)
    guardados = leer()  # otro `wie` puede haber guardado mientras se contestaba
    if guardados is None:
        raise typer.Exit(code=1)
    guardados.pop(nombre, None)
    try:
        _escribir(guardados)
    except OSError as exc:
        _error_echo(f"Error: no pude escribir {_fichero()} ({exc.strerror or exc}).")
        raise typer.Exit(code=1) from None
    _exito_echo("Olvidado.")
