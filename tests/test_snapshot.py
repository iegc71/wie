"""La foto de la web: qué se pide, cómo se lee y qué cuenta como empeorar.

El script se ejecuta de verdad con `sh` contra un servidor en 127.0.0.1.
"""

import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import wie.cli  # noqa: F401 -- antes que wie.importar (se importan entre sí)
import wie.importar as im
from wie import snapshot
from wie.snapshot import Foto, Pagina

from falsos import sitio_falso

WOO = "eval-file"
CARGA = "WIE_CARGA_OK"
FOTO = "command -v curl"
CARGA_BIEN = (CARGA, 0, "WIE_CARGA_OK")


def linea(url, codigo="200", bytes_="5000", noindex="no", fallo="", via="local", destino=""):
    return f"WIE\turl\t{codigo}\t{bytes_}\t{noindex}\t{fallo}\t{via}\t{destino}\t{url}\n"


def contestar(s, **campos):
    """El servidor contesta a cada URL pedida con una línea como las del script."""

    def salida():
        _, entrada = s.remoto.llamadas[-1]
        return "".join(linea(u, **campos) for u in entrada.decode().splitlines())

    s.remoto.reglas.insert(0, (FOTO, 0, salida))


def pedidas(s):
    return [e.decode() for script, e in s.remoto.llamadas if FOTO in script][-1].splitlines()


def sin_azar(url):
    base, separador, azar = url.rpartition("wie=")
    assert separador and azar.isalnum(), url
    return base[:-1]


def pagina(ruta="/", codigo="200", bytes_=5000, error="", via="local"):
    return Pagina(f"https://ejemplo.com{ruta}", codigo, bytes_, False, error, via)


def foto(*paginas, carga=""):
    return Foto(list(paginas), carga)


# Criterio 1: cada fila de la tabla


@pytest.mark.parametrize(
    "antes, despues, frase",
    [
        (foto(), foto(carga="código 255: Fatal"), "WordPress ya no carga: código 255: Fatal"),
        (foto(pagina("/tienda")), foto(pagina("/tienda", "500")), "/tienda responde 500 (antes 200)"),
        (foto(pagina("/a", "301")), foto(pagina("/a", "404")), "/a responde 404 (antes 301)"),
        (foto(pagina("/a")), foto(pagina("/a", "000")), "/a responde 000 (antes 200)"),
        (foto(pagina()), foto(pagina(error="Fatal error")), '/ muestra "Fatal error"'),
        (foto(pagina(bytes_=1001)), foto(pagina(bytes_=200)), "/ ha quedado casi vacía"),
    ],
)
def test_cada_empeoramiento_tiene_su_frase(antes, despues, frase):
    assert frase in snapshot.comparar(antes, despues)


@pytest.mark.parametrize(
    "antes, despues",
    [
        (pagina(), pagina()),
        (pagina(), pagina(codigo="302", bytes_=4)),  # una redirección cuenta como buena
        (pagina(bytes_=1000), pagina(bytes_=10)),
        (pagina(bytes_=5000), pagina(bytes_=1000)),  # justo el 20 %
        (pagina(), pagina(codigo="204")),
    ],
)
def test_lo_que_no_esta_en_la_tabla_no_cuenta(antes, despues):
    assert snapshot.comparar(foto(antes), foto(despues)) == []


# Criterio 2: lo que ya estaba mal


@pytest.mark.parametrize(
    "antes, despues",
    [
        (foto(pagina(codigo="500", bytes_=50)), foto(pagina(codigo="503", bytes_=5))),
        (foto(pagina(codigo="000", bytes_=4)), foto(pagina(codigo="000", bytes_=4))),
        (foto(pagina(error="Fatal error")), foto(pagina(error="Parse error"))),
        (foto(carga="código 1: roto"), foto(carga="código 255: peor")),
    ],
)
def test_lo_que_ya_fallaba_no_cuenta(antes, despues):
    assert snapshot.comparar(antes, despues) == []


def test_las_paginas_se_emparejan_sin_el_parametro_de_azar_y_no_se_ensena():
    antes = foto(pagina("/tienda?wie=aaaa"), pagina("/index.php?rest_route=/&wie=aaaa"))
    despues = foto(
        pagina("/index.php?rest_route=/&wie=bbbb", "500"), pagina("/tienda?wie=bbbb", "404")
    )
    assert snapshot.comparar(antes, despues) == [
        "/tienda responde 404 (antes 200)",
        "/index.php?rest_route=/ responde 500 (antes 200)",
    ]


def test_las_frases_no_llevan_secuencias_del_terminal():
    antes = foto(pagina("/a"))
    despues = foto(pagina("/a\x1b[31m", error="x"), carga="código 1: \x1b]0;t\x07mal\nWIE")
    despues.paginas.append(pagina("/a", error="Fatal\x1b[2J error"))
    frases = snapshot.comparar(antes, despues)
    assert "WordPress ya no carga: código 1: mal WIE" in frases
    assert '/a muestra "Fatal error"' in frases
    assert snapshot.comparar(foto(pagina("/\x1b[31mb")), foto(pagina("/\x1b[31mb", "500"))) == [
        "/b responde 500 (antes 200)"
    ]


# Qué se pide


def test_direcciones_de_un_sitio_con_woocommerce():
    s = sitio_falso(
        [
            (
                "post list",
                0,
                "Aviso: algo de un plugin\nhttps://ejemplo.com/\nhttps://ejemplo.com/uno/\n"
                "https://ejemplo.com/?p=7\n",
            ),
            (WOO, 0, 'WIE_JSON ["https://ejemplo.com/carrito/","https://ejemplo.com/pagar/"]\n'),
        ]
    )
    urls = snapshot.direcciones(s)
    assert [sin_azar(u) for u in urls] == [
        "https://ejemplo.com/",
        "https://ejemplo.com/wp-login.php",
        "https://ejemplo.com/index.php?rest_route=/",
        "https://ejemplo.com/uno/",
        "https://ejemplo.com/?p=7",
        "https://ejemplo.com/carrito/",
        "https://ejemplo.com/pagar/",
    ]
    (listar,) = [o for o, _ in s.remoto.llamadas if "post list" in o]
    assert (
        "wpx post list --post_type=page,post --post_status=publish --posts_per_page=3 --field=url"
        in listar
    )
    (_, codigo), = [(o, e) for o, e in s.remoto.llamadas if WOO in o]
    assert b"function_exists('wc_get_page_permalink')" in codigo


# Criterio 4


def test_el_parametro_se_anade_con_interrogacion_o_con_ampersand():
    urls = snapshot.direcciones(sitio_falso([]))
    home, login, rest = urls
    assert home.startswith("https://ejemplo.com/?wie=")  # con «/»: el script saca de ahí el host
    assert login.startswith("https://ejemplo.com/wp-login.php?wie=")
    assert rest.startswith("https://ejemplo.com/index.php?rest_route=/&wie=")
    assert rest.count("?") == 1


def test_direcciones_aunque_wordpress_no_cargue():
    s = sitio_falso([("post list", 255, "https://ejemplo.com/basura\n"), (WOO, 255, "Fatal error")])
    assert [sin_azar(u) for u in snapshot.direcciones(s)] == [
        "https://ejemplo.com/",
        "https://ejemplo.com/wp-login.php",
        "https://ejemplo.com/index.php?rest_route=/",
    ]


@pytest.mark.parametrize("home", ["", "Notice: algo", "ftp://ejemplo.com", "https://a@ejemplo.com"])
def test_sin_un_home_valido_se_usa_el_dominio(home):
    s = sitio_falso([])
    s.info["home"] = home
    assert sin_azar(snapshot.direcciones(s)[0]) == "https://ejemplo.com/"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "gopher://ejemplo.com/",
        "https://otro.com/",
        "https://ejemplo.com.otro.com/",
        "https://otro.com\\@ejemplo.com/",
        "https://u:clave@ejemplo.com/",
        "https://ejemplo.com:6379/",
        "https://ejemplo.com:99999/",
        "https://ejemplo.com/a\nhttps://otro.com/",
        "https://ejemplo.com/a\tb",
        "https://ejemplo.com/a\u2028b",
        "https://ejemplo.com/a b",
        "https://ejemplo.com/[1-9999]",
        "https://[",
        "-o/tmp/x",
    ],
)
def test_no_se_pide_una_url_que_no_es_del_sitio(url):
    s = sitio_falso([CARGA_BIEN])
    contestar(s)
    assert snapshot.tomar(s, [url]).paginas == []
    assert pedidas(s) == []


def test_se_admite_el_host_con_y_sin_www():
    s = sitio_falso([CARGA_BIEN])
    s.info["home"] = "https://www.ejemplo.com"
    contestar(s)
    urls = ["https://ejemplo.com/a", "http://WWW.ejemplo.com/b", "https://ejemplo.com:443/c"]
    assert len(snapshot.tomar(s, urls).paginas) == 3


# La foto


def test_tomar_lee_las_paginas_y_cada_foto_usa_otro_azar():
    s = sitio_falso([CARGA_BIEN])
    contestar(s, codigo="503", bytes_="12", noindex="yes", fallo="Briefly unavailable")
    primera = snapshot.tomar(s, ["https://ejemplo.com/a?x=1"])
    una = pedidas(s)
    assert primera == Foto(
        [Pagina("https://ejemplo.com/a?x=1", "503", 12, True, "Briefly unavailable", "local")], ""
    )
    snapshot.tomar(s, [p.url for p in primera.paginas])
    otra = pedidas(s)
    assert una != otra
    assert sin_azar(una[0]) == sin_azar(otra[0]) == "https://ejemplo.com/a?x=1"


def test_una_pagina_sin_linea_valida_cuenta_como_sin_respuesta():
    s = sitio_falso([CARGA_BIEN])

    def salida():
        buena, mala = pedidas(s)
        return (
            "ruido\n"
            + linea("https://ejemplo.com/inventada")
            + linea(buena)
            + linea(mala, codigo="<html>")
            + linea(mala, bytes_="muchos")
            + linea(mala, noindex="quizás")
            + linea(mala, via="otra")
            + linea(mala + "\tsobra")
        )

    s.remoto.reglas.insert(0, (FOTO, 0, salida))
    urls = ["https://ejemplo.com/a", "https://ejemplo.com/b"]
    assert snapshot.tomar(s, urls).paginas == [
        Pagina(urls[0], "200", 5000, False, "", "local"),
        Pagina(urls[1], "000", 0, False, ""),
    ]


def test_la_carga_va_con_plugins():
    s = sitio_falso([CARGA_BIEN])
    assert snapshot.tomar(s, []).carga == ""
    (orden,) = [o for o, _ in s.remoto.llamadas if CARGA in o]
    assert "--skip-plugins" not in orden


@pytest.mark.parametrize("codigo, salida", [(255, "WIE_CARGA_OK\nFatal error: x"), (0, "otra cosa")])
def test_no_carga_si_falla_o_no_contesta(codigo, salida):
    s = sitio_falso([(CARGA, codigo, salida)])
    carga = snapshot.tomar(s, []).carga
    assert carga.startswith(f"código {codigo}")


# Criterio 3


def test_sin_curl_solo_se_compara_la_carga(capsys):
    s = sitio_falso([(FOTO, 0, "WIE\tcurl\tno\n"), CARGA_BIEN])
    antes = snapshot.tomar(s)
    assert antes.paginas == []
    s.remoto.reglas = [(FOTO, 0, "WIE\tcurl\tno\n"), (CARGA, 255, "Fatal error: x")]
    despues = snapshot.tomar(s, [p.url for p in antes.paginas])
    assert despues.paginas == []
    (frase,) = snapshot.comparar(antes, despues)
    assert frase.startswith("WordPress ya no carga: código 255")
    salida = capsys.readouterr()
    assert "curl" in salida.err
    assert salida.out == ""  # no ensucia la salida de --json


def test_la_portada_en_espanol_con_error_critico_no_vale(monkeypatch):
    def curl(cmd, **kw):
        cuerpo = "Ha habido un error crítico en tu web\n200".encode()
        return subprocess.CompletedProcess(cmd, 0, cuerpo, b"")

    monkeypatch.setattr(im.subprocess, "run", curl)
    bien, notas = im._probar_web("ejemplo.com", "203.0.113.10")
    assert not bien
    assert "Ha habido un error crítico" in notas[0]


# La foto que no termina

URLS = ["https://ejemplo.com/a", "https://ejemplo.com/b"]


def cortar(s, *cortes):
    """Cada intento de foto se corta tras `n` líneas (código 255); `None`: termina."""
    intentos = []

    def run(script, *, entrada=None, **kwargs):
        if FOTO not in script:
            return falso(script, entrada=entrada, **kwargs)
        intentos.append(entrada)
        n = cortes[min(len(intentos), len(cortes)) - 1]
        lineas = [linea(u) for u in entrada.decode().splitlines()]
        return subprocess.CompletedProcess(
            [], 0 if n is None else 255, "".join(lineas[:n]), "" if n is None else "cortada\n"
        )

    falso, s.remoto.run = s.remoto.run, run
    return intentos


@pytest.mark.parametrize("n", [0, 1, 3])  # nada, a mitad y todo pero con error de SSH
def test_si_la_foto_de_antes_no_termina_no_se_sigue(n):
    s = sitio_falso([CARGA_BIEN])
    intentos = cortar(s, n)
    with pytest.raises(im._ImportarError, match="no pude terminar la foto"):
        snapshot.tomar(s)
    assert len(intentos) == 2


def test_una_url_sin_linea_tambien_es_una_foto_sin_terminar():
    s = sitio_falso([CARGA_BIEN])  # código 0, pero no contesta nada
    with pytest.raises(im._ImportarError, match="no pude terminar la foto"):
        snapshot.tomar(s)


@pytest.mark.parametrize("n, codigos", [(0, ["000", "000"]), (1, ["200", "000"])])
def test_si_la_foto_de_despues_no_termina_se_sigue(n, codigos):
    s = sitio_falso([CARGA_BIEN])
    intentos = cortar(s, n)
    despues = snapshot.tomar(s, URLS)
    assert [p.codigo for p in despues.paginas] == codigos
    assert len(intentos) == 2
    antes = foto(pagina("/a"), pagina("/b"))
    assert "/b responde 000 (antes 200)" in snapshot.comparar(antes, despues)


@pytest.mark.parametrize("urls", [None, URLS])
def test_la_foto_cortada_se_repite_una_vez(urls):
    s = sitio_falso([CARGA_BIEN])
    intentos = cortar(s, 1, None)
    paginas = snapshot.tomar(s, urls).paginas
    assert {p.codigo for p in paginas} == {"200"}
    assert len(intentos) == 2


def test_que_curl_responda_000_no_es_una_foto_sin_terminar():
    s = sitio_falso([CARGA_BIEN])
    contestar(s, codigo="000", bytes_="4", via="dns")
    assert [p.codigo for p in snapshot.tomar(s).paginas] == ["000"] * 3
    assert len([o for o, _ in s.remoto.llamadas if FOTO in o]) == 1


# Lo que ya no respondía bien


@pytest.mark.parametrize(
    "antes, despues",
    [
        (pagina(codigo="500"), pagina(codigo="500", error="Fatal error")),
        (pagina(codigo="404", bytes_=20000), pagina(codigo="200", bytes_=900)),
        (pagina(codigo="000", bytes_=4, via="dns"), pagina(codigo="200", error="Parse error")),
    ],
)
def test_de_una_pagina_que_no_respondia_bien_no_se_cuenta_nada(antes, despues):
    assert snapshot.comparar(foto(antes), foto(despues)) == []


def test_citar_un_error_no_impide_ver_que_ahora_falla():
    antes = foto(pagina(error="Fatal error"))
    despues = foto(pagina(codigo="500", error="Fatal error"))
    assert snapshot.comparar(antes, despues) == ["/ responde 500 (antes 200)"]


# Otro servidor contesta por DNS


def test_si_ya_solo_se_llega_por_dns_es_un_empeoramiento():
    despues = foto(pagina(via="dns", bytes_=10, error="Fatal error"))
    assert snapshot.comparar(foto(pagina()), despues) == ["/ ya no responde en este servidor"]


@pytest.mark.parametrize("antes, despues", [("dns", "dns"), ("dns", "local")])
def test_llegar_por_dns_como_antes_no_cuenta(antes, despues):
    assert snapshot.comparar(foto(pagina(via=antes)), foto(pagina(via=despues))) == []


# Todo redirige


def redirigir(s, destino, codigo="301"):
    """Lo pedido por http redirige a `destino`; por https contesta bien."""

    def salida():
        return "".join(
            linea(u, codigo=codigo, bytes_="5", destino=destino)
            if u.startswith("http://")
            else linea(u)
            for u in pedidas(s)
        )

    s.info["home"] = "http://ejemplo.com"
    s.remoto.reglas.insert(0, (FOTO, 0, salida))


def fotos(s):
    return [e.decode().splitlines() for o, e in s.remoto.llamadas if FOTO in o]


@pytest.mark.parametrize("host", ["ejemplo.com", "www.ejemplo.com"])
def test_si_la_portada_redirige_la_foto_se_repite_en_el_destino(host):
    s = sitio_falso([CARGA_BIEN])
    redirigir(s, f"https://{host}/?wie=1")
    antes = snapshot.tomar(s)
    assert [p.url for p in antes.paginas] == [
        f"https://{host}/",
        f"https://{host}/wp-login.php",
        f"https://{host}/index.php?rest_route=/",
    ]
    assert {p.codigo for p in antes.paginas} == {"200"}
    assert len(fotos(s)) == 2
    snapshot.tomar(s, [p.url for p in antes.paginas])
    assert [sin_azar(u) for u in fotos(s)[-1]] == [p.url for p in antes.paginas]


@pytest.mark.parametrize(
    "destino",
    [
        "",
        "https://otro.com/",
        "ftp://ejemplo.com/",
        "https://u:clave@ejemplo.com/",
        "https://ejemplo.com:6379/",
        "https://ejemplo.com/a b",
        "http://ejemplo.com/es/",  # mismo esquema y host: repetir no cambiaría nada
    ],
)
def test_un_destino_que_no_vale_no_mueve_la_foto(destino):
    s = sitio_falso([CARGA_BIEN])
    redirigir(s, destino)
    antes = snapshot.tomar(s)
    assert {p.url.split("/")[2] for p in antes.paginas} == {"ejemplo.com"}
    assert {p.codigo for p in antes.paginas} == {"301"}
    assert all(len(f) == 1 for f in fotos(s)[1:])  # como mucho, seguir la portada


def test_la_foto_de_despues_no_sigue_redirecciones():
    s = sitio_falso([CARGA_BIEN])
    redirigir(s, "https://ejemplo.com/")
    (pagina_,) = snapshot.tomar(s, ["http://ejemplo.com/"]).paginas
    assert pagina_.codigo == "301"
    assert len(fotos(s)) == 1


# Del destino solo se toma lo que allí se ve y antes no


def responder(s, home, campos):
    """Cada URL pedida contesta con lo que diga `campos(url)`."""

    def salida():
        return "".join(linea(u, **campos(u)) for u in pedidas(s))

    s.info["home"] = home
    s.remoto.reglas.insert(0, (FOTO, 0, salida))


@pytest.mark.parametrize(
    "destino",
    ["http://ejemplo.com/inicio/", "https://www.ejemplo.com/"],  # y de allí, de vuelta
)
def test_un_destino_que_solo_redirige_no_sustituye_lo_que_se_veia(destino):
    s = sitio_falso([CARGA_BIEN])

    def campos(url):
        if url.startswith("https://ejemplo.com/?"):
            return {"codigo": "302", "destino": destino}
        if url.startswith(destino.split("//")[0] + "//" + destino.split("/")[2]):
            return {"codigo": "301", "bytes_": "5", "destino": "https://ejemplo.com/"}
        return {}

    responder(s, "https://ejemplo.com", campos)
    antes = snapshot.tomar(s)
    assert len(fotos(s)[1]) == 3  # se ha repetido en el destino
    assert [(p.url, p.codigo) for p in antes.paginas] == [
        ("https://ejemplo.com/", "302"),
        ("https://ejemplo.com/wp-login.php", "200"),
        ("https://ejemplo.com/index.php?rest_route=/", "200"),
    ]
    s.remoto.reglas.pop(0)
    contestar(s, codigo="500")
    despues = snapshot.tomar(s, [p.url for p in antes.paginas])
    assert "/wp-login.php responde 500 (antes 200)" in snapshot.comparar(antes, despues)


def test_dos_paginas_que_solo_se_distinguen_en_la_consulta_no_se_confunden():
    s = sitio_falso(
        [("post list", 0, "http://ejemplo.com/?p=1\nhttp://ejemplo.com/?p=2\n"), CARGA_BIEN]
    )

    def campos(url):
        base = sin_azar(url)
        if base.startswith("http://"):
            codigo = "302" if base.endswith("?p=2") else "301"
            destino = base.replace("http://", "https://")
            return {"codigo": codigo, "bytes_": "5", "destino": destino}
        return {"codigo": {"?p=1": "200", "?p=2": "203"}.get(base[-4:], "200")}

    responder(s, "http://ejemplo.com", campos)
    paginas = snapshot.tomar(s).paginas
    assert [(p.url, p.codigo) for p in paginas if "p=" in p.url] == [
        ("https://ejemplo.com/?p=1", "200"),
        ("https://ejemplo.com/?p=2", "203"),
    ]


def test_lo_que_aqui_daba_200_no_se_cambia_por_lo_que_llega_por_dns():
    s = sitio_falso([CARGA_BIEN])

    def campos(url):
        if url.startswith("https://"):
            return {"via": "dns"}
        if url.startswith("http://ejemplo.com/?"):
            return {"codigo": "302", "destino": "https://ejemplo.com/"}
        return {}

    responder(s, "http://ejemplo.com", campos)
    paginas = snapshot.tomar(s).paginas
    assert [(p.url.split(":")[0], p.codigo, p.via) for p in paginas] == [
        ("http", "302", "local"),  # contestaba este servidor: no se cambia por otro
        ("http", "200", "local"),
        ("http", "200", "local"),
    ]


def test_un_200_de_otro_servidor_no_sustituye_lo_que_contestaba_este():
    s = sitio_falso([CARGA_BIEN])

    def campos(url):
        if url.startswith("https://"):
            return {"via": "dns"}  # aquí no hay 443: contesta otro
        return {"codigo": "301", "destino": "https://ejemplo.com/"}

    responder(s, "http://ejemplo.com", campos)
    antes = snapshot.tomar(s)

    # Este servidor cae: todo llega ya por DNS.
    s.remoto.reglas.pop(0)
    contestar(s, via="dns")
    despues = snapshot.tomar(s, [p.url for p in antes.paginas])
    assert "/ ya no responde en este servidor" in snapshot.comparar(antes, despues)


# La portada redirige: se sigue hasta algo que se vea


def redirige(destino, codigo="302"):
    return {"codigo": codigo, "bytes_": "5", "destino": destino}


def rutas(paginas):
    return [p.url.replace("ejemplo.com", "e") for p in paginas]


def comprobar_es(s, antes, capsys):
    """La foto de antes trae `/es/`; si luego falla, `comparar` lo ve."""
    assert rutas(antes.paginas)[-1] == "https://e/es/"
    assert antes.paginas[-1].codigo == "200"
    assert "portada" not in capsys.readouterr().err
    s.remoto.reglas.pop(0)
    responder(s, s.info["home"], lambda u: {"codigo": "500"} if "/es/" in u else {})
    despues = snapshot.tomar(s, [p.url for p in antes.paginas])
    assert rutas(antes.paginas) == rutas(despues.paginas)
    assert "/es/ responde 500 (antes 200)" in snapshot.comparar(antes, despues)


def test_se_sigue_la_portada_que_redirige_en_el_mismo_sitio(capsys):
    s = sitio_falso([CARGA_BIEN])

    def campos(url):
        if url.startswith("https://ejemplo.com/?"):
            return redirige("https://ejemplo.com/es/")
        return {}

    responder(s, "https://ejemplo.com", campos)
    antes = snapshot.tomar(s)
    assert len(antes.paginas) == 4  # la portada no se quita
    comprobar_es(s, antes, capsys)


def test_se_usa_el_destino_que_dio_la_segunda_peticion(capsys):
    s = sitio_falso([CARGA_BIEN])

    def campos(url):
        if url.startswith("http://ejemplo.com/?"):
            return redirige("https://ejemplo.com/", "301")
        if url.startswith("https://ejemplo.com/?"):
            return redirige("https://ejemplo.com/es/")
        return {}

    responder(s, "http://ejemplo.com", campos)
    antes = snapshot.tomar(s)
    assert [len(f) for f in fotos(s)] == [3, 3, 1]  # `https://…/` no se pide otra vez
    comprobar_es(s, antes, capsys)


def test_lo_que_solo_se_ve_por_dns_no_se_anade_y_se_avisa(capsys):
    s = sitio_falso([("post list", 0, "http://ejemplo.com/uno/\n"), CARGA_BIEN])

    def campos(url):
        if url.startswith("https://"):
            return {"via": "dns"}
        if "wp-login" in url or "rest_route" in url:
            return {}
        return redirige(url.replace("http://", "https://"), "301")

    responder(s, "http://ejemplo.com", campos)
    antes = snapshot.tomar(s)
    assert [(p.codigo, p.via) for p in antes.paginas] == [
        ("301", "local"),
        ("200", "local"),
        ("200", "local"),
        ("301", "local"),
    ]
    assert "la portada no se veía" in capsys.readouterr().err
    despues = snapshot.tomar(s, [p.url for p in antes.paginas])
    assert snapshot.comparar(antes, despues) == []  # por eso hay que avisar


@pytest.mark.parametrize(
    "saltos, pedidos",
    [
        (["/a", "/b", "/a"], 2),  # bucle
        (["/a", "/"], 1),  # vuelta a la portada
        (["/a", "/b", "/c", "/d"], 3),  # como mucho tres saltos
        (["https://otro.com/"], 0),
        (["/a", "https://otro.com/"], 1),
    ],
)
def test_las_redirecciones_se_siguen_con_limite_y_sin_salir_del_sitio(saltos, pedidos, capsys):
    s = sitio_falso([CARGA_BIEN])
    urls = [x if "//" in x else f"https://ejemplo.com{x}" for x in ["/", *saltos]]
    destinos = dict(zip(urls, urls[1:]))

    def campos(url):
        limpia = url.split("?wie=")[0]
        return redirige(destinos[limpia]) if limpia in destinos else {}

    responder(s, "https://ejemplo.com", campos)
    antes = snapshot.tomar(s)
    siguientes = [sin_azar(u) for foto_ in fotos(s)[1:] for u in foto_]
    assert siguientes == urls[1 : pedidos + 1]
    assert len(antes.paginas) == 3
    assert "la portada no se veía" in capsys.readouterr().err


def test_dos_urls_largas_no_se_confunden():
    a, b = ("/" + "x" * 400 + final for final in ("a/", "b/"))
    s = sitio_falso(
        [("post list", 0, f"http://ejemplo.com{a}\nhttp://ejemplo.com{b}\n"), CARGA_BIEN]
    )

    def campos(url):
        if url.startswith("http://"):
            return redirige(url.replace("http://", "https://"), "301")
        return {"codigo": "404"} if "b/?" in url else {}

    responder(s, "http://ejemplo.com", campos)
    paginas = snapshot.tomar(s).paginas
    assert [(p.url, p.codigo) for p in paginas[3:]] == [
        (f"https://ejemplo.com{a}", "200"),
        (f"http://ejemplo.com{b}", "301"),
    ]


# La web no se ve


@pytest.mark.parametrize(
    "codigo, destino",
    [
        ("503", ""),
        ("301", ""),  # redirige y no se sabe adónde
        ("301", "https://ejemplo.com/"),  # http → https → www: todo sigue en 301
    ],
)
def test_si_antes_la_portada_no_se_veia_se_avisa(codigo, destino, capsys):
    s = sitio_falso([CARGA_BIEN])

    def campos(url):
        if url.startswith("https://"):
            return {"codigo": "301", "destino": "https://www.ejemplo.com/"}
        return {"codigo": codigo, "destino": destino}

    responder(s, "http://ejemplo.com", campos)
    antes = snapshot.tomar(s)  # no es un error: `rescue` trabaja con sitios caídos
    assert {(p.url.split(":")[0], p.codigo) for p in antes.paginas} == {("http", codigo)}
    salida = capsys.readouterr()
    assert "la portada no se veía" in salida.err
    assert "no podré comprobar" in salida.err
    assert salida.out == ""  # no ensucia la salida de --json
    snapshot.tomar(s, [p.url for p in antes.paginas])
    assert capsys.readouterr().err == ""  # solo en la de antes


# Páginas que faltan después


def test_una_pagina_que_falta_despues_ya_no_responde():
    antes = foto(pagina("/a"), pagina("/b"), pagina("/c", "500"))
    assert snapshot.comparar(antes, foto(pagina("/a"))) == ["/b ya no responde"]


def test_si_curl_desaparece_no_se_da_por_bueno():
    s = sitio_falso([CARGA_BIEN])
    contestar(s)
    antes = snapshot.tomar(s)
    s.remoto.reglas = [(FOTO, 0, "WIE\tcurl\tno\n"), CARGA_BIEN]
    despues = snapshot.tomar(s, [p.url for p in antes.paginas])
    (frase,) = snapshot.comparar(antes, despues)
    assert frase.startswith("No puedo comprobar las páginas")
    assert "curl" in frase


# El script, de verdad

con_sh = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("curl"), reason="hacen falta sh y curl"
)

LARGA = b"<html>" + b"x" * 5000 + b"</html>"
RESPUESTAS = {
    "/bien": (200, LARGA),
    "/error": (500, b"roto"),
    "/mueve": (302, b""),
    "/fatal": (200, LARGA + b"<b>Fatal error</b>: x\nParse error"),
    "/critico": (200, "Ha habido un error crítico".encode()),
    "/vacia": (200, b"ok"),
    "/oculta": (200, b"<meta name='robots' content='noindex, nofollow' />"),
    "/falsa": (200, b"x\nWIE\turl\t200\t9\tno\t\thttp://127.0.0.1/\nWIE\tcurl\tno"),
}


@pytest.fixture
def web():
    """Servidor local: `web.cambios` sustituye respuestas; `None` es no contestar."""

    class Manejador(BaseHTTPRequestHandler):
        def do_GET(self):
            servidor.pedidas.append(self.path)
            host = self.headers.get("Host", "")
            if servidor.a_www and not host.startswith("www."):
                self.send_response(301)
                self.send_header("Location", f"http://www.{host}{self.path}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            ruta = self.path.partition("?")[0]
            respuesta = servidor.cambios.get(ruta, RESPUESTAS.get(ruta, (200, LARGA)))
            if respuesta is None:
                self.close_connection = True
                return
            codigo, cuerpo = respuesta
            self.send_response(codigo)
            if codigo == 302:
                self.send_header("Location", "/destino")
            self.send_header("Content-Length", str(len(cuerpo)))
            self.end_headers()
            self.wfile.write(cuerpo)

        def log_message(self, *args):
            pass

    servidor = ThreadingHTTPServer(("127.0.0.1", 0), Manejador)
    servidor.pedidas, servidor.cambios, servidor.a_www = [], {}, False
    hilo = threading.Thread(target=servidor.serve_forever, args=(0.02,), daemon=True)
    hilo.start()
    yield servidor
    servidor.shutdown()
    servidor.server_close()


def sitio_local(monkeypatch, tmp_path, web, host="127.0.0.1", path=None):
    """Un sitio cuyo script de la foto se ejecuta aquí con `sh`."""
    s = sitio_falso([CARGA_BIEN])
    s.info["home"] = f"http://{host}:{web.server_port}"
    falso = s.remoto.run

    def run(script, *, entrada=None, **kwargs):
        if FOTO not in script:
            return falso(script, entrada=entrada, **kwargs)
        r = subprocess.run(
            ["/bin/sh", "-c", s.remoto.cabecera() + script],
            input=entrada,
            capture_output=True,
            timeout=60,
            env={
                "PATH": os.environ["PATH"] if path is None else path,
                "HOME": str(tmp_path),
                "LANG": "en_US.UTF-8",  # como en un servidor: los grep no deben notarlo
            },
        )
        return subprocess.CompletedProcess(
            [], r.returncode, r.stdout.decode(), r.stderr.decode()
        )

    monkeypatch.setattr(s.remoto, "run", run)
    return s


@con_sh
def test_el_script_lee_cada_caso(monkeypatch, tmp_path, web):
    s = sitio_local(monkeypatch, tmp_path, web)
    web.cambios["/muda"] = None
    rutas = [*RESPUESTAS, "/muda"]
    base = s.info["home"]
    paginas = snapshot.tomar(s, [base + r for r in rutas]).paginas
    leidas = {p.url.removeprefix(base): p for p in paginas}
    assert list(leidas) == rutas
    assert {r: p.codigo for r, p in leidas.items()} == {
        "/bien": "200", "/error": "500", "/mueve": "302", "/fatal": "200", "/critico": "200",
        "/vacia": "200", "/oculta": "200", "/falsa": "200", "/muda": "000",
    }
    assert {r: p.error for r, p in leidas.items() if p.error} == {
        "/fatal": "Fatal error",
        "/critico": "Ha habido un error cr",
    }
    assert [r for r, p in leidas.items() if p.noindex] == ["/oculta"]
    assert leidas["/bien"].bytes > 5000
    assert leidas["/vacia"].bytes < 100
    assert not any(r.startswith("/destino") for r in web.pedidas)  # no sigue la redirección


@con_sh
def test_el_script_compara_antes_y_despues_por_127_0_0_1(monkeypatch, tmp_path, web):
    # `.invalid` no resuelve: solo llega si vale el `--resolve` a 127.0.0.1.
    s = sitio_local(monkeypatch, tmp_path, web, host="web.invalid")
    antes = snapshot.tomar(s)
    assert [p.codigo for p in antes.paginas] == ["200", "200", "200"]
    assert any(r.startswith("/index.php?rest_route=/&wie=") for r in web.pedidas)
    web.cambios["/"] = (500, b"roto")
    web.cambios["/wp-login.php"] = (200, LARGA + b"Parse error")
    despues = snapshot.tomar(s, [p.url for p in antes.paginas])
    assert snapshot.comparar(antes, despues) == [
        "/ responde 500 (antes 200)",
        "/ ha quedado casi vacía",
        '/wp-login.php muestra "Parse error"',
    ]


@con_sh
def test_el_script_sin_curl(monkeypatch, tmp_path, web):
    s = sitio_local(monkeypatch, tmp_path, web, path=str(tmp_path / "vacio"))
    assert snapshot.tomar(s) == Foto([], "")
    assert web.pedidas == []


@con_sh
def test_el_script_ve_los_textos_en_una_pagina_que_no_es_utf8(monkeypatch, tmp_path, web):
    s = sitio_local(monkeypatch, tmp_path, web)
    web.cambios["/latin"] = (200, b'<meta name="robots" content="\xf1, noindex">\n\xf3 Parse error')
    (leida,) = snapshot.tomar(s, [s.info["home"] + "/latin"]).paginas
    assert (leida.noindex, leida.error) == (True, "Parse error")


@con_sh
def test_el_script_dice_por_que_via_ha_respondido(monkeypatch, tmp_path, web):
    s = sitio_local(monkeypatch, tmp_path, web)
    antes = snapshot.tomar(s)
    assert {p.via for p in antes.paginas} == {"local"}

    # Un `curl` que no llega a 127.0.0.1 con `--resolve`, como con nginx caído.
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "curl").write_text(
        "#!/bin/sh\n"
        'for a in "$@"; do [ "$a" = --resolve ] && { printf \'\\n\\n000\'; exit 7; }; done\n'
        f'exec {shutil.which("curl")} "$@"\n'
    )
    (bin_ / "curl").chmod(0o755)
    s = sitio_local(monkeypatch, tmp_path, web, path=f"{bin_}:{os.environ['PATH']}")
    despues = snapshot.tomar(s, [p.url for p in antes.paginas])
    assert {(p.codigo, p.via) for p in despues.paginas} == {("200", "dns")}
    assert snapshot.comparar(antes, despues) == [
        f"{ruta} ya no responde en este servidor"
        for ruta in ("/", "/wp-login.php", "/index.php?rest_route=/")
    ]


@con_sh
def test_el_script_sigue_a_la_portada_que_redirige(monkeypatch, tmp_path, web):
    s = sitio_local(monkeypatch, tmp_path, web, host="web.invalid")
    web.a_www = True
    antes = snapshot.tomar(s)
    assert [p.codigo for p in antes.paginas] == ["200", "200", "200"]
    assert {p.url.split("/")[2] for p in antes.paginas} == {f"www.web.invalid:{web.server_port}"}
    web.cambios["/wp-login.php"] = (500, b"roto")
    despues = snapshot.tomar(s, [p.url for p in antes.paginas])
    assert "/wp-login.php responde 500 (antes 200)" in snapshot.comparar(antes, despues)


@con_sh
def test_el_script_sigue_la_redireccion_de_la_portada(monkeypatch, tmp_path, web, capsys):
    s = sitio_local(monkeypatch, tmp_path, web, host="web.invalid")
    web.cambios["/"] = (302, b"")  # a /destino, como un sitio multidioma a /es/
    antes = snapshot.tomar(s)
    assert [p.codigo for p in antes.paginas] == ["302", "200", "200", "200"]
    assert antes.paginas[-1].url == f"{s.info['home']}/destino"
    assert "portada" not in capsys.readouterr().err
    web.cambios["/destino"] = (500, b"roto")
    despues = snapshot.tomar(s, [p.url for p in antes.paginas])
    assert snapshot.comparar(antes, despues) == [
        "/destino responde 500 (antes 200)",
        "/destino ha quedado casi vacía",
    ]


# Límite por orden: un plugin en bucle no puede dejar la foto esperando


def _raise(*args, **kwargs):
    raise im._ImportarError("el VPS tardó demasiado en responder.")


def apuntar_limites(s):
    """Cada orden con el `timeout` local con el que se ha pedido."""
    limites, falso = [], s.remoto.run

    def run(script, *, entrada=None, timeout=None, **kwargs):
        limites.append((script, timeout))
        return falso(script, entrada=entrada, timeout=timeout, **kwargs)

    s.remoto.run = run
    return limites


@pytest.mark.parametrize("paginas, segundos", [(1, 75), (2, 135), (20, 300)])
def test_la_de_curl_tiene_un_limite_segun_las_paginas_y_con_tope(paginas, segundos):
    s = sitio_falso([CARGA_BIEN])
    contestar(s)
    limites = apuntar_limites(s)
    snapshot.tomar(s, [f"https://ejemplo.com/{i}" for i in range(paginas)])
    [(script, local)] = [x for x in limites if FOTO in x[0]]
    assert f"timeout -k 5 {segundos} sh -c" in script and "command -v timeout" in script
    assert local > segundos  # antes corta el del servidor, que no deja el proceso vivo


def test_las_de_wp_cli_tienen_60_segundos():
    s = sitio_falso([CARGA_BIEN])
    contestar(s)
    limites = apuntar_limites(s)
    snapshot.tomar(s)
    de_wp = [x for x in limites if FOTO not in x[0]]
    assert len(de_wp) == 3  # post list, WooCommerce y la carga
    for script, local in de_wp:
        assert 'wpx() { timeout -k 5 60 "$WPBIN"' in script and "command -v timeout" in script
        assert 60 < local <= 90


def agotar(s, patron, como):
    """La orden con `patron` se agota: en el servidor (código de `timeout`) o aquí."""
    s.remoto.reglas.insert(0, (patron, 124, "") if como == "servidor" else (patron, 0, _raise))


def veces(s, patron):
    return len([script for script, _ in s.remoto.llamadas if patron in script])


@pytest.mark.parametrize("como", ["servidor", "local"])
@pytest.mark.parametrize("patron", ["post list", WOO, FOTO])
def test_la_foto_de_antes_agotada_es_un_error_sin_repetir(patron, como):
    s = sitio_falso([CARGA_BIEN])
    contestar(s)
    agotar(s, patron, como)
    with pytest.raises(im._ImportarError, match="no pude terminar la foto"):
        snapshot.tomar(s)
    assert veces(s, patron) == 1  # repetir sería esperar otra vez


@pytest.mark.parametrize("como", ["servidor", "local"])
def test_la_foto_de_despues_agotada_no_lanza(como):
    s = sitio_falso([CARGA_BIEN])
    agotar(s, FOTO, como)
    despues = snapshot.tomar(s, URLS)
    assert [p.codigo for p in despues.paginas] == ["000", "000"]
    assert veces(s, FOTO) == 1


@pytest.mark.parametrize("como", ["servidor", "local"])
@pytest.mark.parametrize("urls", [None, URLS])
def test_la_carga_agotada_es_un_motivo_de_fallo(urls, como):
    s = sitio_falso([])
    contestar(s)
    agotar(s, CARGA, como)
    assert "tardó" in snapshot.tomar(s, urls).carga


def test_solo_la_foto_de_antes_dice_que_esta_mirando(capsys):
    s = sitio_falso([CARGA_BIEN])
    contestar(s)
    antes = snapshot.tomar(s)
    salida = capsys.readouterr()
    assert "Mirando cómo está la web…" in salida.err and salida.out == ""
    snapshot.tomar(s, [p.url for p in antes.paginas])
    assert capsys.readouterr().err == ""


# La portada después de un cambio


@pytest.mark.parametrize("despues, motivo", [
    (foto(pagina()), ""),
    (foto(pagina(codigo="500")), "/ responde 500"),
    (foto(pagina(codigo="301")), "/ responde 301"),
    (foto(pagina(error="Fatal error")), '/ muestra "Fatal error"'),
    (foto(pagina(bytes_=5)), "vacía"),
    (foto(pagina(via="dns")), "DNS"),
    (foto(pagina("/otra")), "no ha contestado"),
    (foto(), "no se han podido mirar"),
])
def test_como_se_ve_la_portada_despues(despues, motivo):
    visto = snapshot.mal_portada(foto(pagina()), despues)
    assert (motivo in visto) if motivo else visto == ""


def test_la_portada_que_redirige_se_mira_donde_se_veia():
    s = sitio_falso([CARGA_BIEN])

    def campos(url):
        if url.startswith("https://ejemplo.com/?"):
            return redirige("https://ejemplo.com/es/")
        return {}

    responder(s, "https://ejemplo.com", campos)
    antes = snapshot.tomar(s)
    assert antes.portada == "https://ejemplo.com/es/"
    urls = [p.url for p in antes.paginas]
    assert snapshot.mal_portada(antes, snapshot.tomar(s, urls)) == ""


@con_sh
def test_el_script_de_la_foto_funciona_bajo_timeout(tmp_path, monkeypatch):
    """Con un `timeout` de mentira: las URL llegan por stdin al `sh` de dentro."""
    falso = tmp_path / "timeout"
    registro = tmp_path / "limite"
    falso.write_text(f'#!/bin/sh\necho "$1 $2 $3" > "{registro}"\nshift 3\nexec "$@"\n')
    falso.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    r = subprocess.run(
        ["sh", "-c", snapshot._con_limite(snapshot._FOTO_SCRIPT, 75)],
        input=b"http://127.0.0.1:1/a\n", capture_output=True, check=True,
    )
    assert registro.read_text() == "-k 5 75\n"
    assert r.stdout.startswith(b"WIE\turl\t000\t") and b"http://127.0.0.1:1/a\n" in r.stdout


@pytest.mark.parametrize("patron", ["post list", WOO, CARGA])
def test_el_137_nombra_el_tiempo_y_la_memoria(patron):
    # También es el código de WP-CLI cuando el servidor lo mata por falta de memoria.
    s = sitio_falso([(patron, 137, ""), CARGA_BIEN])
    contestar(s)
    if patron == CARGA:
        motivo = snapshot.tomar(s, URLS).carga
    else:
        with pytest.raises(im._ImportarError) as error:
            snapshot.tomar(s)
        motivo = str(error.value)
    assert "tardó más de 60 s" in motivo and "falta de memoria" in motivo


def test_el_124_es_solo_por_tiempo():
    s = sitio_falso([(CARGA, 124, "")])
    contestar(s)
    motivo = snapshot.tomar(s, URLS).carga
    assert "tardó más de 60 s" in motivo and "memoria" not in motivo


def test_el_aviso_de_portada_no_dice_cuando_se_ha_mirado(capsys):
    # `wie undo` también la mira después de restaurar.
    s = sitio_falso([CARGA_BIEN])
    contestar(s, codigo="500")
    snapshot.tomar(s)
    aviso = capsys.readouterr().err
    assert "la portada no se veía" in aviso and "antes de cambiar nada" not in aviso
