"""Inspector de SSL, dominio y correo: la red (dig, HTTPS y TLS) es de mentira."""

import io
import json
import socket
import ssl
import subprocess
import sys
import urllib.error
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from falsos import sitio_falso  # antes que wie.check
import wie.certificate as certificate
import wie.check as check
import wie.domain as dom
import wie.inspectors as inspectors
from wie.inspectors import errors, ssl_dns, web

_HOY = date(2026, 12, 23)
_RUN = subprocess.run  # el de verdad: `Red` sustituye `subprocess.run`
# Públicas: a las privadas o de documentación el inspector no se conecta.
_IP = "8.8.4.4"
_OTRA = "9.9.9.9"
_CLOUDFLARE = "104.21.3.4"
_CODIGOS = {"A": 1, "NS": 2, "CNAME": 5, "SOA": 6, "MX": 15, "TXT": 16}


def _fecha_cert(dia: date) -> str:
    meses = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
    return f"{meses[dia.month - 1]} {dia.day:2d} 12:00:00 {dia.year} GMT"


def _cert(dias=90, **cambios):
    cert = {
        "notAfter": _fecha_cert(_HOY + timedelta(days=dias)),
        "subjectAltName": (("DNS", "ejemplo.com"), ("DNS", "de-otro-cliente.com")),
        "issuer": ((("countryName", "US"),), (("organizationName", "Let's Encrypt"),)),
    }
    cert.update(cambios)
    return cert


def _no_vale(mensaje):
    exc = ssl.SSLCertVerificationError(1, mensaje)
    exc.verify_message = mensaje
    return exc


def _rdap(dias):
    return {
        "events": [
            {"eventAction": "registration", "eventDate": "2001-01-01T00:00:00Z"},
            {"eventAction": "expiration", "eventDate": f"{_HOY + timedelta(days=dias)}T04:00:00Z"},
        ]
    }


class Red:
    """Un Internet de juguete: DNS, RDAP y el TLS que sirve cada nombre."""

    def __init__(self, monkeypatch):
        self.zonas = {"ejemplo.com"}
        self.dns = {
            ("ejemplo.com", "A"): [_IP],
            ("www.ejemplo.com", "A"): [_IP],
            ("ejemplo.com", "MX"): ["10 correo.proveedor.net."],
            ("ejemplo.com", "TXT"): ['"otra cosa"', '"v=spf1 include:proveedor.net " "-all"'],
            ("_dmarc.ejemplo.com", "TXT"): ['"v=DMARC1; p=none; rua=mailto:ana@ejemplo.com"'],
        }
        self.fallan = set()  # (nombre, tipo) que dan SERVFAIL
        self.sin_dig = False
        self.sin_https = False
        self.doh = None  # cuerpo fijo para DNS por HTTPS
        self.certificados = {}  # nombre -> dict o excepción; si falta, uno bueno
        self.servicios = [[["com", "net", "ec", "uk"], ["https://rdap.test/v1/"]]]
        self.rdap = {"ejemplo.com": _rdap(200)}  # nombre -> dict, bytes, código o excepción
        self.iana = None  # sustituye a dns.json
        self.urls = []
        self.conexiones = []
        self.contextos = []
        self._destino = None
        monkeypatch.setattr(dom.subprocess, "run", self._dig)
        monkeypatch.setattr(dom.urllib.request, "urlopen", self._urlopen)
        monkeypatch.setattr(socket, "getaddrinfo", self._prohibido)
        monkeypatch.setattr(socket, "create_connection", self._conectar)
        red = self

        def envolver(contexto, sock, server_hostname=None, **kwargs):
            return red._tls(contexto, server_hostname)

        monkeypatch.setattr(ssl.SSLContext, "wrap_socket", envolver)

    def _prohibido(self, *args, **kwargs):
        raise AssertionError("esta prueba ha intentado salir a la red")

    # DNS

    def _zona(self, nombre):
        partes = nombre.split(".")
        for i in range(len(partes)):
            if ".".join(partes[i:]) in self.zonas:
                return ".".join(partes[i:])
        return partes[-1]

    def _registros(self, nombre, tipo):
        if (nombre, tipo) in self.dns:
            return self.dns[nombre, tipo]
        comodin = "*." + nombre.split(".", 1)[-1]
        return self.dns.get((comodin, tipo), [])

    def _existe(self, nombre):
        return nombre in self.zonas or any(n == nombre for n, _ in self.dns)

    def _dig(self, orden, **kwargs):
        assert orden[0] == "dig", orden
        if self.sin_dig:
            raise FileNotFoundError("dig")
        tipo, nombre = orden[-3], orden[-2].lower()
        if "+short" in orden:
            datos = [] if (nombre, tipo) in self.fallan else self._registros(nombre, tipo)
            return subprocess.CompletedProcess(orden, 0, "".join(f"{d}\n" for d in datos), "")
        estado = "SERVFAIL" if (nombre, tipo) in self.fallan else (
            "NOERROR" if self._existe(nombre) or self._registros(nombre, tipo) else "NXDOMAIN"
        )
        lineas = [";; Got answer:", f";; ->>HEADER<<- opcode: QUERY, status: {estado}, id: 1"]
        if estado != "SERVFAIL":
            zona = self._zona(nombre)
            datos = self._registros(nombre, tipo)
            soa = f"{zona}.\t300\tIN\tSOA\tns1.{zona}. admin.{zona}. 1 2 3 4 5"
            if tipo == "SOA" and zona == nombre:
                lineas += [";; ANSWER SECTION:", soa]
            elif datos:
                lineas.append(";; ANSWER SECTION:")
                lineas += [f"{nombre}.\t300\tIN\t{tipo}\t{d}" for d in datos]
            else:
                lineas += [";; AUTHORITY SECTION:", soa]
        return subprocess.CompletedProcess(orden, 0, "\n".join(lineas) + "\n", "")

    # HTTPS: DNS sobre HTTPS y RDAP

    def _urlopen(self, peticion, timeout=None):
        assert timeout and timeout <= 15
        url = peticion.full_url
        self.urls.append(url)
        assert url.startswith("https://"), url
        if self.sin_https:
            raise urllib.error.URLError("sin red")
        if url.startswith("https://cloudflare-dns.com/"):
            return self._dns_https(url)
        if url == "https://data.iana.org/rdap/dns.json":
            cuerpo = {"services": self.servicios} if self.iana is None else self.iana
        else:
            assert url.startswith("https://rdap.test/v1/domain/"), url
            cuerpo = self.rdap.get(url.rsplit("/", 1)[-1], 404)
        if isinstance(cuerpo, BaseException):
            raise cuerpo
        if isinstance(cuerpo, int):
            raise urllib.error.HTTPError(url, cuerpo, "no", {}, None)
        return io.BytesIO(cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo).encode())

    def _dns_https(self, url):
        if self.doh is not None:
            return io.BytesIO(self.doh)
        consulta = parse_qs(urlsplit(url).query)
        nombre, tipo = consulta["name"][0], consulta["type"][0]
        if (nombre, tipo) in self.fallan:
            return io.BytesIO(b'{"Status": 2}')
        zona = self._zona(nombre)
        datos = self._registros(nombre, tipo)
        soa = {"name": zona + ".", "type": 6, "data": f"ns1.{zona}. admin.{zona}. 1 2 3 4 5"}
        cuerpo = {"Status": 0 if self._existe(nombre) or datos else 3}
        if tipo == "SOA" and zona == nombre:
            cuerpo["Answer"] = [soa]
        elif datos:
            cuerpo["Answer"] = [
                {"name": nombre + ".", "type": _CODIGOS[tipo], "data": d} for d in datos
            ]
        else:
            cuerpo["Authority"] = [soa]
        return io.BytesIO(json.dumps(cuerpo).encode())

    # TLS

    def _conectar(self, destino, timeout=None, *args, **kwargs):
        assert timeout
        self._destino = destino
        return io.BytesIO()

    def _tls(self, contexto, nombre):
        self.conexiones.append((nombre, *self._destino))
        self.contextos.append((contexto.check_hostname, contexto.verify_mode))
        cert = self.certificados.get(nombre)
        if cert is None:
            cert = _cert()
        if isinstance(cert, BaseException):
            raise cert

        class Conexion(io.BytesIO):
            def getpeercert(self):
                return cert

        return Conexion()


@pytest.fixture
def red(monkeypatch):
    return Red(monkeypatch)


def _sitio(dominio="ejemplo.com", ip=_IP):
    s = sitio_falso([])
    s.dominio, s.ip = dominio, ip
    return s


def _revisar(dominio="ejemplo.com", ip=_IP, hoy=_HOY):
    """De principio a fin, como lo hace `wie check`."""
    datos, hallazgos = check.revisar(_sitio(dominio, ip), [ssl_dns], hoy)
    assert "ssl" in datos, hallazgos  # el inspector no puede haber reventado
    json.dumps(datos)
    return datos["ssl"], hallazgos


def _graves(hallazgos):
    return [(h.recurso, h.riesgo) for h in hallazgos if h.riesgo in ("alto", "medio")]


def _de(hallazgos, texto):
    return [h for h in hallazgos if texto in f"{h.recurso}: {h.evidencia}"]


def test_un_sitio_sano_no_tiene_nada_que_decir(red):
    datos, hallazgos = _revisar()
    assert hallazgos == []
    assert datos["dominio"] == {
        "registro": "ejemplo.com", "caduca": str(_HOY + timedelta(days=200)), "motivo": "",
    }
    assert datos["correo"] == {"mx": True, "spf": True, "dmarc": True}
    assert set(datos["nombres"]) == {"ejemplo.com", "www.ejemplo.com"}
    assert red.conexiones == [("ejemplo.com", _IP, 443), ("www.ejemplo.com", _IP, 443)]
    assert set(red.contextos) == {(True, ssl.CERT_REQUIRED)}


def test_los_datos_no_llevan_ips_correos_ni_dominios_de_otros(red):
    red.dns["ejemplo.com", "A"] = [_OTRA]
    datos, hallazgos = _revisar()
    todo = json.dumps(datos) + " ".join(f"{h.recurso} {h.evidencia}" for h in hallazgos)
    for secreto in (_IP, _OTRA, "ana@", "mailto", "de-otro-cliente", "correo.proveedor.net"):
        assert secreto not in todo


# Criterio 1: sin RDAP es «desconocido»


@pytest.mark.parametrize("tld", ["es", "mx", "io"])
def test_una_extension_sin_rdap_es_desconocido_sin_fallar(red, tld):
    datos, hallazgos = _revisar(f"ejemplo.{tld}")
    assert datos["dominio"]["motivo"] == "sin_rdap" and datos["dominio"]["caduca"] is None
    (h,) = _de(hallazgos, "caduca")
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert f".{tld}" in h.evidencia and "RDAP" in h.evidencia
    assert not [u for u in red.urls if "/domain/" in u]
    assert dom.caducidad_dominio(f"ejemplo.{tld}") is None


@pytest.mark.parametrize(
    "iana",
    [
        urllib.error.URLError("sin red"), 503, b"<html>", b"[]", {}, {"services": None},
        {"services": [["com"]]}, {"services": [[["com"], "https://rdap.test/v1/"]]},
        {"services": [[["com"], ["file:///etc/passwd"]]]}, b"[" * 100_000,
    ],
    ids=["red", "503", "html", "lista", "vacio", "null", "corto", "url-texto", "file", "anidado"],
)
def test_si_la_lista_de_iana_falla_es_desconocido(red, iana):
    red.iana = iana
    datos, hallazgos = _revisar()
    assert datos["dominio"]["motivo"] == "fallo"
    (h,) = _de(hallazgos, "caduca")
    assert (h.riesgo, h.confianza) == ("info", "desconocido")


@pytest.mark.parametrize(
    "respuesta",
    [
        urllib.error.URLError("sin red"), TimeoutError(), 429, 500, b"<html>", b"[]", b"{}",
        b'{"events": 3}', b'{"events": ["expiration"]}', b"[" * 100_000,
        {"events": [{"eventAction": "expiration", "eventDate": "2027-13-45T00:00:00Z"}]},
        {"events": [{"eventAction": "expiration", "eventDate": "\x1b[31mpronto"}]},
        {"events": [{"eventAction": "expiration", "eventDate": 20270101}]},
        {"events": [{"eventAction": "registration", "eventDate": "2001-01-01T00:00:00Z"}]},
    ],
    ids=[
        "red", "tiempo", "429", "500", "html", "lista", "vacio", "numero", "textos", "anidado",
        "fecha-imposible", "escapes", "fecha-numero", "sin-caducidad",
    ],
)
def test_una_respuesta_rdap_rara_es_desconocido(red, respuesta):
    red.rdap["ejemplo.com"] = respuesta
    datos, hallazgos = _revisar()
    assert datos["dominio"]["caduca"] is None
    (h,) = _de(hallazgos, "caduca")
    assert (h.riesgo, h.confianza) == ("info", "desconocido") and "\x1b" not in h.evidencia


# Criterio 2: la caducidad del dominio


@pytest.mark.parametrize(
    "dias, riesgos", [(-3, ["alto"]), (0, ["alto"]), (29, ["alto"]), (30, []), (365, [])]
)
def test_caducidad_del_dominio(red, dias, riesgos):
    red.rdap["ejemplo.com"] = _rdap(dias)
    _, hallazgos = _revisar()
    assert [h.riesgo for h in hallazgos] == riesgos
    if riesgos:
        fecha = _HOY + timedelta(days=dias)
        assert f"{fecha:%d-%m-%Y}" in hallazgos[0].evidencia
        assert hallazgos[0].recurso == "dominio ejemplo.com"
        assert ("caducó" in hallazgos[0].evidencia) == (dias < 0)


def test_caducidad_dominio_devuelve_la_fecha(red):
    assert dom.caducidad_dominio("ejemplo.com") == _HOY + timedelta(days=200)


@pytest.mark.parametrize("codigo", [404, 400])
def test_en_un_subdominio_se_pregunta_por_el_dominio_registrado(red, codigo):
    red.dns = {("tienda.blog.ejemplo.com", "A"): [_IP]}
    red.rdap = {
        "tienda.blog.ejemplo.com": codigo, "blog.ejemplo.com": codigo, "ejemplo.com": _rdap(29),
    }
    datos, hallazgos = _revisar("tienda.blog.ejemplo.com")
    assert datos["dominio"]["registro"] == "ejemplo.com"
    (h,) = _de(hallazgos, "caduca")
    assert h.recurso == "dominio ejemplo.com" and h.riesgo == "alto"


@pytest.mark.parametrize("sufijo", ["com.ec", "co.uk"])
def test_no_se_atribuye_al_sitio_la_caducidad_del_sufijo(red, sufijo):
    red.rdap = {sufijo: _rdap(1)}
    datos, hallazgos = _revisar(f"ejemplo.{sufijo}")
    assert datos["dominio"]["caduca"] is None and not _graves(hallazgos)
    assert not [u for u in red.urls if u.endswith(f"/domain/{sufijo}")]


# Criterio 3: el correo


def test_con_mx_y_sin_spf_es_medio(red):
    red.dns["ejemplo.com", "TXT"] = ['"google-site-verification=x"', '"v=spf10 no"']
    datos, hallazgos = _revisar()
    assert datos["correo"]["spf"] is False
    (h,) = hallazgos
    assert (h.riesgo, h.confianza) == ("medio", "confirmado") and "SPF" in h.evidencia


@pytest.mark.parametrize("falla", ["MX", "TXT"])
def test_si_la_consulta_del_correo_falla_es_desconocido(red, falla):
    red.dns["ejemplo.com", "TXT"] = []
    red.fallan.add(("ejemplo.com", falla))
    _, hallazgos = _revisar()
    (h,) = _de(hallazgos, "SPF")
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert not _graves(hallazgos)


def test_si_falla_el_mx_pero_hay_spf_no_hay_nada_que_decir_de_spf(red):
    red.fallan.add(("ejemplo.com", "MX"))
    assert _revisar()[1] == []


@pytest.mark.parametrize("mx", [[], ["0 ."]], ids=["sin-mx", "mx-nulo"])
def test_sin_correo_no_se_pide_spf(red, mx):
    red.dns["ejemplo.com", "MX"] = mx
    red.dns["ejemplo.com", "TXT"] = []
    datos, hallazgos = _revisar()
    assert datos["correo"]["mx"] is False and hallazgos == []


@pytest.mark.parametrize("dmarc", [[], ['"otra cosa"']])
def test_sin_dmarc_es_bajo(red, dmarc):
    red.dns["_dmarc.ejemplo.com", "TXT"] = dmarc
    (h,) = _revisar()[1]
    assert h.riesgo == "bajo" and "DMARC" in h.evidencia


def test_si_falla_la_consulta_de_dmarc_es_desconocido(red):
    red.fallan.add(("_dmarc.ejemplo.com", "TXT"))
    (h,) = _revisar()[1]
    assert (h.riesgo, h.confianza) == ("info", "desconocido") and "DMARC" in h.evidencia


def test_un_subdominio_hereda_el_dmarc_de_su_zona(red):
    red.dns["blog.ejemplo.com", "A"] = [_IP]
    datos, hallazgos = _revisar("blog.ejemplo.com")
    assert datos["correo"]["dmarc"] is True and hallazgos == []
    red.dns["_dmarc.ejemplo.com", "TXT"] = []
    (h,) = _revisar("blog.ejemplo.com")[1]
    assert h.riesgo == "bajo" and "DMARC" in h.evidencia


def test_sin_ninguna_red_todo_es_desconocido(red):
    red.sin_dig = red.sin_https = True
    with pytest.MonkeyPatch.context() as m:
        m.setattr(socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(OSError("sin red")))
        _, hallazgos = _revisar()
    assert hallazgos and {(h.riesgo, h.confianza) for h in hallazgos} == {("info", "desconocido")}
    assert red.conexiones == []


# Certificado


@pytest.mark.parametrize(
    "dias, riesgo",
    [(-1, "alto"), (13, "alto"), (14, "medio"), (24, "medio"), (25, None), (90, None)],
)
def test_caducidad_del_certificado(red, dias, riesgo):
    red.certificados["ejemplo.com"] = _cert(dias)
    _, hallazgos = _revisar()
    assert _graves(hallazgos) == ([("certificado de ejemplo.com", riesgo)] if riesgo else [])
    assert len(hallazgos) == (1 if riesgo else 0)


@pytest.mark.parametrize(
    "mensaje, texto",
    [
        ("certificate has expired", "ha caducado"),
        ("Hostname mismatch, certificate is not valid for 'www.ejemplo.com'.", "no cubre"),
        ("self-signed certificate", "autofirmado"),
        ("unable to get local issuer certificate", "cadena"),
        ("algo nuevo", "algo nuevo"),
    ],
)
def test_un_certificado_que_no_vale_es_alto(red, mensaje, texto):
    red.certificados["www.ejemplo.com"] = _no_vale(mensaje)
    datos, hallazgos = _revisar()
    (h,) = hallazgos
    assert (h.recurso, h.riesgo, h.confianza) == ("certificado de www.ejemplo.com", "alto", "confirmado")
    assert texto in h.evidencia and h.orden == "wie ssl repair ejemplo.com"
    assert datos["nombres"]["www.ejemplo.com"]["certificado"]["valido"] is False


@pytest.mark.parametrize(
    "fallo",
    [
        ConnectionRefusedError(61, "Connection refused"), TimeoutError(), ConnectionResetError(),
        ssl.SSLEOFError(8, "EOF"), ssl.SSLError(1, "tlsv1 alert"), UnicodeError("label too long"),
    ],
    ids=["cerrado", "tiempo", "reset", "eof", "alerta", "unicode"],
)
def test_un_corte_no_es_un_certificado_malo(red, fallo):
    red.certificados["ejemplo.com"] = fallo
    datos, hallazgos = _revisar()
    (h,) = hallazgos
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert h.recurso == "certificado de ejemplo.com"
    assert datos["nombres"]["ejemplo.com"]["certificado"]["valido"] is None


@pytest.mark.parametrize(
    "cambios",
    [
        {"notAfter": "nunca"}, {"notAfter": None}, {"notAfter": "Jan  1 00:00:00 999999 GMT"},
        {"issuer": 3}, {"subjectAltName": "x"},
    ],
    ids=["texto", "null", "enorme", "emisor", "nombres"],
)
def test_un_certificado_de_forma_rara_no_tumba_el_inspector(red, cambios):
    red.certificados["ejemplo.com"] = _cert(**cambios)
    _, hallazgos = _revisar()
    assert not _graves(hallazgos)
    if "notAfter" in cambios:
        (h,) = hallazgos
        assert (h.riesgo, h.confianza) == ("info", "desconocido")


def test_certificado_servido(red):
    cert = certificate.certificado_servido("ejemplo.com", _IP, 8443)
    assert cert == {
        "valido": True,
        "nombres": ["ejemplo.com", "de-otro-cliente.com"],
        "emisor": "Let's Encrypt",
        "caduca": str(_HOY + timedelta(days=90)),
        "motivo": "",
    }
    assert red.conexiones == [("ejemplo.com", _IP, 8443)]


def test_si_una_ip_no_responde_se_prueba_la_siguiente(red, monkeypatch):
    red.dns["ejemplo.com", "A"] = [_OTRA, _IP]
    conectar = red._conectar

    def solo_la_segunda(destino, timeout=None, *args, **kwargs):
        if destino[0] == _OTRA:
            raise ConnectionRefusedError()
        return conectar(destino, timeout)

    monkeypatch.setattr(socket, "create_connection", solo_la_segunda)
    datos, hallazgos = _revisar()
    assert datos["nombres"]["ejemplo.com"]["certificado"]["valido"] is True and hallazgos == []


@pytest.mark.parametrize("ip", ["127.0.0.1", "10.0.0.5", "192.168.1.10", "999.999.999.999"])
def test_no_se_conecta_a_direcciones_que_no_son_publicas(red, ip):
    red.dns["ejemplo.com", "A"] = red.dns["www.ejemplo.com", "A"] = [ip]
    _, hallazgos = _revisar()
    assert red.conexiones == [] and not _graves(hallazgos)
    assert {h.riesgo for h in hallazgos} == {"info"}


# www y subdominios


def test_en_un_subdominio_no_se_mira_www(red):
    red.dns["blog.ejemplo.com", "A"] = [_IP]
    red.dns["*.ejemplo.com", "A"] = [_OTRA]  # un comodín haría responder a www.blog
    red.dns["*.blog.ejemplo.com", "A"] = [_OTRA]
    datos, _ = _revisar("blog.ejemplo.com")
    assert set(datos["nombres"]) == {"blog.ejemplo.com"}
    assert [c[0] for c in red.conexiones] == ["blog.ejemplo.com"]


def test_un_subdominio_que_es_un_cname_tampoco(red, monkeypatch):
    red.dns["blog.ejemplo.com", "A"] = ["destino.alojamiento.net.", _IP]
    dig = red._dig

    def con_cname(orden, **kwargs):
        if orden[-3:-1] == ["SOA", "blog.ejemplo.com"]:
            salida = (
                ";; ->>HEADER<<- opcode: QUERY, status: NOERROR, id: 1\n"
                ";; ANSWER SECTION:\nblog.ejemplo.com.\t1\tIN\tCNAME\tdestino.alojamiento.net.\n"
                ";; AUTHORITY SECTION:\nalojamiento.net.\t1\tIN\tSOA\ta. b. 1 2 3 4 5\n"
            )
            return subprocess.CompletedProcess(orden, 0, salida, "")
        return dig(orden, **kwargs)

    monkeypatch.setattr(dom.subprocess, "run", con_cname)
    datos, _ = _revisar("blog.ejemplo.com")
    assert set(datos["nombres"]) == {"blog.ejemplo.com"} and datos["correo"]["dmarc"] is True
    assert not [u for u in red.urls if "alojamiento" in u]


def test_si_no_se_sabe_la_zona_se_dice_que_no_se_miro_www(red):
    red.fallan.add(("ejemplo.com", "SOA"))
    datos, hallazgos = _revisar()
    assert datos["zona_conocida"] is False and set(datos["nombres"]) == {"ejemplo.com"}
    (h,) = _de(hallazgos, "www")
    assert (h.riesgo, h.confianza) == ("info", "desconocido")


def test_un_dominio_con_www_mira_los_dos(red):
    datos, hallazgos = _revisar("www.ejemplo.com")
    assert set(datos["nombres"]) == {"ejemplo.com", "www.ejemplo.com"} and hallazgos == []


def test_sin_registro_de_www(red):
    del red.dns["www.ejemplo.com", "A"]
    datos, hallazgos = _revisar()
    (h,) = hallazgos
    assert datos["nombres"]["www.ejemplo.com"]["dns"] == "sin_registro"
    assert h.riesgo == "info" and "www.ejemplo.com" in h.recurso
    assert [c[0] for c in red.conexiones] == ["ejemplo.com"]


def test_si_falla_el_dns_de_un_nombre_es_desconocido(red):
    red.fallan.add(("www.ejemplo.com", "A"))
    datos, hallazgos = _revisar()
    (h,) = hallazgos
    assert datos["nombres"]["www.ejemplo.com"] == {"dns": "fallo"}
    assert (h.riesgo, h.confianza) == ("info", "desconocido")


# A dónde apunta


def test_un_dominio_que_apunta_a_otro_servidor(red):
    red.dns["ejemplo.com", "A"] = red.dns["www.ejemplo.com", "A"] = [_OTRA]
    red.certificados["ejemplo.com"] = _no_vale("certificate has expired")
    datos, hallazgos = _revisar()
    assert datos["nombres"]["ejemplo.com"]["apunta"] is False
    otros = _de(hallazgos, "no apunta a este servidor")
    assert [(h.riesgo, h.confianza) for h in otros] == [("info", "probable")] * 2
    (alto,) = [h for h in hallazgos if h.riesgo == "alto"]
    assert alto.orden == "wie ssl status ejemplo.com"  # ese certificado no es de aquí


def test_detras_de_cloudflare_no_se_dice_que_apunta_a_otro(red):
    red.dns["ejemplo.com", "A"] = red.dns["www.ejemplo.com", "A"] = [_CLOUDFLARE]
    datos, hallazgos = _revisar()
    assert datos["nombres"]["ejemplo.com"]["cloudflare"] is True and hallazgos == []


@pytest.mark.parametrize("ip", [None, "10.0.0.5", "100.64.0.2", "2001:4860:4860::8888"])
def test_sin_la_ip_publica_del_servidor_no_se_afirma_a_donde_apunta(red, ip):
    datos, hallazgos = _revisar(ip=ip)
    assert datos["nombres"]["ejemplo.com"]["apunta"] is None
    assert hallazgos and {(h.riesgo, h.confianza) for h in hallazgos} == {("info", "desconocido")}
    assert not _de(hallazgos, "no apunta a este servidor")


# La consulta DNS


@pytest.mark.parametrize("sin_dig", [False, True], ids=["dig", "https"])
def test_consultar_distingue_servfail_de_que_no_exista(red, sin_dig):
    red.sin_dig = sin_dig
    assert dom.consultar("nada.ejemplo.com", "A") == dom.Respuesta([], "ejemplo.com")
    assert dom.consultar("ejemplo.com", "A").datos == [_IP]
    assert dom.consultar("ejemplo.com", "MX").datos == ["10 correo.proveedor.net"]
    assert dom.consultar("ejemplo.com", "TXT").datos[1] == "v=spf1 include:proveedor.net -all"
    assert dom.zona_de("blog.ejemplo.com") == "ejemplo.com"
    red.fallan.add(("ejemplo.com", "A"))
    assert dom.consultar("ejemplo.com", "A") is None


def test_sin_dig_el_inspector_va_por_https(red):
    red.sin_dig = True
    red.dns["ejemplo.com", "TXT"] = []
    datos, hallazgos = _revisar()
    assert datos["nombres"]["ejemplo.com"]["apunta"] is True
    assert _graves(hallazgos) == [("correo de ejemplo.com", "medio")]


@pytest.mark.parametrize(
    "cuerpo",
    [
        b"<html>", b"[]", b"{}", b'{"Status": 2}', b'{"Status": 0, "Answer": 3}',
        b'{"Status": 0, "Answer": ["x"]}', b'{"Status": 0, "Answer": [{"type": 1, "data": 5}]}',
        b'{"Status": 0, "Answer": [{"data": "x"}]}', b"[" * 100_000,
    ],
)
def test_una_respuesta_dns_rara_es_desconocido(red, cuerpo):
    red.sin_dig = True
    red.doh = cuerpo
    with pytest.MonkeyPatch.context() as m:
        m.setattr(socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(OSError("sin red")))
        _, hallazgos = _revisar()
    assert not _graves(hallazgos) and not _de(hallazgos, "no tiene")


def test_ssl_va_antes_que_web():
    lista = inspectors.INSPECTORES
    assert lista.index(errors) < lista.index(ssl_dns) < lista.index(web)
    assert ssl_dns.NOMBRE == "ssl" and not getattr(ssl_dns, "NECESITA_WORDPRESS", False)


@pytest.mark.parametrize("modulo", ["wie.inspectors.ssl_dns", "wie.certificate"])
def test_se_puede_importar_el_primero(modulo):
    r = _RUN(
        [sys.executable, "-c", f"import {modulo}"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr
