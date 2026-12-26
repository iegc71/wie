"""Las salvas del sitio: las de `wie backup` y, si no hay, algún plugin de copias."""

from __future__ import annotations

import json
import shlex
import subprocess
from datetime import date
from typing import TYPE_CHECKING

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
import wie.cli  # noqa: F401
from wie import finding, importar  # módulos: pueden estar aún a medio importar
from wie.inspectors import wordpress

if TYPE_CHECKING:
    from wie.session import Sitio

NOMBRE = "backups"
_LIMITE = 60  # segundos por cada orden de wie-salva
_HORAS = 48
_PLUGINS = ("updraftplus", "duplicator", "backwpup", "all-in-one-wp-migration")

# Corre en el VPS: de `info` y `estado`, que hablan de todos los sitios, solo sale lo
# de este, buscado por su carpeta y no por el nombre. Si algo no cuadra, revienta sin
# imprimir nada. El texto de los errores no sale: puede llevar datos del sitio.
_PEDIR = r"""
import json, os, subprocess, sys
from datetime import datetime

programa, raiz, limite = sys.argv[1], os.path.realpath(sys.argv[2]), int(sys.argv[3])

def pedir(orden):
    r = subprocess.run([sys.executable, programa, orden], capture_output=True, check=True, timeout=limite)
    return json.loads(r.stdout.decode("utf-8", "replace").strip().split("\n")[-1])

mios = [n for n, s in pedir("info")["sitios"].items()
        if s.get("activo", True) and os.path.realpath(s["raiz"]) == raiz]
salida = {"incluido": False}
if mios:
    estado = pedir("estado")
    vistos = []
    for fila in estado["sitios"]:
        if fila["sitio"] in mios:
            horas = None
            if fila["ultima"]:
                hace = datetime.now().astimezone() - datetime.fromisoformat(fila["ultima"])
                horas = hace.total_seconds() / 3600
            vistos.append({
                "incluido": True, "horas": horas, "fallo": bool(fila["error"]),
                "sin_verificar": fila["comprobacion_ok"] is False,
                "sin_volumen": bool(estado["volumen_error"]),
            })
    salida = min(vistos, key=lambda v: float("inf") if v["horas"] is None else v["horas"])
print("WIE\tsalvas\t" + json.dumps(salida))
"""

# Sin la marca final el script no terminó.
_FIN = "printf 'WIE\\tfin\\tok\\n'\n"


def _script(s: Sitio) -> str:
    preguntar = ":"
    if s.root:  # las salvas y su configuración son solo de root
        preguntar = (
            f"/usr/bin/python3 -c {shlex.quote(_PEDIR)} /usr/local/sbin/wie-salva "
            f"{shlex.quote(s.remoto.root)} {_LIMITE} 2>/dev/null"
        )
    return (
        "if [ ! -e /usr/local/sbin/wie-salva ]; then printf 'WIE\\tprograma\\tno\\n'\n"
        f"else printf 'WIE\\tprograma\\tyes\\n'\n{preguntar}\nfi\n{_FIN}"
    )


def _salvas(texto: str) -> dict | None:
    """Lo que dice el VPS de este sitio; None si no se entiende."""
    try:
        visto = json.loads(texto)
    except (ValueError, RecursionError):
        return None
    if not isinstance(visto, dict) or type(visto.get("incluido")) is not bool:
        return None
    if not visto["incluido"]:
        return {"incluido": False}
    horas = visto.get("horas")
    # La comparación deja fuera también NaN e infinito.
    if horas is not None and not (type(horas) in (int, float) and -1e9 < horas < 1e9):
        return None
    marcas = ("fallo", "sin_verificar", "sin_volumen")
    return {"incluido": True, "horas": horas, **{m: visto.get(m) is True for m in marcas}}


def _plugins_de_copias(s: Sitio) -> list[str] | None:
    """Los plugins de copias activos; None si no se pudo ver la lista."""
    lista = wordpress._listado(s, "plugin list --fields=name,status", "name")
    if lista is None:
        return None
    return [
        p["name"] for p in lista
        if p["name"] in _PLUGINS and p.get("status") in ("active", "active-network")
    ]


def recoger(s: Sitio) -> dict:
    limite = 2 * _LIMITE + 30
    if s.root:
        r = s.remoto.como_root(_script(s), timeout=limite)
    else:
        r = s.remoto.run(_script(s), como_dueno=False, sitio=False, timeout=limite)
    claves = importar._parse_claves(r.stdout)
    if "fin" not in claves or "programa" not in claves:
        if r.returncode == 255:
            raise importar._ImportarError("se cortó la conexión con el servidor.")
        motivo = importar._detalle(subprocess.CompletedProcess([], r.returncode, "", r.stderr))
        raise importar._ImportarError(f"la revisión de las salvas no terminó ({motivo}).")

    programa = claves["programa"] == "yes"
    salvas = _salvas(claves.get("salvas", "")) if programa else {"incluido": False}
    # Los plugins solo cambian el riesgo cuando se sabe que `wie` no salva el sitio.
    sin_salvas = salvas is not None and not salvas["incluido"]
    return {
        "sitio": s.dominio,
        "root": s.root,
        "programa": programa,
        "salvas": salvas,
        "plugins": _plugins_de_copias(s) if sin_salvas else None,
    }


def interpretar(datos: dict, hoy: date) -> list[finding.Hallazgo]:
    def hallazgo(tipo, evidencia, riesgo, recomendacion, orden="", confianza="confirmado"):
        return [finding.Hallazgo(
            "salvas", tipo, evidencia, confianza, riesgo, recomendacion, orden
        )]

    salvas = datos["salvas"]
    if salvas is None:
        if datos["root"]:
            evidencia = "no pude preguntar por las salvas de wie"
            recomendacion = "Míralo con `wie backup status`."
        else:
            evidencia = "sin root no he podido preguntar por las salvas de wie"
            recomendacion = "Entra con un usuario con sudo sin contraseña para revisarlas."
        return hallazgo("sin comprobar", evidencia, "info", recomendacion, confianza="desconocido")

    if not salvas["incluido"]:
        que = (
            "el sitio no está en las salvas de wie" if datos["programa"]
            else "wie backup no está instalado en el servidor"
        )
        plugins = datos["plugins"]
        if plugins is None:
            return hallazgo(
                "sin comprobar", f"{que}, y no pude ver si hay un plugin de copias activo",
                "info", "Vuelve a intentarlo con `wie check --only backups`.",
                confianza="desconocido",
            )
        if plugins:
            return hallazgo(
                "sin salvas de wie", f"{que}; tiene activo {', '.join(plugins)}", "bajo",
                "Comprueba que ese plugin hace copias y las guarda fuera del servidor.",
                "wie backup schedule", confianza="probable",
            )
        return hallazgo(
            "sin salvas", que, "medio", "Programa la salva diaria.", "wie backup schedule"
        )

    motivos = []
    horas = salvas["horas"]
    if horas is None:
        motivos.append("no consta ninguna salva correcta")
    elif horas > _HORAS:
        motivos.append(f"lleva {int(horas)} horas sin una salva correcta")
    if salvas["fallo"]:
        motivos.append("el último intento de salva falló")
    if salvas["sin_verificar"]:
        motivos.append("la última verificación de las salvas falló")
    if salvas["sin_volumen"]:
        motivos.append("el volumen de las salvas no está disponible")
    if not motivos:
        return []
    return hallazgo(
        "salva atrasada o con error", "; ".join(motivos), "alto",
        "Mira qué ha pasado.", "wie backup status",
    )
