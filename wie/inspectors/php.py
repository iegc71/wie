"""El PHP del sitio: versión y fin de soporte, límites y `pm.max_children`."""

from __future__ import annotations

import http.client
import json
import re
import shlex
import subprocess
import urllib.request
from datetime import date
from typing import TYPE_CHECKING

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
import wie.cli  # noqa: F401
from wie import finding, importar  # módulos: pueden estar aún a medio importar
from wie.inspectors import errors

if TYPE_CHECKING:
    from wie.session import Sitio

NOMBRE = "php"
_LIMITE = 90  # segundos

# Fin de los parches de seguridad según php.net (comprobado el 2026-12-23).
FIN_PHP = {
    "7.4": "2022-11-28", "8.0": "2023-11-26", "8.1": "2025-12-31", "8.2": "2026-12-31",
    "8.3": "2027-12-31", "8.4": "2028-12-31", "8.5": "2029-12-31", "8.6": "2030-12-31",
}
_URL = "https://endoflife.date/api/v1/products/php/"

# De cada bloque `server` del dominio o de su `www.`: la versión que nombra, o «-».
_BLOQUES = errors.RECORRIDO + r"""
function es_el_sitio(nombre) { return nombre == D || nombre == "www." D }
function abre() { v = "-" }
function directiva() {
  for (j = 1; j <= n && v == "-"; j++)
    if (match(s[j], /php[0-9]\.?[0-9]/)) {
      v = substr(s[j], RSTART + 3, RLENGTH - 3); sub(/\./, "", v)
    }
}
function cierra() { if (mio) print v }
"""
# La versión del sitio es la que usa nginx, no la de la consola. Se busca con comodines
# y no con `grep -r`, que se salta los enlaces de sites-enabled. Un fichero que no la
# dice (p. ej. solo redirige) no para la búsqueda.
_SCRIPT = r"""
PATH="$PATH:/usr/sbin:/sbin"
F=; V=
for A in /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*.conf; do
  [ -f "$A" ] && [ -r "$A" ] || continue
  B=$(awk -v D="$D" "$BLOQUES" "$A")
  [ -n "$B" ] || continue
  V=$(printf '%s\n' "$B" | grep -v '^-$' | head -n 1)
  if [ -n "$V" ]; then F=$A; break; fi
  [ -n "$F" ] || F=$A
done
if [ -n "$F" ]; then
  printf 'WIE\tvhost\t%s\n' "$F"
  printf 'WIE\tversion\t%s\n' "$V"
fi
P=$(printf %s "$V" | sed 's/^\(.\)/\1./')
if [ -n "$V" ] && command -v "php-fpm$P" >/dev/null; then
  "php-fpm$P" -i 2>/dev/null | awk -F' => ' \
    '/^(memory_limit|upload_max_filesize|post_max_size|max_execution_time|max_input_vars) /{printf "WIE\tfpm.%s\t%s\n",$1,$2}'
fi
"""
# Los registros de PHP-FPM solo los lee root.
_SCRIPT_ROOT = r"""
[ -n "$V" ] && grep -h 'reached pm.max_children' "/var/log/php$P-fpm.log" /var/log/php/"$P"/*.log 2>/dev/null \
  | wc -l | awk '{printf "WIE\tmax_children\t%s\n",$1}'
"""
# En la carpeta del sitio: va como el dueño, nunca como root. Del fichero solo salen
# los números de estas cinco claves.
_SCRIPT_USER_INI = r"""
if [ -f "$R/.user.ini" ] && [ -r "$R/.user.ini" ]; then
  head -c 65536 "$R/.user.ini" | awk '
    /^[ \t]*(memory_limit|upload_max_filesize|post_max_size|max_execution_time|max_input_vars)[ \t]*=/ {
      sub(/;.*/, ""); i = index($0, "="); k = substr($0, 1, i - 1); v = substr($0, i + 1)
      gsub(/[ \t]/, "", k); gsub(/[ \t\r"\047]/, "", v)
      if (v ~ /^-?[0-9]+[KkMmGg]?$/) printf "WIE\tini.%s\t%s\n", k, v
    }'
fi
"""
# Sin esta marca el script no terminó: lo leído a medias parecería un fallo.
_FIN = "printf 'WIE\\tfin\\tok\\n'\n"


def fines_de_soporte() -> dict[str, str]:
    """La tabla, puesta al día con endoflife.date si responde."""
    peticion = urllib.request.Request(_URL, headers={"User-Agent": "wie"})
    try:
        with urllib.request.urlopen(peticion, timeout=5) as respuesta:
            publicadas = json.load(respuesta)["result"]["releases"]
        nuevas = {}
        for version in publicadas:
            if version["eolFrom"] is not None:
                date.fromisoformat(version["eolFrom"])
                nuevas[version["name"]] = version["eolFrom"]
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        return dict(FIN_PHP)
    return {**FIN_PHP, **nuevas}


def _completo(r: subprocess.CompletedProcess) -> dict[str, str]:
    """Las claves de un script que terminó. Si no, `_ImportarError`."""
    claves = importar._parse_claves(r.stdout)
    if "fin" in claves:
        return claves
    if r.returncode == 255:
        raise importar._ImportarError("se cortó la conexión con el servidor.")
    motivo = importar._detalle(subprocess.CompletedProcess([], r.returncode, "", r.stderr))
    raise importar._ImportarError(f"la revisión de PHP no terminó ({motivo}).")


def _grupo(claves: dict[str, str], prefijo: str) -> dict[str, str]:
    return {k.removeprefix(prefijo): v for k, v in claves.items() if k.startswith(prefijo)}


def _user_ini(s: Sitio) -> dict[str, str] | None:
    """Lo que `.user.ini` cambia; None si no se pudo leer."""
    try:
        claves = _completo(s.remoto.run(_SCRIPT_USER_INI + _FIN, timeout=_LIMITE))
    except importar._ImportarError:
        return None  # la versión ya se sabe: no se pierde por esto
    return _grupo(claves, "ini.")


def recoger(s: Sitio) -> dict:
    script = (
        f"D={shlex.quote(s.dominio)}\nBLOQUES={shlex.quote(_BLOQUES)}\n"
        f"{_SCRIPT}{_SCRIPT_ROOT if s.root else ''}{_FIN}"
    )
    if s.root:
        r = s.remoto.como_root(script, timeout=_LIMITE)
    else:
        r = s.remoto.run(script, como_dueno=False, sitio=False, timeout=_LIMITE)
    claves = _completo(r)

    encontrada = re.fullmatch(r"(\d)\.?(\d)", claves.get("version", ""))  # «84» u «8.4»
    version = f"{encontrada[1]}.{encontrada[2]}" if encontrada else None
    max_children = claves.get("max_children", "")
    return {
        "sitio": s.dominio,
        "root": s.root,
        "vhost": claves.get("vhost"),
        "version": version,
        "fin": fines_de_soporte().get(version) if version else None,
        "limites": _grupo(claves, "fpm."),
        "user_ini": _user_ini(s) if version else {},
        "max_children": int(max_children) if max_children.isdecimal() else None,
    }


def _bytes(valor: str) -> int | None:
    """«128M» en bytes; None si no es un tamaño (p. ej. «-1», que es sin límite)."""
    tamano = re.fullmatch(r"(\d+)([KMG]?)", valor, re.IGNORECASE)
    if not tamano:
        return None
    return int(tamano[1]) * 1024 ** " KMG".index(tamano[2].upper() or " ")


def interpretar(datos: dict, hoy: date) -> list[finding.Hallazgo]:
    hallazgos = []

    def apuntar(recurso, tipo, evidencia, riesgo, recomendacion, orden="", confianza="confirmado"):
        hallazgos.append(
            finding.Hallazgo(recurso, tipo, evidencia, confianza, riesgo, recomendacion, orden)
        )

    version = datos["version"]
    if version is None:
        motivo = (
            "el vhost del sitio no dice qué versión de PHP usa" if datos["vhost"]
            else "no encontré el vhost del sitio en nginx, así que no sé qué PHP usa"
        )
        apuntar(
            "PHP", "versión desconocida", motivo, "info",
            "Mira en la configuración del servidor web qué PHP atiende el sitio.",
            confianza="desconocido",
        )
        return hallazgos

    php = f"PHP {version}"
    cambiar = f"wie php switch {datos['sitio']}"
    actualizar = "Pasa a una versión con soporte."
    fin = date.fromisoformat(datos["fin"]) if datos["fin"] else None
    if fin is None:
        if version < min(FIN_PHP):  # más vieja que la tabla: ya terminó
            apuntar(
                php, "sin soporte", "ya no recibe parches de seguridad", "alto",
                actualizar, cambiar,
            )
        else:
            apuntar(
                php, "soporte desconocido", "no sé hasta cuándo recibe parches", "info",
                "Consúltalo en php.net/supported-versions.", confianza="desconocido",
            )
    elif hoy > fin:
        apuntar(
            php, "sin soporte", f"dejó de recibir parches el {fin:%d-%m-%Y}", "alto",
            actualizar, cambiar,
        )
    elif (fin - hoy).days < 90:
        apuntar(
            php, "soporte a punto de terminar", f"deja de recibir parches el {fin:%d-%m-%Y}",
            "medio", actualizar, cambiar,
        )

    if datos["max_children"]:
        apuntar(
            php, "max_children alcanzado",
            f"se ha llegado a pm.max_children {datos['max_children']} veces según su registro: "
            "hay peticiones esperando",
            "medio", f"Revisa el pool: lo comparten los sitios con {php}.",
        )

    if datos["user_ini"] is None:
        apuntar(
            php, "límites sin comprobar", "no pude leer .user.ini: no he mirado los límites",
            "info", "Vuelve a intentarlo con `wie check --only php`.", confianza="desconocido",
        )
    else:
        limites = {**datos["limites"], **datos["user_ini"]}

        def bajo(clave, minimo):
            donde = " (en .user.ini)" if clave in datos["user_ini"] else ""
            apuntar(
                f"PHP {clave}", "límite bajo", f"vale {limites[clave]}{donde}, menos de {minimo}",
                "bajo", "Sube el límite.", f"wie php limits {datos['sitio']}",
                confianza="probable",  # el pool o el propio WordPress pueden cambiarlo
            )

        memoria = _bytes(limites.get("memory_limit", ""))
        if memoria is not None and memoria < 128 * 1024**2:
            bajo("memory_limit", "128M")
        variables = limites.get("max_input_vars", "")
        if variables.isdecimal() and int(variables) < 1000:
            bajo("max_input_vars", "1000")

    if not datos["root"]:
        apuntar(
            "PHP", "sin root", "sin root no he podido mirar si se llega a pm.max_children",
            "info", "Entra con un usuario con sudo sin contraseña para revisarlo todo.",
            confianza="desconocido",
        )
    return hallazgos
