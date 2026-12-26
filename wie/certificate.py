"""El certificado que un servidor sirve para un nombre (solo lectura)."""

from __future__ import annotations

import socket
import ssl
from datetime import datetime, timezone


def _caducidad(texto) -> str | None:
    """`notAfter` como AAAA-MM-DD; None si no es una fecha."""
    try:
        segundos = ssl.cert_time_to_seconds(texto)
        return datetime.fromtimestamp(segundos, timezone.utc).date().isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _nombres(cert: dict) -> list[str]:
    try:
        return [str(valor) for tipo, valor in cert.get("subjectAltName", ()) if tipo == "DNS"]
    except (TypeError, ValueError):
        return []


def _emisor(cert: dict) -> str | None:
    try:
        campos = dict(par for grupo in cert.get("issuer", ()) for par in grupo)
        nombre = campos.get("organizationName") or campos.get("commonName")
    except (TypeError, ValueError):
        return None
    return str(nombre) if nombre else None


def certificado_servido(nombre: str, ip: str, puerto: int = 443) -> dict:
    """Pide `nombre` a `ip` validando el certificado y el nombre.

    `valido` es True, False (se ha visto y no vale) o None (no se pudo ver).
    """
    resultado = {"valido": None, "nombres": [], "emisor": None, "caduca": None, "motivo": ""}
    try:
        contexto = ssl.create_default_context()
        with socket.create_connection((ip, puerto), 10) as conexion, \
             contexto.wrap_socket(conexion, server_hostname=nombre) as tls:
            cert = tls.getpeercert()
    except ssl.SSLCertVerificationError as exc:  # antes: también es OSError y ValueError
        return {**resultado, "valido": False, "motivo": exc.verify_message or str(exc)}
    except ssl.SSLError as exc:
        return {**resultado, "motivo": f"no se pudo negociar TLS en el puerto {puerto} ({exc})"}
    except (OSError, ValueError) as exc:
        return {**resultado, "motivo": f"no responde en el puerto {puerto} ({exc})"}
    cert = cert or {}
    return {
        **resultado,
        "valido": True,
        "nombres": _nombres(cert),
        "emisor": _emisor(cert),
        "caduca": _caducidad(cert.get("notAfter")),
    }
