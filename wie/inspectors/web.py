"""Lo que ve un visitante: páginas con error y cuánto tarda la portada."""

from __future__ import annotations

import shlex
from datetime import date
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
import wie.cli  # noqa: F401
from wie import finding, importar, snapshot  # módulos: pueden estar aún a medio importar

if TYPE_CHECKING:
    from wie.session import Sitio

NOMBRE = "web"
_LENTA = 2.0  # segundos hasta el primer byte de la portada
# Muchos sitios las cierran a propósito: ahí estas respuestas no son un fallo.
_CERRABLES = ("/wp-login.php", "rest_route=/")
_CERRADA = ("401", "403", "404")


def _tiempo(s: Sitio, url: str, local: bool) -> float | None:
    """Segundos hasta el primer byte, pedida desde el servidor; None si no se pudo medir."""
    u = urlsplit(url)
    resolver = ""
    if local:  # como en la foto: que conteste este servidor
        puerto = u.port or (443 if u.scheme == "https" else 80)
        resolver = f"--resolve {shlex.quote(f'{u.hostname}:{puerto}:127.0.0.1')} "
    orden = (
        f"curl -ksS -o /dev/null --max-time 30 {resolver}-A 'Mozilla/5.0 (wie)' "
        f"-w 'WIE\\ttiempo\\t%{{time_starttransfer}}\\n' -- {shlex.quote(url)}"
    )
    try:
        r = s.remoto.run(orden, timeout=45)
        if r.returncode != 0:
            return None
        return round(float(importar._parse_claves(r.stdout)["tiempo"]), 2)
    except (importar._ImportarError, KeyError, ValueError):
        return None  # las páginas ya miradas valen igual


def _conectado(s: Sitio) -> bool:
    try:
        return s.remoto.run("true", timeout=15).returncode == 0
    except importar._ImportarError:
        return False


def _foto(s: Sitio) -> tuple[snapshot.Foto, bool]:
    """La foto y si está completa. Con la web colgada se queda en la portada.

    Si lo que falla es la conexión, lanza el error: no se sabe nada de la web.
    """
    try:
        foto, completa = snapshot.tomar(s), True
    except importar._ImportarError:
        if not _conectado(s):
            raise
        # Con las URL dadas no lanza: lo que no conteste sale como «000».
        foto, completa = snapshot.tomar(s, [f"{snapshot._casa(s)}/"]), False
        if foto.paginas and foto.paginas[0].codigo.startswith("2"):
            foto.portada = foto.paginas[0].url
    # `tomar` no siempre lanza si se corta: parecería que la web está rota.
    if (foto.carga or any(p.codigo == "000" for p in foto.paginas)) and not _conectado(s):
        raise importar._ImportarError("se cortó la conexión con el servidor.")
    return foto, completa


def recoger(s: Sitio) -> dict:
    foto, completa = _foto(s)
    portada = next((p for p in foto.paginas if p.url == foto.portada), None)
    return {
        "sitio": s.dominio,
        # Solo sí o no: el motivo que da WordPress puede llevar claves.
        "carga": not foto.carga,
        "completa": completa,
        "portada_vista": bool(foto.portada),  # también si es tras redirigir
        "segundos": _tiempo(s, portada.url, portada.via == "local") if portada else None,
        "paginas": [
            {"url": p.url, "codigo": p.codigo, "bytes": p.bytes, "error": p.error, "via": p.via}
            for p in foto.paginas
        ],
    }


def _fallo(pagina: dict) -> tuple[str, str] | None:
    """Qué le pasa a la página y con qué confianza; None si está bien."""
    codigo = pagina["codigo"]
    if codigo == "000":
        return "no responde", "confirmado"
    if codigo[0] in "45":
        if codigo in _CERRADA and pagina["url"].endswith(_CERRABLES):
            return None
        return f"responde {codigo}", "confirmado"
    # El texto puede ser parte del contenido: una entrada que hable de ese error.
    if pagina["error"]:
        return f'muestra "{pagina["error"]}"', "probable"
    if codigo[0] == "2" and pagina["bytes"] < snapshot._VACIA:
        return f"responde {codigo} pero está vacía", "probable"
    return None


def interpretar(datos: dict, hoy: date) -> list[finding.Hallazgo]:
    rescate = f"wie rescue {datos['sitio']}"
    hallazgos = []
    if not datos["carga"]:
        hallazgos.append(finding.Hallazgo(
            "WordPress", "no carga", "WordPress no carga con sus plugins",
            "confirmado", "alto", "Recupera el sitio.", rescate,
        ))
    if not datos["paginas"]:
        hallazgos.append(finding.Hallazgo(
            "web", "sin comprobar", "no pude mirar las páginas: el servidor no tiene curl",
            "desconocido", "info", "Instala curl en el servidor y repite `wie check`.",
        ))
    # La primera es la portada: si ella ya tiene su fallo, no se repite. Con la foto
    # incompleta no se han seguido las redirecciones: no verla no dice nada.
    paginas = datos["paginas"]
    if datos["completa"] and paginas and not datos["portada_vista"] and not _fallo(paginas[0]):
        hallazgos.append(finding.Hallazgo(
            "portada", "no se ve", "la portada solo redirige: no se llega a ver",
            "probable", "medio", "Ábrela en un navegador y mira adónde lleva.",
        ))
    # Sin este aviso, lo que no contestó pasaría por revisado.
    if not datos["completa"] and not hallazgos and not any(map(_fallo, datos["paginas"])):
        hallazgos.append(finding.Hallazgo(
            "web", "sin comprobar",
            "solo he mirado la portada: la revisión de las demás páginas no terminó",
            "desconocido", "info", "Vuelve a intentarlo con `wie check --only web`.",
        ))
    for pagina in datos["paginas"]:
        fallo = _fallo(pagina)
        if fallo:
            evidencia, confianza = fallo
            hallazgos.append(finding.Hallazgo(
                f"página {snapshot._ruta(pagina['url'])}", "página con error", evidencia,
                confianza, "alto", "Mira por qué falla.", rescate,
            ))
    segundos = datos["segundos"]
    if segundos is not None and segundos > _LENTA:
        tarda = f"{segundos:.2f}".replace(".", ",")
        hallazgos.append(finding.Hallazgo(
            "portada", "lenta", f"tarda {tarda} s en empezar a responder", "probable", "medio",
            "Revisa las cachés y los plugins del sitio.",
        ))
    return hallazgos
