"""Certificado, DNS, caducidad del dominio y correo, vistos desde este equipo."""

from __future__ import annotations

import ipaddress
from datetime import date
from typing import TYPE_CHECKING

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
import wie.cli  # noqa: F401
from wie import certificate, domain, finding  # módulos: pueden estar aún a medio importar

if TYPE_CHECKING:
    from wie.session import Sitio

NOMBRE = "ssl"
# Lo que da el módulo `ssl` de Python, dicho para quien lee.
_MOTIVOS = (
    ("expired", "ha caducado"),
    ("mismatch", "no cubre este nombre"),
    ("self-signed", "está autofirmado"),
    ("self signed", "está autofirmado"),
    ("local issuer", "la cadena está incompleta o no es de una autoridad reconocida"),
)


def _publica(ip: str | None) -> bool:
    """¿Es una IPv4 de Internet? Solo a esas se conecta y con esas se compara."""
    try:
        direccion = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return direccion.version == 4 and direccion.is_global


def _certificado(nombre: str, ips: list[str]) -> dict:
    for ip in ips[:3]:
        visto = certificate.certificado_servido(nombre, ip)
        if visto["valido"] is not None:
            break
    # Sin los nombres que cubre: puede llevar dominios de otros clientes.
    return {clave: visto[clave] for clave in ("valido", "emisor", "caduca", "motivo")}


def _nombre(nombre: str, ips: list[str], ip_vps: str | None) -> dict:
    if not ips:  # `_evaluar_dns` no distingue «no tiene» de «no se pudo consultar»
        respuesta = domain.consultar(nombre, "A")
        if respuesta is None:
            return {"dns": "fallo"}
        ips = respuesta.datos
    if not ips:
        return {"dns": "sin_registro"}
    publicas = [ip for ip in ips if _publica(ip)]
    if not publicas:
        return {"dns": "privada"}
    if ip_vps in ips:
        apunta = True
    else:  # con la IP privada o IPv6 del acceso SSH no se puede comparar
        apunta = False if _publica(ip_vps) else None
    return {
        "dns": "ok",
        "apunta": apunta,
        "cloudflare": any(domain._es_cloudflare(ip) for ip in ips),
        "certificado": _certificado(nombre, publicas),
    }


def _correo(dominio: str, zona: str | None) -> dict:
    """True, False o None (no se pudo consultar) para MX, SPF y DMARC."""

    def hay(nombre, tipo, vale) -> bool | None:
        respuesta = domain.consultar(nombre, tipo)
        return None if respuesta is None else any(map(vale, respuesta.datos))

    def es_dmarc(texto):
        return texto.lower().startswith("v=dmarc1")

    dmarc = hay(f"_dmarc.{dominio}", "TXT", es_dmarc)
    if dmarc is False:  # un subdominio hereda el de su zona
        if zona is None:
            dmarc = None
        elif zona != dominio and "." in zona:
            dmarc = hay(f"_dmarc.{zona}", "TXT", es_dmarc)
    return {
        # El «MX nulo» (`0 .`) dice justo que no hay correo.
        "mx": hay(dominio, "MX", lambda mx: len(mx.split()) > 1),
        "spf": hay(dominio, "TXT", lambda t: t.lower().split()[:1] == ["v=spf1"]),
        "dmarc": dmarc,
    }


def recoger(s: Sitio) -> dict:
    dominio = s.dominio.removeprefix("www.")
    zona = domain.zona_de(dominio)
    evaluados = domain._evaluar_dns(dominio, s.ip)  # siempre trae también www
    caduca, motivo, registro = domain.buscar_caducidad(dominio)
    return {
        "sitio": dominio,
        "zona_conocida": zona is not None,
        "nombres": {
            nombre: _nombre(nombre, evaluados[nombre]["ips"], s.ip)
            for nombre in domain.nombres_del_sitio(dominio, zona)
        },
        "dominio": {
            "registro": registro,
            "caduca": caduca.isoformat() if caduca else None,
            "motivo": motivo,
        },
        "correo": _correo(dominio, zona),
    }


def interpretar(datos: dict, hoy: date) -> list[finding.Hallazgo]:
    hallazgos = []
    dominio = datos["sitio"]
    repetir = "Vuelve a intentarlo con `wie check --only ssl`."

    def apuntar(recurso, tipo, evidencia, riesgo, recomendacion, orden="", confianza="confirmado"):
        hallazgos.append(
            finding.Hallazgo(recurso, tipo, evidencia, confianza, riesgo, recomendacion, orden)
        )

    def desconocido(recurso, evidencia, recomendacion=repetir):
        apuntar(recurso, "sin comprobar", evidencia, "info", recomendacion, confianza="desconocido")

    if not datos["zona_conocida"]:
        desconocido(
            f"www.{dominio}",
            f"no pude saber si {dominio} es un subdominio: no he mirado www.{dominio}",
        )

    for nombre, visto in datos["nombres"].items():
        dns, certificado = f"DNS de {nombre}", f"certificado de {nombre}"
        if visto["dns"] == "fallo":
            desconocido(dns, "no pude consultarlo: no sé a dónde apunta ni he mirado su certificado")
            continue
        if visto["dns"] == "sin_registro":
            apuntar(
                dns, "sin registro A",
                "no tiene registro A (IPv4): no he mirado su certificado", "info",
                "Si los visitantes usan ese nombre, crea el registro en tu DNS.",
            )
            continue
        if visto["dns"] == "privada":
            desconocido(
                dns, "da una dirección que no es pública: no he mirado su certificado",
                "Revisa el registro A en tu DNS.",
            )
            continue

        # Detrás de Cloudflare el DNS no deja ver a qué servidor llega.
        if not visto["cloudflare"]:
            if visto["apunta"] is None:
                desconocido(
                    dns, "no sé la IP pública del servidor: no he comprobado si apunta aquí",
                    "Comprueba el registro A en tu DNS.",
                )
            elif not visto["apunta"]:
                apuntar(
                    dns, "apunta a otro sitio",
                    "no apunta a este servidor: lo que ven los visitantes sale de otro", "info",
                    "Revisa el registro A en tu DNS.", confianza="probable",
                )

        cert = visto["certificado"]
        # `repair` arregla el de este servidor: si no consta que es ese, primero mirar.
        orden = f"wie ssl {'repair' if visto['apunta'] else 'status'} {dominio}"
        if cert["valido"] is None:
            desconocido(certificado, f"no pude comprobarlo: {cert['motivo']}")
        elif not cert["valido"]:
            motivo = next(
                (dicho for clave, dicho in _MOTIVOS if clave in cert["motivo"].lower()),
                cert["motivo"],
            )
            apuntar(
                certificado, "certificado no válido", f"no es válido: {motivo}", "alto",
                "Arregla el certificado.", orden,
            )
        elif cert["caduca"] is None:
            desconocido(certificado, "no pude leer cuándo caduca")
        else:
            caduca = date.fromisoformat(cert["caduca"])
            dias = (caduca - hoy).days
            if dias < 25:
                apuntar(
                    certificado, "certificado a punto de caducar", f"caduca el {caduca:%d-%m-%Y}",
                    "alto" if dias < 14 else "medio", "Renueva el certificado.", orden,
                )

    registro = datos["dominio"]
    if registro["caduca"] is None:
        motivo = {
            "sin_rdap": f"la extensión .{dominio.rsplit('.', 1)[-1]} no tiene RDAP",
            "sin_fecha": "su registro no publica la fecha",
            "no_encontrado": "RDAP no lo conoce",
        }.get(registro["motivo"], "no pude consultar RDAP")
        desconocido(
            f"dominio {dominio}", f"no sé cuándo caduca: {motivo}",
            "Míralo en el panel de tu registrador.",
        )
    else:
        caduca = date.fromisoformat(registro["caduca"])
        if (caduca - hoy).days < 30:
            verbo = "caducó" if caduca < hoy else "caduca"
            apuntar(
                f"dominio {registro['registro']}", "dominio a punto de caducar",
                f"{verbo} el {caduca:%d-%m-%Y}", "alto", "Renuévalo en tu registrador.",
            )

    correo = datos["correo"]
    recurso = f"correo de {dominio}"
    if correo["mx"] is not False and correo["spf"] is not True:
        if correo["mx"] and correo["spf"] is False:
            apuntar(
                recurso, "sin SPF", "tiene correo (MX) y no tiene registro SPF", "medio",
                "Publica un registro SPF: sin él, los mensajes pueden acabar en spam.",
            )
        else:
            desconocido(recurso, "no pude comprobar el SPF")
    if correo["dmarc"] is None:
        desconocido(recurso, "no pude comprobar el DMARC")
    elif not correo["dmarc"]:
        apuntar(
            recurso, "sin DMARC", "no tiene registro DMARC", "bajo",
            f"Publica un registro TXT en _dmarc.{dominio}.",
        )
    return hallazgos
