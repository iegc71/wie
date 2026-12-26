"""WordPress por dentro: actualizaciones, ficheros, ajustes y fallos conocidos."""

from __future__ import annotations

import http.client
import json
import re
import subprocess
import urllib.error
import urllib.request
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import TYPE_CHECKING

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
import wie.cli  # noqa: F401
from wie import finding, importar, snapshot, vulnerabilities  # pueden estar a medio importar

if TYPE_CHECKING:
    from wie.session import Sitio

NOMBRE = "wordpress"
NECESITA_WORDPRESS = True
# Por orden: las sumas de control y el estado en wordpress.org salen a internet.
_LIMITE = 180  # segundos
_CAMPOS = "name,title,status,version,update,update_version,requires_php"
_API = "https://api.wordpress.org/plugins/info/1.2/?action=plugin_information&request[slug]="
_SLUG = re.compile(r"[a-z0-9-]+")
# Dónde está cada listado, su tipo en WPVulnerability y cómo se nombra.
_COMPONENTES = (("plugins", "plugin", "plugin"), ("temas", "theme", "tema"))
_VIEJO = timedelta(days=2 * 365)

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

# Sumas que no se pudieron bajar. Un 404 es lo normal en plugins de pago. Un plugin sin
# `Version` no tiene sumas que pedir: la URL acaba en `/.json` y responden 434.
_SIN_SUMAS = re.compile(
    r"^Warning: (?!.*/\.json)(?:Failed to get url |Couldn't fetch response .*\(HTTP code (?!404\)))",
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


def _correr(s: Sitio, orden: str, *, limite: int = _LIMITE) -> tuple[int, str, str] | None:
    """Código, salida y errores de una orden que llegó a terminar; None si no.

    `limite`: segundos que puede durar; el servidor corta antes que aquí.
    """
    if limite != _LIMITE:  # la cabecera ya ha visto si hay `timeout`
        orden = f'[ -z "$L" ] || L="timeout -k 5 {limite}"\n{orden}'
    try:
        r = s.remoto.run(f"{_CABECERA}{orden}\n{_FIN}", timeout=limite + 30)
    except importar._ImportarError:
        return None
    salida, marca, codigo = r.stdout.rpartition("\nWIE\tfin\t")
    if not marca or not codigo.endswith("\n") or not codigo.strip().isdecimal():
        return None
    return int(codigo), salida, r.stderr


def _texto(valor) -> str:
    """El sitio decide qué imprime WP-CLI: una carpeta «2024» llega como número.

    Los números pasan a texto; una lista, un objeto, un sí/no o un nulo, a vacío.
    """
    if isinstance(valor, bool) or not isinstance(valor, str | int | float):
        return ""
    return str(valor)


def _lista(salida: str, clave: str) -> list[dict] | None:
    """La lista JSON de la salida, aunque haya avisos alrededor; None si no hay ninguna."""
    decodificador = json.JSONDecoder()
    vacia = None
    for inicio in re.finditer(r"\[", salida):
        try:
            valor = decodificador.raw_decode(salida, inicio.start())[0]
        except ValueError:
            continue
        except RecursionError:  # anidada sin fin: seguir probando cada «[» no acaba
            return None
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
    if lista is None:
        return sin_json
    # Aquí se normaliza todo: de aquí en adelante solo hay texto. `clave` nunca queda vacía.
    return [{**{k: _texto(v) for k, v in e.items()}, clave: _texto(e[clave]) or "?"} for e in lista]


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
        {"plugin": _texto(f["plugin_name"]) or "?", "fichero": _texto(f.get("file"))}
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
    except (importar._ImportarError, RecursionError):
        return None
    if not isinstance(ajustes, dict):
        return None
    administradores = ajustes.get("administradores")
    return {
        "blog_public": _texto(ajustes.get("blog_public")),
        "debug": bool(ajustes.get("debug")),
        "debug_display": bool(ajustes.get("debug_display")),
        "administradores": administradores if type(administradores) is int else None,
    }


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


def _vulnerabilidades(listados: dict) -> dict | None:
    """Lo que WPVulnerability dice de cada plugin y tema; None si no hay listados."""
    if all(listados[clave] is None for clave, _, _ in _COMPONENTES):
        return None
    return {
        tipo: vulnerabilities.consultar(tipo, [e["name"] for e in listados[clave] or []])
        for clave, tipo, _ in _COMPONENTES
    }


def recoger(s: Sitio) -> dict:
    """Cada dato por separado: el que no se pueda leer queda en None."""
    plugins = _listado(s, f"plugin list --fields={_CAMPOS},wporg_status", "name")
    for plugin in plugins or []:
        if plugin.get("wporg_status") == "closed":
            plugin["retirado"] = _retirado(plugin["name"])
    alterados, incompletos = _plugins_alterados(s)
    # Los temas no tienen `wporg_status`: pedirlo da «Invalid field».
    temas = _listado(s, f"theme list --fields={_CAMPOS}", "name")
    return {
        "sitio": s.dominio,
        # Sin actualizaciones puede no imprimir nada, o una frase.
        "nucleo": _listado(s, "core check-update", "version", sin_json=[]),
        "plugins": plugins,
        "temas": temas,
        "vulnerabilidades": _vulnerabilidades({"plugins": plugins, "temas": temas}),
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

    def vulnerable(recurso, slug, nombre, fallos):
        cuantos = (
            "fallo de seguridad conocido" if len(fallos) == 1
            else f"{len(fallos)} fallos de seguridad conocidos"
        )
        notas = [f["cvss"] for f in fallos if f["cvss"] is not None]
        nota = f"CVSS {max(notas):.1f}".replace(".", ",") if notas else "sin nota CVSS"
        # Sin nota cuenta como grave.
        riesgo = "alto" if len(notas) < len(fallos) or max(notas) >= 7 else "medio"
        evidencia = f"{cuantos} ({nota})"
        if any(f["unfixed"] == "1" for f in fallos):
            apuntar(
                recurso, "vulnerabilidad", f"{evidencia}, sin arreglo", "alto",
                f"Desactívalo o cambia de {nombre}: actualizar no basta.",
                confianza="probable",
            )
            return
        # Solo con «menor que» se sabe en qué versión se corrigió.
        if all(f["max_operator"] == "lt" for f in fallos):
            corregida = vulnerabilities.ordenar([f["max_version"] for f in fallos])[-1]
            plural = "" if len(fallos) == 1 else "s"
            evidencia += f", corregido{plural} en {corregida}"
        apuntar(
            recurso, "vulnerabilidad", evidencia, riesgo, "Actualiza.",
            f"wie update {datos['sitio']} --only {slug}",
            confianza="probable",  # uno propio puede llamarse igual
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

    consultadas = datos.get("vulnerabilidades") or {}
    sin_confirmar, sin_consultar, sin_entender, sin_slug = [], [], [], []
    for clave, tipo, nombre in _COMPONENTES:
        fichas = consultadas.get(tipo, {})
        for componente in datos[clave] or []:
            slug = componente["name"]
            recurso = f"{nombre} {slug}"
            ficha = fichas.get(slug)
            if slug in fichas and ficha is None:
                sin_consultar.append(slug)
            # Los drop-ins (`object-cache.php`…) no son del directorio: avisarían siempre.
            if componente.get("status") != "dropin" and vulnerabilities.slug(slug) is None:
                sin_slug.append(slug)

            # Un solo aviso por retirado, lo diga wordpress.org, WPVulnerability o los dos.
            cerrado = componente.get("wporg_status") == "closed"
            confirmado = cerrado and componente.get("retirado")
            if confirmado or (ficha and ficha["cerrado"]):
                segun = "" if confirmado else " según WPVulnerability"
                apuntar(
                    recurso, "retirado del directorio",
                    f"retirado del directorio de wordpress.org{segun}", "medio",
                    "Mira por qué en wordpress.org y busca un sustituto.",
                    confianza="probable",  # uno propio puede llamarse igual
                )
            elif cerrado and componente.get("retirado") is None:
                sin_confirmar.append(slug)
            if not ficha:
                continue

            version = componente.get("version", "")
            if ficha["incompleto"] or (ficha["fallos"] and not version):
                sin_entender.append(slug)
            fallos = [
                f for f in ficha["fallos"] if version and vulnerabilities.afectada(version, f)
            ]
            if fallos:
                vulnerable(f"{recurso} {version}", slug, nombre, fallos)

            if ficha["latest"]:
                ultima = datetime.fromtimestamp(ficha["latest"], timezone.utc).date()
                if hoy - ultima > _VIEJO:
                    apuntar(
                        recurso, "sin actualizar",
                        f"sin versión nueva desde el {ultima:%d-%m-%Y} (más de 2 años)", "bajo",
                        "Valora un sustituto con mantenimiento.", confianza="probable",
                    )

    repetir = "Vuelve a intentarlo con `wie check --only wordpress`."
    for nombres, frase, que_hacer in (
        (sin_confirmar, "no he podido confirmar en wordpress.org si están retirados", repetir),
        (sin_consultar, "no he podido consultar en WPVulnerability sus fallos conocidos", repetir),
        (
            sin_entender,
            "no sé si les afectan algunos fallos conocidos (versión o datos ilegibles)", repetir,
        ),
        (
            sin_slug, "no he mirado sus fallos conocidos, el nombre no sirve para consultarlos",
            "Míralos a mano en wpvulnerability.com.",
        ),
    ):
        if nombres:
            apuntar(
                "plugins y temas", "sin comprobar", f"{frase}: {_algunos(nombres)}", "info",
                que_hacer, confianza="desconocido",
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
