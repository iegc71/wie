import pytest

import wie.cli  # noqa: F401 -- antes que wie.domain (se importan entre sí)
import wie.domain as dom
from falsos import respuestas


@pytest.fixture(autouse=True)
def sin_red(monkeypatch):
    """Ninguna de estas pruebas puede consultar el DNS de verdad."""

    def prohibido(*args, **kwargs):
        raise AssertionError("esta prueba ha intentado salir a la red")

    monkeypatch.setattr(dom.subprocess, "run", prohibido)
    monkeypatch.setattr(dom.urllib.request, "urlopen", prohibido)
    monkeypatch.setattr(dom.socket, "getaddrinfo", prohibido)


def test_dns_apunta_y_cloudflare(monkeypatch):
    monkeypatch.setattr(dom, "_resolver", lambda n, t="A": ["1.2.3.4"])
    assert all(v["apunta"] for v in dom._evaluar_dns("d.com", "1.2.3.4").values())
    monkeypatch.setattr(dom, "_resolver", lambda n, t="A": ["104.21.3.4"])
    assert dom._evaluar_dns("d.com", "1.2.3.4")["d.com"]["cloudflare"]


def test_dns_no_apunta_explica_el_registro_a(monkeypatch, capsys):
    monkeypatch.setattr(dom, "_resolver", lambda n, t="A": ["ns1.proveedor.com"] if t == "NS" else ["9.9.9.9"])
    respuestas(monkeypatch, "1")
    dom._explicar_dns("d.com", "1.2.3.4", dom._evaluar_dns("d.com", "1.2.3.4"))
    salida = capsys.readouterr().out
    assert "apunta a 9.9.9.9" in salida and "registro A de «@»" in salida
    assert "Nameservers (el DNS" not in salida and "ns1.proveedor.com" in salida
