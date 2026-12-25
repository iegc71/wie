"""La base de datos, solo lo rápido: tamaño, lo que carga solo y tablas dañadas."""

from __future__ import annotations

import re
import subprocess
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from typing import TYPE_CHECKING

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
import wie.cli  # noqa: F401
from wie import finding, importar, snapshot  # módulos: pueden estar aún a medio importar
from wie.inspectors import wordpress

if TYPE_CHECKING:
    from wie.session import Sitio

NOMBRE = "database"
NECESITA_WORDPRESS = True
# Desde aquí avisa «Salud del sitio».
_AUTOLOAD_MAXIMO = 800_000

# Si la consulta falla, `get_var` da null, y con la conexión perdida ni siquiera deja
# `last_error`: sin mirar las dos cosas pasaría por cero.
_AUTOLOAD_PHP = r"""<?php
global $wpdb;
$bytes = $wpdb->get_var(
    "SELECT COALESCE(SUM(LENGTH(option_value)),0) FROM {$wpdb->options} WHERE autoload IN ('yes','on','auto-on','auto')");
echo 'WIE_JSON ' . wp_json_encode([
    'autoload' => ($bytes === null || $wpdb->last_error) ? null : (int) $bytes,
    'prefijo' => $wpdb->prefix,
]) . "\n";
"""

# La salida de mysqlcheck: «base.tabla» y, debajo, sus mensajes si los hay.
_MENSAJE = re.compile(r"^(?:note|warning|error|status|info) *:", re.IGNORECASE)
# Con espacios antes de los dos puntos: «Error: …» es de WP-CLI, no de una tabla.
_ERROR = re.compile(r"^error +:", re.IGNORECASE)
_TABLA = re.compile(r"[^\s.:]+\.(\S+)")

# Cómo se nombra cada dato que no se pudo leer.
_PARTES = {"bytes": "tamaño", "autoload": "bytes que cargan solos", "danadas": "tablas"}


def entero(valor) -> int | None:
    """El sitio decide qué llega: solo vale un entero de tamaño razonable."""
    return valor if type(valor) is int and 0 <= valor < 10**18 else None


def php_limitado(s: Sitio, codigo: str) -> dict | None:
    """El JSON de un PHP ejecutado con límite de tiempo; None si no se pudo leer."""

    def run(orden: str, *, entrada: bytes | None = None) -> subprocess.CompletedProcess:
        return snapshot._wp(s, orden, entrada=entrada)

    try:
        datos = replace(s, remoto=SimpleNamespace(run=run)).php(codigo)
    except (importar._ImportarError, RecursionError):
        return None
    return datos if isinstance(datos, dict) else None


def _prefijo(valor) -> str | None:
    """El `$table_prefix` del sitio; None si no es un texto que pueda serlo."""
    if isinstance(valor, str) and re.fullmatch(r"[A-Za-z0-9_]{0,64}", valor):
        return valor
    return None


def _tamano(s: Sitio) -> int | None:
    hecho = wordpress._correr(s, f"wpx db size --size_format=b {importar._WP_RAPIDO}")
    if hecho is None or hecho[0] != 0:
        return None
    for linea in reversed(hecho[1].split("\n")):  # antes puede haber avisos de PHP
        numero = re.fullmatch(r"(\d{1,18})(?: ?B)?", linea.strip())
        if numero:
            return int(numero[1])
    return None


def _danadas(s: Sitio) -> tuple[list[str], bool]:
    """Las tablas con error, de toda la base, y si la revisión terminó.

    El código de salida no basta: falla igual sin `mysqlcheck` o sin acceso, y
    `mysqlcheck` puede salir con 0 habiendo tablas dañadas.
    """
    hecho = wordpress._correr(s, f"wpx db check {importar._WP_RAPIDO}")
    if hecho is None:
        return [], False
    codigo, salida, _ = hecho
    tabla, malas = None, {}
    for linea in salida.split("\n"):
        if _ERROR.match(linea):
            if tabla:
                malas[tabla] = None
        elif not _MENSAJE.match(linea) and (encontrada := _TABLA.match(linea)):
            tabla = encontrada[1]  # sin el nombre de la base
    return list(malas), codigo == 0 and "Success: Database checked" in salida


def recoger(s: Sitio) -> dict:
    """Cada dato por separado: el que no se pueda leer queda en None.

    `wp db check` revisa toda la base, que pueden compartir varios sitios: de las
    dañadas solo quedan las del prefijo de este. Sin prefijo quedan todas, y no se
    sabe de quién son. No tener ninguna solo vale si la revisión terminó.
    """
    leido = php_limitado(s, _AUTOLOAD_PHP) or {}
    prefijo = _prefijo(leido.get("prefijo"))
    danadas, terminada = _danadas(s)
    if prefijo is not None:
        danadas = [tabla for tabla in danadas if tabla.startswith(prefijo)]
    return {
        "sitio": s.dominio,
        "bytes": _tamano(s),
        "autoload": entero(leido.get("autoload")),
        "prefijo": prefijo,
        "danadas": danadas if danadas or terminada else None,
    }


def interpretar(datos: dict, hoy: date) -> list[finding.Hallazgo]:
    hallazgos = []

    def apuntar(tipo, evidencia, riesgo, recomendacion, orden="", confianza="confirmado"):
        hallazgos.append(finding.Hallazgo(
            "base de datos", tipo, evidencia, confianza, riesgo, recomendacion, orden
        ))

    danadas = datos["danadas"]
    if danadas and datos["prefijo"] is None:
        apuntar(
            "sin comprobar",
            f"hay tablas con errores ({wordpress._algunos(danadas)}), pero no pude leer el "
            "prefijo: no sé si son de este sitio",
            "info", "Vuelve a intentarlo con `wie check --only database`.",
            confianza="desconocido",
        )
    elif danadas:
        cuantas = wordpress._cuantos(len(danadas), "tabla dañada", "tablas dañadas")
        apuntar(
            "tabla dañada", f"{cuantas}: {wordpress._algunos(danadas)}", "alto",
            "Repara las tablas.", f"wie db repair {datos['sitio']}",
        )
    autoload = datos["autoload"]
    if autoload is not None and autoload > _AUTOLOAD_MAXIMO:
        apuntar(
            "carga automática grande",
            f"las opciones que cargan solas ocupan {importar._humano(autoload)}: "
            "se leen en cada visita",
            "medio", "Mira cuáles son las mayores.", f"wie db check {datos['sitio']}",
        )
    sin_leer = [nombre for clave, nombre in _PARTES.items() if datos[clave] is None]
    if sin_leer:
        apuntar(
            "sin comprobar", f"no he podido revisar: {', '.join(sin_leer)}", "info",
            "Vuelve a intentarlo con `wie check --only database`.", confianza="desconocido",
        )
    return hallazgos
