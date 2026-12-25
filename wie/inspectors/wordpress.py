"""WordPress por dentro: actualizaciones, ficheros alterados, PHP en uploads y ajustes."""

from __future__ import annotations

import http.client
import json
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from typing import TYPE_CHECKING

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
import wie.cli  # noqa: F401
from wie import finding, importar, snapshot  # módulos: pueden estar aún a medio importar

if TYPE_CHECKING:
    from wie.session import Sitio

NOMBRE = "wordpress"
NECESITA_WORDPRESS = True
# Por orden: las sumas de control y el estado en wordpress.org salen a internet.
_LIMITE = 180  # segundos
_CAMPOS = "name,title,status,version,update,update_version,requires_php"
_API = "https://api.wordpress.org/plugins/info/1.2/?action=plugin_information&request[slug]="
_SLUG = re.compile(r"[a-z0-9-]+")

_CABECERA = f"""L=
command -v timeout >/dev/null 2>&1 && L="timeout -k 5 {_LIMITE}"
wpx() {{ $L "$WPBIN" --path="$R" $ALLOWROOT "$@"; }}
"""
# Con el código de la orden: si falta la marca, no terminó.
_FIN = "printf '\\nWIE\\tfin\\t%s\\n' \"$?\"\n"

# Los `index.php` pequeños se descartan antes de contar hasta 50: los plugins dejan uno
# en cada carpeta y taparían lo demás.
_UPLOADS_SCRIPT = r"""
if cd "$R"; then
  if [ -d wp-content/uploads ]; then
    { $L find -H wp-content/uploads -type f \( -iname '*.php' -o -iname '*.phtml' -o -iname '*.phar' \) \
        ! -size 0 ! \( -name index.php -size -100c \) 2>/dev/null || printf 'WIE\tmal\t1\n'; } | head -n 50
  fi
else false; fi
"""

# De los administradores, solo cuántos son.
_AJUSTES_PHP = r"""<?php
echo 'WIE_JSON ' . wp_json_encode([
    'blog_public' => (string) get_option('blog_public'),
    'debug' => defined('WP_DEBUG') && (bool) WP_DEBUG,
    'debug_display' => defined('WP_DEBUG_DISPLAY') && (bool) WP_DEBUG_DISPLAY,
    'administradores' => count(get_users(['role' => 'administrator', 'fields' => 'ID'])),
]) . "\n";
"""

# «File doesn't exist» no entra: lo que falta no está alterado ni sobra.
_MALO = re.compile(
    r"^Warning: File (?:doesn't verify against checksum|should not exist): (.+)$", re.MULTILINE
)

# Sumas que no se pudieron bajar. Un 404 es lo normal en plugins de pago.
_SIN_SUMAS = re.compile(
    r"^Warning: (?:Failed to get url |Couldn't fetch response .*\(HTTP code (?!404\)))",
    re.MULTILINE,
)

# Cómo se nombra cada dato que no se pudo leer.
_PARTES = {
    "nucleo": "actualizaciones de WordPress",
    "plugins": "plugins",
    "temas": "temas",
    "nucleo_alterados": "ficheros de WordPress",
    "plugins_alterados": "ficheros de los plugins",
    "uploads_php": "PHP en uploads",
    "ajustes": "ajustes",
}


def _correr(s: Sitio, orden: str) -> tuple[int, str, str] | None:
    """Código, salida y errores de una orden que llegó a terminar; None si no."""
    try:
        r = s.remoto.run(f"{_CABECERA}{orden}\n{_FIN}", timeout=_LIMITE + 30)
    except importar._ImportarError:
        return None
    salida, marca, codigo = r.stdout.rpartition("\nWIE\tfin\t")
    if not marca or not codigo.endswith("\n") or not codigo.strip().isdecimal():
        return None
    return int(codigo), salida, r.stderr


def _lista(salida: str, clave: str) -> list[dict] | None:
    """La lista JSON de la salida, aunque haya avisos alrededor; None si no hay ninguna."""
    decodificador = json.JSONDecoder()
    vacia = None
    for inicio in re.finditer(r"\[", salida):
        try:
            valor = decodificador.raw_decode(salida, inicio.start())[0]
        except ValueError:
            continue
        if isinstance(valor, list) and all(isinstance(x, dict) and clave in x for x in valor):
            if valor:
                return valor
            vacia = valor
    return vacia


def _listado(s: Sitio, orden: str, clave: str, *, sin_json: list | None = None) -> list | None:
    hecho = _correr(s, f"wpx {orden} --format=json {importar._WP_RAPIDO}")
    if hecho is None or hecho[0] != 0:
        return None
    lista = _lista(hecho[1], clave)
    return sin_json if lista is None else lista


def _nucleo_alterado(s: Sitio) -> list[str] | None:
    hecho = _correr(s, f"wpx core verify-checksums {importar._WP_RAPIDO}")
    if hecho is None:
        return None
    codigo, _, errores = hecho
    malos = [m.strip() for m in _MALO.findall(errores)]
    # Sin ninguno solo vale si de verdad comparó: también falla si no baja las sumas.
    if malos or codigo == 0 or "doesn't verify against checksums" in errores:
        return malos
    return None


def _plugins_alterados(s: Sitio) -> tuple[list[dict] | None, bool]:
    """Los ficheros alterados y si quedaron plugins sin comparar."""
    hecho = _correr(
        s, f"wpx plugin verify-checksums --all --strict --format=json {importar._WP_RAPIDO}"
    )
    if hecho is None:
        return None, False
    codigo, salida, errores = hecho
    # Sin sumas salta el plugin y aun así sale con 0.
    incompletos = bool(_SIN_SUMAS.search(errores))
    fallos = _lista(salida, "plugin_name")
    if not fallos:  # si todo está bien imprime una frase
        return ([], incompletos) if codigo == 0 else (None, False)
    return [
        {"plugin": str(f["plugin_name"]), "fichero": str(f.get("file", ""))}
        for f in fallos
        if f.get("message") != "File is missing"
    ], incompletos


def _uploads(s: Sitio) -> list[str] | None:
    hecho = _correr(s, _UPLOADS_SCRIPT)
    if hecho is None or hecho[0] != 0:
        return None
    lineas = hecho[1].split("\n")
    ficheros = [l for l in lineas if l.startswith("wp-content/uploads/")]
    # Si `find` falló, lo encontrado vale, pero no haber encontrado nada no dice nada.
    return None if not ficheros and "WIE\tmal\t1" in lineas else ficheros


def _ajustes(s: Sitio) -> dict | None:
    def run(orden: str, *, entrada: bytes | None = None) -> subprocess.CompletedProcess:
        return snapshot._wp(s, orden, entrada=entrada)  # con límite de tiempo

    try:
        ajustes = replace(s, remoto=SimpleNamespace(run=run)).php(_AJUSTES_PHP)
    except importar._ImportarError:
        return None
    return ajustes if isinstance(ajustes, dict) else None


def _retirado(slug: str) -> bool | None:
    """¿Lo ha retirado wordpress.org, según su API? None si no se pudo saber.

    El `closed` de WP-CLI no basta: lo pone ante cualquier respuesta de trac que no sea
    404. Solo se envía el slug.
    """
    if not _SLUG.fullmatch(slug):
        return False  # no puede estar en el directorio
    peticion = urllib.request.Request(_API + slug, headers={"User-Agent": "wie"})
    try:
        try:
            respuesta = urllib.request.urlopen(peticion, timeout=5)
        except urllib.error.HTTPError as exc:
            respuesta = exc  # con 404 el motivo viene en el cuerpo
        with respuesta:
            ficha = json.load(respuesta)
        error = ficha.get("error")
        if error == "closed":
            return True
        if error == "Plugin not found." or (error is None and ficha.get("slug") == slug):
            return False
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        pass
    return None


def recoger(s: Sitio) -> dict:
    """Cada dato por separado: el que no se pueda leer queda en None."""
    plugins = _listado(s, f"plugin list --fields={_CAMPOS},wporg_status", "name")
    for plugin in plugins or []:
        if plugin.get("wporg_status") == "closed":
            plugin["retirado"] = _retirado(str(plugin["name"]))
    alterados, incompletos = _plugins_alterados(s)
    return {
        "sitio": s.dominio,
        # Sin actualizaciones puede no imprimir nada, o una frase.
        "nucleo": _listado(s, "core check-update", "version", sin_json=[]),
        "plugins": plugins,
        # Los temas no tienen `wporg_status`: pedirlo da «Invalid field».
        "temas": _listado(s, f"theme list --fields={_CAMPOS}", "name"),
        "nucleo_alterados": _nucleo_alterado(s),
        "plugins_alterados": alterados,
        "plugins_incompletos": incompletos,
        "uploads_php": _uploads(s),
        "ajustes": _ajustes(s),
    }


def _cuantos(n: int, uno: str, varios: str) -> str:
    return f"{n} {uno if n == 1 else varios}"


def _algunos(nombres: list[str]) -> str:
    resto = len(nombres) - 3
    return ", ".join(nombres[:3]) + (f" y {resto} más" if resto > 0 else "")


def interpretar(datos: dict, hoy: date) -> list[finding.Hallazgo]:
    hallazgos = []
    verificar = f"wie files verify {datos['sitio']}"

    def apuntar(recurso, tipo, evidencia, riesgo, recomendacion, orden="", confianza="confirmado"):
        hallazgos.append(
            finding.Hallazgo(recurso, tipo, evidencia, confianza, riesgo, recomendacion, orden)
        )

    def alterados(recurso, ficheros):
        cuantos = _cuantos(
            len(ficheros), "fichero oficial alterado o que sobra",
            "ficheros oficiales alterados o que sobran",
        )
        apuntar(
            recurso, "ficheros alterados", f"{cuantos}: {_algunos(ficheros)}", "alto", "Compáralos con los originales: pueden ser de un ataque.", verificar,
        )

    if datos["nucleo_alterados"]:
        alterados("WordPress", datos["nucleo_alterados"])
    por_plugin: dict[str, list[str]] = {}
    for fallo in datos["plugins_alterados"] or []:
        por_plugin.setdefault(fallo["plugin"], []).append(fallo["fichero"])
    for plugin, ficheros in por_plugin.items():
        alterados(f"plugin {plugin}", ficheros)

    subidos = datos["uploads_php"]
    if subidos:
        cuantos = _cuantos(len(subidos), "fichero PHP", "ficheros PHP")
        if len(subidos) >= 50:  # el script no lista más
            cuantos = f"al menos {cuantos}"
        apuntar(
            "uploads", "PHP en uploads", f"{cuantos}: {_algunos(subidos)}", "alto",
            "Ahí no debería haber código: revísalo antes de tocarlo.", verificar,
            confianza="probable",
        )

    ajustes = datos["ajustes"] or {}
    if ajustes.get("blog_public") == "0":
        apuntar(
            "WordPress", "no indexable", "blog_public está a 0: Google no indexa el sitio", "alto",
            "En Ajustes → Lectura, desmarca «Disuadir a los motores de búsqueda».",
        )
    if ajustes.get("debug") and ajustes.get("debug_display"):
        apuntar(
            "WordPress", "errores a la vista",
            "WP_DEBUG y WP_DEBUG_DISPLAY activos: los errores se ven en la web", "medio",
            "Pon WP_DEBUG_DISPLAY a false en wp-config.php.",
        )

    sin_confirmar = []
    for plugin in datos["plugins"] or []:
        if plugin.get("wporg_status") != "closed":
            continue
        if plugin.get("retirado"):
            apuntar(
                f"plugin {plugin['name']}", "retirado del directorio",
                "retirado del directorio de wordpress.org", "medio",
                "Mira por qué en wordpress.org y busca un sustituto.",
                confianza="probable",  # uno propio puede llamarse igual
            )
        elif plugin.get("retirado") is None:
            sin_confirmar.append(plugin["name"])
    if sin_confirmar:
        apuntar(
            "plugins", "sin comprobar",
            f"no he podido confirmar en wordpress.org si están retirados: {_algunos(sin_confirmar)}",
            "info", "Míralo en wordpress.org o vuelve a intentarlo.", confianza="desconocido",
        )
    if datos["plugins_incompletos"]:
        apuntar(
            "plugins", "sin comprobar",
            "faltan plugins por comprobar: no se pudieron bajar sus sumas de control", "info",
            "Vuelve a intentarlo con `wie check --only wordpress`.", confianza="desconocido",
        )

    partes = ["WordPress"] if datos["nucleo"] else []
    total = len(partes)
    for clave, uno, varios in (("plugins", "plugin", "plugins"), ("temas", "tema", "temas")):
        n = sum(e.get("update") == "available" for e in datos[clave] or [])
        if n:
            total += n
            partes.append(_cuantos(n, uno, varios))
    if total:
        detalle = " y ".join(filter(None, [", ".join(partes[:-1]), partes[-1]]))
        apuntar(
            "actualizaciones", "actualizaciones pendientes",
            f"{_cuantos(total, 'pendiente', 'pendientes')}: {detalle}", "bajo",
            "Actualiza.", f"wie update {datos['sitio']}",
        )

    sin_leer = [nombre for clave, nombre in _PARTES.items() if datos[clave] is None]
    if sin_leer:
        apuntar(
            "WordPress", "sin comprobar", f"no he podido revisar: {', '.join(sin_leer)}", "info",
            "Vuelve a intentarlo con `wie check --only wordpress`.", confianza="desconocido",
        )
    return hallazgos
