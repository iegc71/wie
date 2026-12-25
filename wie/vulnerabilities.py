"""Fallos conocidos de plugins y temas, según WPVulnerability.

Se pregunta desde este equipo y solo se envía el slug: ni el sitio ni la versión.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from functools import cmp_to_key
from itertools import zip_longest
from pathlib import Path

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
import wie.cli  # noqa: F401
from wie import sites  # módulo: puede estar aún a medio importar

_URL = "https://www.wpvulnerability.net/"
_SLUG = re.compile(r"[a-z0-9-]+")
_CADUCA = 24 * 3600  # segundos
_A_LA_VEZ = 4
# Qué resultados de `comparar_versiones` cumplen cada operador.
_CUMPLE = {"lt": (-1,), "le": (-1, 0), "gt": (1,), "ge": (0, 1), "eq": (0,)}


def comparar_versiones(a: str, b: str) -> int:
    """-1, 0 o 1. Las letras (beta, rc) van antes que un número: 1.0-rc1 < 1.0."""

    # (es número, cifras, texto). Sin `int`, que se niega con miles de cifras, y la
    # versión la puede escribir un sitio hackeado. Las letras quedan antes que un número.
    def trozos(version):
        partes = []
        for t in re.findall(r"[0-9]+|[a-z]+", version.lower()):
            if t.isdigit():
                cifras = t.lstrip("0")
                partes.append((1, len(cifras), cifras))
            else:
                partes.append((0, 0, t))
        return partes

    for x, y in zip_longest(trozos(a), trozos(b), fillvalue=(1, 0, "")):
        if x != y:
            return -1 if x < y else 1
    return 0


def ordenar(versiones: list[str]) -> list[str]:
    return sorted(versiones, key=cmp_to_key(comparar_versiones))


def afectada(version: str, op: dict) -> bool:
    """¿Cumple el mínimo y el máximo que haya? Sin ninguno, solo si no tiene arreglo."""
    limites = [
        (op.get(f"{extremo}_version"), op.get(f"{extremo}_operator")) for extremo in ("min", "max")
    ]
    limites = [(limite, operador) for limite, operador in limites if limite]
    if not limites:
        return str(op.get("unfixed")) == "1"
    return all(comparar_versiones(version, v) in _CUMPLE[o] for v, o in limites)


def _nota(fallo: dict) -> float | None:
    try:
        nota = float(fallo["impact"]["cvss"]["score"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return nota if math.isfinite(nota) else None


def _fallo(fallo) -> dict | None:
    """Lo que se usa de un fallo; None si no se entiende a qué versiones afecta."""
    op = fallo.get("operator") if isinstance(fallo, dict) else None
    if not isinstance(op, dict):
        return None
    limpio = {"unfixed": str(op.get("unfixed") or "0")}
    for extremo in ("min", "max"):
        version, operador = op.get(f"{extremo}_version"), op.get(f"{extremo}_operator")
        if not version:
            version = operador = None
        elif not isinstance(version, str) or operador not in tuple(_CUMPLE):
            return None
        limpio[f"{extremo}_version"], limpio[f"{extremo}_operator"] = version, operador
    fuentes = fallo.get("source")
    cves = [
        str(f["name"])
        for f in (fuentes if isinstance(fuentes, list) else [])
        if isinstance(f, dict) and f.get("name")
    ]
    return {**limpio, "cvss": _nota(fallo), "cves": cves}


def _ficha(cuerpo: bytes) -> dict:
    """La respuesta de la API. Si no tiene la forma esperada, lanza."""
    respuesta = json.loads(cuerpo)
    if str(respuesta["error"]) != "0":
        raise ValueError("la API devolvió un error")
    datos = respuesta["data"]
    publicados = datos["vulnerability"]
    if publicados is None:  # ninguno, o no conoce el slug
        publicados = []
    if not isinstance(publicados, list):
        raise ValueError("no tiene la forma esperada")
    fallos = [_fallo(f) for f in publicados]
    ultima = str(datos.get("latest") or "")
    return {
        # Fecha Unix de la última versión; fuera de rango es como si faltara.
        "latest": int(ultima) if re.fullmatch(r"[1-9][0-9]{0,9}", ultima) else None,
        "cerrado": str(datos.get("closed")) == "1",
        "fallos": [f for f in fallos if f is not None],
        "incompleto": None in fallos,
    }


# Cualquiera de estos es «no se sabe», y no deja sin revisar lo demás.
_ERRORES = (
    OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError,
    RecursionError,
)


def _guardada(ruta: Path) -> dict | None:
    """La respuesta guardada hace menos de 24 horas; None si no hay o está dañada."""
    try:
        if abs(time.time() - ruta.stat().st_mtime) >= _CADUCA:
            return None
        return _ficha(ruta.read_bytes())
    except _ERRORES:
        return None


def _guardar(ruta: Path, cuerpo: bytes) -> None:
    """Sin caché todo funciona igual: un fallo al escribir no se cuenta."""
    with suppress(OSError):
        ruta.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporal = tempfile.mkstemp(dir=ruta.parent)
        try:
            with os.fdopen(descriptor, "wb") as f:
                f.write(cuerpo)
            os.replace(temporal, ruta)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(temporal)


def _una(tipo: str, slug: str) -> dict | None:
    ruta = sites.carpeta() / "cache" / "vuln" / f"{tipo}-{slug}.json"
    guardada = _guardada(ruta)
    if guardada is not None:
        return guardada
    peticion = urllib.request.Request(f"{_URL}{tipo}/{slug}/", headers={"User-Agent": "wie"})
    try:
        with urllib.request.urlopen(peticion, timeout=10) as respuesta:
            cuerpo = respuesta.read()
        ficha = _ficha(cuerpo)
    except _ERRORES:
        return None
    _guardar(ruta, cuerpo)
    return ficha


def slug(nombre: str) -> str | None:
    """El slug con el que se pregunta por una carpeta («Divi» → «divi»); None si no hay."""
    minusculas = nombre.lower()
    return minusculas if _SLUG.fullmatch(minusculas) else None


def consultar(tipo: str, nombres: list[str]) -> dict[str, dict | None]:
    """{nombre: ficha, o None si no se pudo saber}. `tipo` es «plugin» o «theme».

    Se envía el nombre en minúsculas. El que ni así es un slug no se envía ni aparece.
    """
    slugs = {n: s for n in nombres if (s := slug(n))}
    unicos = list(dict.fromkeys(slugs.values()))
    with ThreadPoolExecutor(max_workers=_A_LA_VEZ) as hilos:
        fichas = dict(zip(unicos, hilos.map(lambda s: _una(tipo, s), unicos)))
    return {nombre: fichas[s] for nombre, s in slugs.items()}
