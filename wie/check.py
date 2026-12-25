"""`wie check`: qué está mal en un sitio y con qué comando se arregla. Solo lectura."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import typer

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
from wie.cli import _colorear, _error_echo, _secundario_echo, _texto_echo, app
from wie import finding, inspectors, snapshot  # módulos: pueden estar aún a medio importar
from wie.importar import _WP_RAPIDO
from wie.importar import _ImportarError as WieError  # una sola clase de error

if TYPE_CHECKING:
    from wie.session import Sitio

# Riesgo en singular y en plural, para la última línea.
_PLURALES = {"alto": "altos", "medio": "medios", "bajo": "bajos", "info": "info"}


def _session():
    """`wie.session`, al usarlo: importa `salva`, que puede estar a medio cargar arriba."""
    from wie import session

    return session


def _elegir(only: str | None) -> list:
    """Los inspectores pedidos, en el orden de la lista. `ValueError` si alguno no existe."""
    todos = list(inspectors.INSPECTORES)
    if only is None:
        return todos
    validos = [i.NOMBRE for i in todos]
    pedidos = [n.strip().lower() for n in only.split(",") if n.strip()]
    malos = [n for n in pedidos if n not in validos]
    if malos or not pedidos:
        que = f"no reconoce «{finding.limpio(', '.join(malos))}»" if malos else "está vacío"
        raise ValueError(f"--only {que}. Nombres válidos: {', '.join(validos)}.")
    return [i for i in todos if i.NOMBRE in pedidos]


def _wordpress_carga(s: Sitio) -> bool:
    """¿Carga sin plugins ni temas? Es lo que necesitan los inspectores que lo usan."""
    try:
        r = snapshot._wp(s, f"wpx eval 'echo \"WIE_CARGA_OK\";' {_WP_RAPIDO}")
    except WieError:
        return False
    return r.returncode == 0 and "WIE_CARGA_OK" in r.stdout


def _sin_revisar(nombre: str, error: Exception) -> finding.Hallazgo:
    # De un error que no es de wie solo el tipo: el texto puede llevar datos del sitio.
    motivo = str(error) if isinstance(error, WieError) else f"error interno ({type(error).__name__})"
    return finding.Hallazgo(
        nombre, "sin revisar", f"no se pudo revisar: {motivo}", "desconocido", "info",
        f"Vuelve a intentarlo con `wie check --only {nombre}`.",
    )


def revisar(s: Sitio, elegidos: list, hoy: date) -> tuple[dict, list[finding.Hallazgo]]:
    """Pasa cada inspector. Uno que falla queda como hallazgo `info` y se sigue."""
    datos: dict[str, dict] = {}
    hallazgos: list[finding.Hallazgo] = []
    carga = None  # se mira una sola vez, y solo si algún inspector lo necesita
    cortada = False  # si no carga porque no hay conexión, no es el sitio
    for inspector in elegidos:
        if getattr(inspector, "NECESITA_WORDPRESS", False):
            if carga is None:
                carga = _wordpress_carga(s)
                cortada = not carga and not inspectors.web._conectado(s)
                if not carga and not cortada:
                    hallazgos.append(finding.Hallazgo(
                        "WordPress", "no carga",
                        "WordPress no carga: no he podido revisar lo que depende de él",
                        "confirmado", "alto", "Recupera el sitio.", f"wie rescue {s.dominio}",
                    ))
            if cortada:
                error = WieError("se cortó la conexión con el servidor.")
                hallazgos.append(_sin_revisar(inspector.NOMBRE, error))
            if not carga:
                continue
        try:
            recogido = inspector.recoger(s)
            nuevos = inspector.interpretar(recogido, hoy)
        except Exception as exc:  # un inspector roto no puede dejar sin revisar lo demás
            hallazgos.append(_sin_revisar(inspector.NOMBRE, exc))
            continue
        datos[inspector.NOMBRE] = recogido
        hallazgos.extend(nuevos)
    orden_de_riesgo = list(finding.RIESGOS)
    hallazgos.sort(key=lambda h: orden_de_riesgo.index(h.riesgo))
    return datos, hallazgos


def _limpiar(valor):
    """`limpio` en cada texto, también en las claves: llegan del servidor."""
    if isinstance(valor, str):
        return finding.limpio(valor)
    if isinstance(valor, dict):
        return {_limpiar(k): _limpiar(v) for k, v in valor.items()}
    if isinstance(valor, list | tuple):
        return [_limpiar(v) for v in valor]
    return valor


def _mostrar(hallazgos: list[finding.Hallazgo]) -> None:
    """Dos líneas por hallazgo, con el riesgo escrito (sin terminal no hay color), y el total."""
    if not hallazgos:
        _texto_echo("Sin hallazgos.")
        return
    for h in hallazgos:
        linea = f"● {h.riesgo.upper():<7}{finding.limpio(h.recurso)}: {finding.limpio(h.evidencia)}"
        typer.echo(_colorear(linea, finding.RIESGOS[h.riesgo]))
        _secundario_echo(f"         → {finding.limpio(h.orden or h.recomendacion)}")
    totales = []
    for riesgo in finding.RIESGOS:
        n = sum(h.riesgo == riesgo for h in hallazgos)
        if n:
            totales.append(f"{n} {riesgo if n == 1 else _PLURALES[riesgo]}")
    _texto_echo(f"\n{', '.join(totales)}.")


@app.command("check")
def revisar_command(
    servidor: str = typer.Argument(None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config."),
    sitio: str = typer.Argument(None, help="Dominio del sitio; si falta, se pregunta."),
    identity: Path = typer.Option(None, "-i", "--identity", help="Clave privada SSH."),
    port: int = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535),
    only: str = typer.Option(None, "--only", help="Solo estos inspectores, separados por comas."),
    as_json: bool = typer.Option(False, "--json", help="Salida JSON."),
) -> None:
    """Dice qué está mal en el sitio y con qué comando se arregla. Solo lectura."""
    try:
        elegidos = _elegir(only)  # antes de conectar
    except ValueError as exc:
        if as_json:
            _session().emitir("check", error=str(exc))
        else:
            _error_echo(f"Error: {exc}")
        raise typer.Exit(code=1) from None

    with _session().abrir_sitio(
        servidor, sitio, identity, port, comando="check", as_json=as_json
    ) as s:
        hoy = date.today()
        datos, hallazgos = revisar(s, elegidos, hoy)
        if as_json:
            _session().emitir(
                "check",
                sitio=s.dominio,
                fecha=hoy.isoformat(),
                datos=_limpiar(datos),
                hallazgos=_limpiar([asdict(h) for h in hallazgos]),
            )
        else:
            _mostrar(hallazgos)
        raise typer.Exit(code=finding.codigo(hallazgos))
