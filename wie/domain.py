"""DNS de un dominio y su caducidad: a dónde apunta y qué hay que cambiar (solo lectura)."""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date
from urllib.parse import quote, urlencode

import typer

from wie.cli import (
    _aviso_echo,
    _exito_echo,
    _preguntar,
    _secundario_echo,
    _texto_echo,
)

# Rangos IPv4 publicados por Cloudflare: si el dominio resuelve aquí, el
# registro está «proxied» y la IP real del servidor no se ve en el DNS.
_CLOUDFLARE_V4 = [
    "173.245.48.0/20", "103.21.244.0/22", "103.22.200.0/22", "103.31.4.0/22",
    "141.101.64.0/18", "108.162.192.0/18", "190.93.240.0/20", "188.114.96.0/20",
    "197.234.240.0/22", "198.41.128.0/17", "162.158.0.0/15", "104.16.0.0/13",
    "104.24.0.0/14", "172.64.0.0/13", "131.0.72.0/22",
]
_DOH = "https://cloudflare-dns.com/dns-query?"
_TIPOS = {
    "A": 1, "NS": 2, "CNAME": 5, "SOA": 6, "MX": 15, "TXT": 16, "AAAA": 28, "DS": 43, "CAA": 257,
}
_RDAP = "https://data.iana.org/rdap/dns.json"
# Bajo una extensión de país son sufijos, no dominios de nadie: com.ec, co.uk…
_SEGUNDO_NIVEL = frozenset("ac co com edu fin gob gov info me med mil net nom or org pro".split())
_MAXIMO_RESPUESTA = 2_000_000  # bytes
# Red caída o respuesta con una forma que no se entiende: en ambos casos «no se sabe».
_ERRORES = (
    OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError,
    RecursionError,
)


@dataclass
class Respuesta:
    """Lo que dice el DNS sobre un nombre."""

    datos: list[str]  # solo el tipo pedido, sin punto final
    zona: str | None = None  # dueño del SOA, en la respuesta o en la autoridad


def _pedir_json(url: str, accept: str = "application/json"):
    peticion = urllib.request.Request(url, headers={"accept": accept, "User-Agent": "wie"})
    with urllib.request.urlopen(peticion, timeout=10) as respuesta:
        return json.loads(respuesta.read(_MAXIMO_RESPUESTA))


def _dato(tipo: str, crudo: str) -> str:
    """El valor de un registro tal como se compara: un TXT, unido y sin comillas."""
    crudo = crudo.strip()
    if tipo != "TXT":
        return crudo.rstrip(".")
    trozos = re.findall(r'"((?:[^"\\]|\\.)*)"', crudo)
    return re.sub(r"\\(.)", r"\1", "".join(trozos)) if trozos else crudo


def _leer_dig(salida: str, tipo: str) -> Respuesta:
    datos, zona, seccion = [], None, "ANSWER"
    for linea in salida.split("\n"):
        if linea.startswith(";"):
            if cabecera := re.match(r";; (\w+) SECTION:", linea):
                seccion = cabecera[1]
            continue
        campos = linea.split(None, 4)  # nombre ttl clase tipo datos
        if len(campos) < 5:
            continue
        if campos[3] == "SOA" and zona is None:
            zona = campos[0].rstrip(".").lower()
        if campos[3] == tipo and seccion == "ANSWER":
            datos.append(_dato(tipo, campos[4]))
    return Respuesta(datos, zona)


def _consultar_https(nombre: str, tipo: str) -> Respuesta | None:
    try:
        recibido = _pedir_json(
            _DOH + urlencode({"name": nombre, "type": tipo}), "application/dns-json"
        )
        if recibido["Status"] not in (0, 3):  # NOERROR y NXDOMAIN
            return None
        datos, zona = [], None
        for seccion in ("Answer", "Authority"):
            for registro in recibido.get(seccion, []):
                if registro["type"] == _TIPOS["SOA"] and zona is None:
                    zona = registro["name"].rstrip(".").lower()
                if seccion == "Answer" and registro["type"] == _TIPOS[tipo]:
                    datos.append(_dato(tipo, registro["data"]))
    except _ERRORES:
        return None
    return Respuesta(datos, zona)


def consultar(nombre: str, tipo: str, servidor: str = "1.1.1.1") -> Respuesta | None:
    """None si no se pudo consultar. NXDOMAIN o sin datos, una respuesta vacía."""
    try:
        r = subprocess.run(
            ["dig", "+noall", "+comments", "+answer", "+authority", tipo, nombre, f"@{servidor}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        r = None
    if r is not None and r.returncode == 0 and (estado := re.search(r"\bstatus: (\w+)", r.stdout)):
        # Sin `+short`, que oculta los errores: un SERVFAIL no es «no existe».
        return _leer_dig(r.stdout, tipo) if estado[1] in ("NOERROR", "NXDOMAIN") else None
    return _consultar_https(nombre, tipo)


def zona_de(dominio: str) -> str | None:
    """El dueño del SOA (blog.ejemplo.com -> ejemplo.com); None si no se pudo saber."""
    etiquetas = dominio.lower().split(".")
    for i in range(len(etiquetas) - 1):
        candidato = ".".join(etiquetas[i:])
        respuesta = consultar(candidato, "SOA")
        if respuesta is None:
            return None
        zona = respuesta.zona
        # Con un CNAME llega el SOA del destino, que es de otro: se pregunta más arriba.
        if zona and (candidato == zona or candidato.endswith(f".{zona}")):
            return zona
    return None


def nombres_del_sitio(dominio: str, zona: str | None) -> list[str]:
    """El dominio y, solo si es una zona (no un subdominio), también `www`."""
    return [dominio, f"www.{dominio}"] if dominio == zona else [dominio]


def buscar_caducidad(dominio: str) -> tuple[date | None, str, str | None]:
    """(fecha, motivo si no la hay, dominio registrado del que es), según RDAP.

    Motivos: «sin_rdap», «sin_fecha», «no_encontrado» y «fallo».
    """
    etiquetas = dominio.lower().rstrip(".").split(".")
    extension = etiquetas[-1]
    try:
        urls = None
        for extensiones, direcciones in _pedir_json(_RDAP)["services"]:
            if extension in list(extensiones):
                urls = direcciones
                break
        if urls is None:
            return None, "sin_rdap", None
        # Solo https: con `file:` se leerían ficheros de este equipo.
        base = next((u for u in urls if u.startswith("https://")), None)
    except _ERRORES:
        return None, "fallo", None
    if base is None:
        return None, "fallo", None
    for i in range(len(etiquetas) - 1):
        partes = etiquetas[i:]
        if i and len(partes) == 2 and len(extension) == 2 and partes[0] in _SEGUNDO_NIVEL:
            break  # su caducidad no es la del sitio
        nombre = ".".join(partes)
        try:
            ficha = _pedir_json(f"{base.rstrip('/')}/domain/{quote(nombre)}")
            fecha = None
            for evento in ficha.get("events", []):
                if evento.get("eventAction") != "expiration":
                    continue
                dia = re.match(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", str(evento.get("eventDate")))
                if dia:
                    fecha = date.fromisoformat(dia[0])
                    break
        except urllib.error.HTTPError as exc:
            if exc.code in (400, 404):  # no está registrado a este nivel
                continue
            return None, "fallo", None
        except _ERRORES:
            return None, "fallo", None
        return fecha, "" if fecha else "sin_fecha", nombre
    return None, "no_encontrado", None


def caducidad_dominio(dominio: str) -> date | None:
    """Cuándo caduca el registro del dominio; None si no se puede saber."""
    return buscar_caducidad(dominio)[0]


def _resolver_https(nombre: str, tipo: str) -> list[str] | None:
    """DNS sobre HTTPS con 1.1.1.1, para sistemas sin `dig` (Windows). None si falla."""
    url = _DOH + urlencode({"name": nombre, "type": tipo})
    peticion = urllib.request.Request(url, headers={"accept": "application/dns-json"})
    try:
        with urllib.request.urlopen(peticion, timeout=15) as respuesta:
            datos = json.load(respuesta)
        codigo = _TIPOS[tipo]
        return [a["data"].rstrip(".") for a in datos.get("Answer", []) if a.get("type") == codigo]
    except _ERRORES:
        return None


def _resolver(nombre: str, tipo: str = "A") -> list[str]:
    """Respuestas DNS desde un resolutor público (1.1.1.1), sin caché local."""
    try:
        r = subprocess.run(
            ["dig", "+short", tipo, nombre, "@1.1.1.1"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=15, check=False,
        )
        if r.returncode == 0:
            return [l.strip().rstrip(".") for l in r.stdout.splitlines() if l.strip()]
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    respuestas = _resolver_https(nombre, tipo)
    if respuestas is not None:
        return respuestas
    if tipo != "A":
        return []
    try:
        return sorted({i[4][0] for i in socket.getaddrinfo(nombre, None, socket.AF_INET)})
    except OSError:
        return []


def _es_cloudflare(ip: str) -> bool:
    try:
        direccion = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(direccion in ipaddress.ip_network(r) for r in _CLOUDFLARE_V4)


def _evaluar_dns(dominio: str, ip_vps: str) -> dict:
    resultado = {}
    for nombre in (dominio, f"www.{dominio}"):
        ips = [i for i in _resolver(nombre) if re.fullmatch(r"[0-9.]+", i)]
        resultado[nombre] = {
            "ips": ips,
            "apunta": ip_vps in ips,
            "cloudflare": any(_es_cloudflare(i) for i in ips),
        }
    return resultado


def _explicar_dns(dominio: str, ip_vps: str, dns: dict) -> None:
    principal = dns[dominio]
    if all(v["apunta"] for v in dns.values()):
        _exito_echo(f"El DNS ya apunta al VPS ({ip_vps}) para {dominio} y www.{dominio}.")
        return
    if principal["cloudflare"]:
        _aviso_echo(
            f"{dominio} resuelve a IPs de Cloudflare (proxy): el DNS no deja ver si apunta al VPS. "
            f"Revisa en Cloudflare que los registros A de @ y www tengan {ip_vps}."
        )
        return
    actual = ", ".join(principal["ips"]) or "ninguna IP"
    _aviso_echo(
        f"La migración está hecha, pero {dominio} apunta a {actual} y no al VPS ({ip_vps}). "
        "Hay que cambiar el DNS en el proveedor del dominio."
    )
    servidores = _resolver(dominio, "NS")
    if servidores:
        _secundario_echo(f"Nameservers actuales de {dominio}: {', '.join(servidores)}")
    _texto_echo("¿Cómo gestiona el DNS tu proveedor de dominio?")
    _secundario_echo("  1) El DNS está en el propio proveedor: cambio un registro A en su panel")
    _secundario_echo("  2) Quiero cambiar los nameservers a otro servicio de DNS (Cloudflare, OCI DNS…)")
    _secundario_echo("  3) No lo sé")
    try:
        opcion = _preguntar("Elige 1, 2 o 3", default="3", show_default=False).strip()
    except typer.Abort:
        opcion = "3"
    registro_a = [
        "Registro A (el DNS sigue en tu proveedor):",
        f"  - En el panel DNS del proveedor, cambia el registro A de «@» ({dominio}) a {ip_vps}.",
        f"  - Haz lo mismo con «www» (registro A a {ip_vps}, o CNAME www → {dominio}).",
        "  - No toques los registros MX, SPF (TXT) ni DKIM: el correo sigue igual.",
        "  - Tarda lo que diga el TTL del registro: de minutos a unas horas.",
    ]
    nameservers = [
        "Nameservers (el DNS pasa a otro servicio):",
        "  - Antes de cambiarlos, crea en el servicio nuevo TODOS los registros que hay hoy:",
        f"    A de @ y www → {ip_vps}, y además MX, TXT (SPF, verificaciones) y DKIM del correo.",
        "  - Si falta alguno, al cambiar los nameservers se cae el correo o esas verificaciones.",
        "  - Después cambia los nameservers en el proveedor del dominio. Puede tardar hasta 24-48 h.",
    ]
    bloques = {"1": [registro_a], "2": [nameservers]}.get(opcion, [registro_a, nameservers])
    for bloque in bloques:
        for linea in bloque:
            _texto_echo(linea)
