"""`wie check`: qué está mal en un sitio y con qué comando se arregla. Solo lectura."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import typer

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
from wie.cli import (
    COLOR_ADVERTENCIA,
    _colorear,
    _error_echo,
    _secundario_echo,
    _texto_echo,
    app,
)
from wie import finding, inspectors, snapshot  # módulos: pueden estar aún a medio importar
from wie.importar import _WP_RAPIDO
from wie.importar import _ImportarError as WieError  # una sola clase de error

if TYPE_CHECKING:
    from wie.session import Sitio

# Riesgo en singular y en plural, para la última línea.
_PLURALES = {"alto": "altos", "medio": "medios", "bajo": "bajos", "info": "info"}
_NO_REVISADO = "no se pudo revisar: "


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


def _motivo(error: Exception) -> str:
    # De un error que no es de wie solo el tipo: el texto puede llevar datos del sitio.
    return str(error) if isinstance(error, WieError) else f"error interno ({type(error).__name__})"


def _sin_revisar(nombre: str, error: Exception) -> finding.Hallazgo:
    return finding.Hallazgo(
        nombre, "sin revisar", f"{_NO_REVISADO}{_motivo(error)}", "desconocido", "info",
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


def _un_sitio(s: Sitio, elegidos: list, hoy: date, resultado: dict) -> None:
    """Revisa un sitio de `--all`; `error` si no se puede dar por revisado."""
    datos, hallazgos = revisar(s, elegidos, hoy)
    resultado.update(datos=datos, hallazgos=hallazgos)
    fallidos = [h for h in hallazgos if h.tipo == "sin revisar"]
    # Algunos inspectores se tragan el corte y solo dejan algo «desconocido».
    if any(h.confianza == "desconocido" for h in hallazgos) and not inspectors.web._conectado(s):
        resultado["error"] = "se cortó la conexión con el servidor."
    elif fallidos and not datos and not any(h.riesgo in ("alto", "medio") for h in hallazgos):
        resultado["error"] = fallidos[0].evidencia.removeprefix(_NO_REVISADO)


def revisar_todos(acceso, elegidos: list, hoy: date) -> tuple[dict, list[dict]]:
    """El servidor una vez y el resto sitio a sitio. Un sitio que falla no detiene a los demás."""
    del_servidor = [i for i in elegidos if i.NOMBRE == "server"]
    por_sitio = [i for i in elegidos if i.NOMBRE != "server"]
    servidor: dict = {"datos": {}, "hallazgos": []}
    pendiente = bool(del_servidor)
    sitios = []
    candidatos = acceso.descubrir()
    for n, candidato in enumerate(candidatos, 1):
        ruta = candidato["path"] or ""
        _secundario_echo(
            f"Revisando {finding.limpio(ruta)} ({n} de {len(candidatos)})...", err=True
        )
        resultado = {
            "sitio": _session()._dominio_de(candidato),  # None: solo lo dice su `home`
            "ruta": ruta, "error": None, "datos": {}, "hallazgos": [],
        }
        sitios.append(resultado)
        try:
            s = acceso.abrir(candidato)  # cada uno con su propio remoto
            resultado["sitio"] = s.dominio
            if pendiente:  # hace falta un sitio abierto: el primero que se deje
                pendiente = False
                servidor["datos"], servidor["hallazgos"] = revisar(s, del_servidor, hoy)
            _un_sitio(s, por_sitio, hoy, resultado)
        except Exception as exc:  # un sitio roto no puede dejar sin revisar los demás
            resultado["error"] = _motivo(exc)
    if pendiente:
        servidor["hallazgos"] = [_sin_revisar("server", WieError("no pude abrir ningún sitio."))]
    return servidor, sitios


def _linea(resultado: dict, solo_servidor: bool) -> tuple[str, str]:
    """Lo que se dice de un sitio en una línea, y su color."""
    hallazgos = resultado["hallazgos"]
    error = resultado["error"] and f"{_NO_REVISADO}{_session()._sanear(resultado['error'])}"
    # Lo ya confirmado no se esconde porque lo demás no se pudiera revisar.
    if error and not any(h.riesgo in ("alto", "medio") for h in hallazgos):
        return error, COLOR_ADVERTENCIA
    if solo_servidor:
        return "solo se ha mirado el servidor", finding.RIESGOS["info"]
    cuentas = []
    for riesgo in ("alto", "medio"):
        n = sum(h.riesgo == riesgo for h in hallazgos)
        cuentas.append(f"{n} {riesgo if n == 1 else _PLURALES[riesgo]}")
    cuentas = ", ".join(cuentas)
    if not hallazgos:
        return f"{cuentas} · sin hallazgos", finding.RIESGOS["bajo"]
    grave = hallazgos[0]  # `revisar` los ordena
    texto = f"{cuentas} · {finding.limpio(grave.recurso)}: {finding.limpio(grave.evidencia)}"
    sin_mirar = sum(h.riesgo == "info" and h.confianza == "desconocido" for h in hallazgos[1:])
    if error:
        texto += f" · {error}"
    elif sin_mirar:
        texto += f" · {sin_mirar} sin comprobar"
    return texto, finding.RIESGOS[grave.riesgo]


def _mostrar_todos(servidor: dict, sitios: list[dict], elegidos: list, acceso_ssh: str) -> None:
    nombres = [i.NOMBRE for i in elegidos]
    if "server" in nombres:
        _texto_echo("Servidor:")
        _mostrar(servidor["hallazgos"])
        typer.echo("")
    dominios = [r["sitio"] for r in sitios]
    etiquetas = []
    for r in sitios:
        etiqueta = r["sitio"] or r["ruta"]
        if r["sitio"] and dominios.count(r["sitio"]) > 1:
            etiqueta += f" ({r['ruta']})"
        etiquetas.append(finding.limpio(etiqueta))
    ancho = max(map(len, etiquetas))
    for etiqueta, resultado in zip(etiquetas, sitios, strict=True):
        texto, color = _linea(resultado, nombres == ["server"])
        typer.echo(_colorear(f"{etiqueta:<{ancho}}  {texto}", color))
    _secundario_echo(f"\nDetalle de un sitio: wie check {acceso_ssh} <dominio>")


def _todos(
    servidor: str | None, identity: Path | None, port: int | None, elegidos: list, as_json: bool
) -> None:
    """`check --all`. Sale siempre con `typer.Exit`."""
    with _session().abrir_servidor(
        servidor, None, identity, port, comando="check", as_json=as_json
    ) as acceso:
        hoy = date.today()
        del_servidor, sitios = revisar_todos(acceso, elegidos, hoy)
        hallazgos = [*del_servidor["hallazgos"], *(h for r in sitios for h in r["hallazgos"])]
        if as_json:
            _session().emitir(
                "check",
                servidor={
                    "datos": _limpiar(del_servidor["datos"]),
                    "hallazgos": _limpiar([asdict(h) for h in del_servidor["hallazgos"]]),
                },
                sitios=[
                    {
                        "sitio": r["sitio"],
                        "ruta": finding.limpio(r["ruta"]),
                        "error": r["error"] and _session()._sanear(r["error"]),
                        "fecha": hoy.isoformat(),
                        "datos": _limpiar(r["datos"]),
                        "hallazgos": _limpiar([asdict(h) for h in r["hallazgos"]]),
                    }
                    for r in sitios
                ],
            )
        else:
            _mostrar_todos(del_servidor, sitios, elegidos, acceso.servidor)
        fallo = any(r["error"] for r in sitios)
        raise typer.Exit(code=2 if fallo else finding.codigo(hallazgos))


@app.command("check")
def revisar_command(
    servidor: str = typer.Argument(None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config."),
    sitio: str = typer.Argument(None, help="Dominio del sitio; si falta, se pregunta."),
    identity: Path = typer.Option(None, "-i", "--identity", help="Clave privada SSH."),
    port: int = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535),
    only: str = typer.Option(None, "--only", help="Solo estos inspectores, separados por comas."),
    todos: bool = typer.Option(
        False, "--all", help="Todos los sitios del servidor, una línea por sitio."
    ),
    as_json: bool = typer.Option(False, "--json", help="Salida JSON."),
) -> None:
    """Dice qué está mal en el sitio y con qué comando se arregla. Solo lectura."""
    try:
        elegidos = _elegir(only)  # antes de conectar
        if todos and sitio is not None:
            raise ValueError("con --all se revisan todos los sitios: quita [sitio] o quita --all.")
    except ValueError as exc:
        if as_json:
            _session().emitir("check", error=str(exc))
        else:
            _error_echo(f"Error: {exc}")
        raise typer.Exit(code=1) from None

    if todos:
        _todos(servidor, identity, port, elegidos, as_json)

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
