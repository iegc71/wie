"""DNS de un dominio: a dónde apunta y qué hay que cambiar (solo lectura)."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
import subprocess
import urllib.request
from urllib.parse import urlencode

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


def _resolver_https(nombre: str, tipo: str) -> list[str] | None:
    """DNS sobre HTTPS con 1.1.1.1, para sistemas sin `dig` (Windows). None si falla."""
    url = "https://cloudflare-dns.com/dns-query?" + urlencode({"name": nombre, "type": tipo})
    peticion = urllib.request.Request(url, headers={"accept": "application/dns-json"})
    try:
        with urllib.request.urlopen(peticion, timeout=15) as respuesta:
            datos = json.load(respuesta)
    except (OSError, ValueError):
        return None
    codigo = {"A": 1, "NS": 2}[tipo]
    return [a["data"].rstrip(".") for a in datos.get("Answer", []) if a.get("type") == codigo]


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
