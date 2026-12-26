"""`wie check`: nada se conecta a un servidor."""

import json
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from falsos import RemotoFalso, sitio_falso  # antes que wie.check
from test_session import _INFO, _reglas as _reglas_de_abrir, _simular_ssh
import wie.check as check
import wie.importar as im
import wie.inspectors as inspectors
import wie.session as session
import wie.sites as sites
from wie.cli import app
from wie.finding import Hallazgo
from wie.inspectors import web
from wie.session import WieError

runner = CliRunner()
_HOY = date(2026, 12, 25)


def _hallazgo(riesgo="alto", recurso="cosa", evidencia="está mal", orden=""):
    return Hallazgo(recurso, "prueba", evidencia, "confirmado", riesgo, "Arréglalo.", orden)


def _inspector(nombre, *hallazgos, datos=None, lanza=None, vistos=None, **extra):
    def recoger(s):
        if vistos is not None:
            vistos.append(nombre)
        if lanza is not None:
            raise lanza
        return datos or {}

    return SimpleNamespace(
        NOMBRE=nombre, recoger=recoger, interpretar=lambda d, hoy: list(hallazgos), **extra
    )


def _check(monkeypatch, lista, *args, reglas=()):
    if lista is not None:
        monkeypatch.setattr(inspectors, "INSPECTORES", lista)
    remoto, cerradas = _simular_ssh(monkeypatch, [*reglas, *_reglas_de_abrir()])
    r = runner.invoke(app, ["check", "u@vps", "ejemplo.com", *args])
    return r, remoto, cerradas


# Criterio 1: un inspector que falla no detiene a los demás


@pytest.mark.parametrize(
    "error, motivo",
    [(WieError("el VPS tardó demasiado"), "el VPS tardó demasiado"), (KeyError("x"), "KeyError")],
)
def test_un_inspector_que_falla_no_detiene_a_los_demas(monkeypatch, error, motivo):
    vistos = []
    lista = [
        _inspector("roto", lanza=error, vistos=vistos),
        _inspector("bueno", _hallazgo("bajo"), datos={"n": 1}, vistos=vistos),
    ]
    r, _, cerradas = _check(monkeypatch, lista, "--json")
    assert r.exit_code == 0, r.output
    assert vistos == ["roto", "bueno"] and cerradas == ["u@vps"]
    salida = json.loads(r.stdout)
    assert salida["datos"] == {"bueno": {"n": 1}}
    bajo, info = salida["hallazgos"]
    assert bajo["riesgo"] == "bajo"
    assert (info["riesgo"], info["recurso"], info["confianza"]) == ("info", "roto", "desconocido")
    assert "no se pudo revisar" in info["evidencia"] and motivo in info["evidencia"]


def test_un_inspector_que_falla_al_interpretar_tambien(monkeypatch):
    def interpretar(datos, hoy):
        raise ValueError("secreto del sitio")

    roto = _inspector("roto")
    roto.interpretar = interpretar
    r, _, _ = _check(monkeypatch, [roto, _inspector("bueno", _hallazgo("bajo"))])
    assert r.exit_code == 0, r.output
    assert "no se pudo revisar" in r.stdout and "está mal" in r.stdout
    assert "secreto" not in r.output


# Criterio 2: `--only` con un nombre que no existe


@pytest.mark.parametrize("only", ["nada", "uno,nada", ""])
def test_only_desconocido_dice_los_validos_y_no_conecta(monkeypatch, only):
    lista = [_inspector("uno"), _inspector("dos")]
    r, remoto, _ = _check(monkeypatch, lista, "--only", only)
    assert r.exit_code == 1, r.output
    assert "uno, dos" in r.stderr
    assert remoto.llamadas == []


def test_only_desconocido_en_json(monkeypatch):
    r, remoto, _ = _check(monkeypatch, [_inspector("uno")], "--only", "nada", "--json")
    assert r.exit_code == 1, r.output
    salida = json.loads(r.stdout)
    assert salida["command"] == "check" and "nada" in salida["error"] and "uno" in salida["error"]
    assert remoto.llamadas == []


def test_only_ejecuta_solo_los_pedidos_en_el_orden_de_la_lista(monkeypatch):
    vistos = []
    lista = [_inspector(n, vistos=vistos) for n in ("uno", "dos", "tres")]
    r, _, _ = _check(monkeypatch, lista, "--only", "tres, Uno")
    assert r.exit_code == 0, r.output
    assert vistos == ["uno", "tres"]


# Criterio 3: código de salida


@pytest.mark.parametrize("args", [(), ("--json",)])
@pytest.mark.parametrize("riesgo, codigo", [("alto", 2), ("medio", 2), ("bajo", 0), ("info", 0)])
def test_el_codigo_sale_del_riesgo(monkeypatch, args, riesgo, codigo):
    r, _, _ = _check(monkeypatch, [_inspector("uno", _hallazgo(riesgo))], *args)
    assert r.exit_code == codigo, r.output


# Salida


def test_la_salida_va_de_mas_a_menos_riesgo_con_orden_y_total(monkeypatch):
    lista = [_inspector(
        "uno",
        _hallazgo("bajo", "metadatos", "1.800 huérfanos"),
        _hallazgo("alto", "plugin x", "fallo conocido", orden="wie update ejemplo.com --only x"),
        _hallazgo("alto", "plugin y", "otro"),
    )]
    r, _, _ = _check(monkeypatch, lista)
    lineas = r.stdout[r.stdout.index("●"):].splitlines()
    assert lineas[:2] == [
        "● ALTO   plugin x: fallo conocido",
        "         → wie update ejemplo.com --only x",
    ]
    assert lineas[3] == "         → Arréglalo."
    assert lineas[4] == "● BAJO   metadatos: 1.800 huérfanos"
    assert lineas[-1] == "2 altos, 1 bajo."


def test_sin_hallazgos(monkeypatch):
    r, _, _ = _check(monkeypatch, [_inspector("uno")])
    assert r.exit_code == 0 and "Sin hallazgos." in r.stdout


def test_el_json_tiene_su_forma_y_va_limpio(monkeypatch):
    sucio = "a\x1b[31mb"
    lista = [_inspector(
        "uno", _hallazgo("bajo", sucio, sucio), datos={sucio: [sucio, {"n": 3, "v": None}]}
    )]
    r, _, _ = _check(monkeypatch, lista, "--json")
    salida = json.loads(r.stdout)
    assert list(salida) == ["command", "sitio", "fecha", "datos", "hallazgos"]
    assert (salida["command"], salida["sitio"]) == ("check", "ejemplo.com")
    assert date.fromisoformat(salida["fecha"])
    assert salida["datos"] == {"uno": {"ab": ["ab", {"n": 3, "v": None}]}}
    (h,) = salida["hallazgos"]
    assert h["recurso"] == h["evidencia"] == "ab"
    assert set(h) == {
        "recurso", "tipo", "evidencia", "confianza", "riesgo", "recomendacion", "orden"
    }


# WordPress no carga


_SIN_PLUGINS = "WIE_CARGA_OK\";' --skip-plugins --skip-themes"


@pytest.mark.parametrize("respuesta", [(255, "PHP Fatal error: clave-secreta"), (124, "")])
def test_sin_wordpress_se_saltan_los_que_lo_necesitan(monkeypatch, respuesta):
    vistos = []
    lista = [
        _inspector("uno", vistos=vistos, NECESITA_WORDPRESS=True),
        _inspector("dos", vistos=vistos),
        _inspector("tres", vistos=vistos, NECESITA_WORDPRESS=True),
    ]
    r, remoto, _ = _check(monkeypatch, lista, "--json", reglas=[(_SIN_PLUGINS, *respuesta)])
    assert r.exit_code == 2, r.output
    assert vistos == ["dos"]
    assert sum("WIE_CARGA_OK" in script for script, _ in remoto.llamadas) == 1
    (h,) = json.loads(r.stdout)["hallazgos"]
    assert h["riesgo"] == "alto" and h["orden"] == "wie rescue ejemplo.com"
    assert "clave-secreta" not in r.output


def test_con_wordpress_se_ejecutan(monkeypatch):
    vistos = []
    lista = [_inspector("uno", vistos=vistos, NECESITA_WORDPRESS=True)]
    r, _, _ = _check(monkeypatch, lista, reglas=[(_SIN_PLUGINS, 0, "WIE_CARGA_OK")])
    assert r.exit_code == 0, r.output
    assert vistos == ["uno"]


# Inspector web


def _datos(*paginas, carga=True, segundos=0.3, vista=True, completa=True):
    return {
        "sitio": "ejemplo.com", "carga": carga, "segundos": segundos, "portada_vista": vista,
        "completa": completa, "paginas": list(paginas),
    }


def _pagina(ruta="/", codigo="200", bytes_=5000, error=""):
    return {
        "url": f"https://ejemplo.com{ruta}", "codigo": codigo, "bytes": bytes_,
        "error": error, "via": "local",
    }


@pytest.mark.parametrize(
    "pagina, evidencia",
    [
        (_pagina("/a", "500"), "responde 500"),
        (_pagina("/a", "000", 0), "no responde"),
        (_pagina("/a", "404"), "responde 404"),
        (_pagina("/wp-login.php", "500"), "responde 500"),
        (_pagina("/a", error="Fatal error"), 'muestra "Fatal error"'),
        (_pagina("/a", bytes_=0), "responde 200 pero está vacía"),
    ],
)
def test_web_una_pagina_con_error_es_alta(pagina, evidencia):
    (h,) = web.interpretar(_datos(pagina), _HOY)
    assert h.riesgo == "alto" and h.orden == "wie rescue ejemplo.com"
    assert h.evidencia == evidencia and h.recurso.startswith("página /")


@pytest.mark.parametrize(
    "pagina",
    [
        _pagina(),
        _pagina(codigo="301", bytes_=0),
        _pagina("/index.php?rest_route=/", "401"),  # cerrada a propósito
        _pagina("/wp-login.php", "403"),
        _pagina("/wp-login.php", "404"),
    ],
)
def test_web_lo_que_no_es_un_error(pagina):
    assert web.interpretar(_datos(pagina), _HOY) == []


@pytest.mark.parametrize("segundos, avisa", [(2.0, False), (2.01, True), (None, False)])
def test_web_portada_lenta(segundos, avisa):
    hallazgos = web.interpretar(_datos(_pagina(), segundos=segundos), _HOY)
    assert [h.riesgo for h in hallazgos] == (["medio"] if avisa else [])


def test_web_wordpress_no_carga():
    (h,) = web.interpretar(_datos(_pagina(), carga=False), _HOY)
    assert h.riesgo == "alto" and h.orden == "wie rescue ejemplo.com"


def test_web_sin_curl_no_se_dice_que_va_bien():
    (h,) = web.interpretar(_datos(segundos=None), _HOY)
    assert (h.riesgo, h.confianza) == ("info", "desconocido")


def _reglas_web(codigo="200", tiempo=(0, "WIE\ttiempo\t2.512\n"), via="local"):
    """Las del servidor cuando se hace la foto; `remoto` se rellena al simular."""
    remoto = []

    def foto():
        _, entrada = remoto[0].llamadas[-1]
        return "".join(
            f"WIE\turl\t{codigo}\t5000\tno\t\t{via}\t\t{u}\n" for u in entrada.decode().splitlines()
        )

    return remoto, [
        ("command -v curl", 0, foto),
        ("time_starttransfer", *tiempo),
        ("eval-file", 0, "WIE_JSON []\n"),
        ("WIE_CARGA_OK", 0, "WIE_CARGA_OK"),
    ]


def _recoger(**opciones):
    remoto, reglas = _reglas_web(**opciones)
    s = sitio_falso(reglas)
    remoto.append(s.remoto)
    return web.recoger(s), [script for script, _ in s.remoto.llamadas]


def test_web_recoger_pide_las_paginas_y_mide_la_portada():
    datos, scripts = _recoger()
    assert datos["sitio"] == "ejemplo.com" and datos["carga"] is True
    assert datos["segundos"] == 2.51
    assert [p["url"] for p in datos["paginas"]][0] == "https://ejemplo.com/"
    (medida,) = [s for s in scripts if "time_starttransfer" in s]
    assert "--resolve ejemplo.com:443:127.0.0.1" in medida and "https://ejemplo.com/" in medida
    json.dumps(datos)


def test_web_recoger_si_solo_se_llega_por_dns_mide_por_dns():
    _, scripts = _recoger(via="dns")
    (medida,) = [s for s in scripts if "time_starttransfer" in s]
    assert "--resolve" not in medida


@pytest.mark.parametrize("tiempo", [(28, "WIE\ttiempo\t0.000\n"), (0, ""), (0, "WIE\ttiempo\tx\n")])
def test_web_sin_medida_no_hay_tiempo(tiempo):
    datos, _ = _recoger(tiempo=tiempo)
    assert datos["segundos"] is None


def test_web_sin_portada_no_se_mide():
    datos, scripts = _recoger(codigo="500")
    assert datos["segundos"] is None
    assert not any("time_starttransfer" in s for s in scripts)


@pytest.mark.parametrize("args", [(), ("--json",)])
def test_check_de_principio_a_fin(monkeypatch, args):
    remoto_web, reglas = _reglas_web(codigo="500")
    monkeypatch.setattr(inspectors, "INSPECTORES", [web])
    remoto, cerradas = _simular_ssh(monkeypatch, [*reglas, *_reglas_de_abrir()])
    remoto_web.append(remoto)
    r = runner.invoke(app, ["check", "u@vps", "ejemplo.com", "--only", "web", *args])
    assert r.exit_code == 2, r.output
    assert cerradas == ["u@vps"]
    if args:
        salida = json.loads(r.stdout)
        assert salida["datos"]["web"]["paginas"][0]["codigo"] == "500"
        assert salida["hallazgos"][0]["orden"] == "wie rescue ejemplo.com"
    else:
        assert "● ALTO   página /: responde 500" in r.stdout


# La web caída: la foto no termina


def _lineas(urls, codigo="000", destino=""):
    return "".join(f"WIE\turl\t{codigo}\t0\tno\t\tlocal\t{destino}\t{u}\n" for u in urls)


def _foto(remoto, *, varias=None, codigo="000", destino=""):
    """La salida de la foto según lo pedido; con `varias`, lo que sale si se piden muchas."""

    def salida():
        _, entrada = remoto[0].llamadas[-1]
        urls = entrada.decode().splitlines()
        if varias is not None and len(urls) > 1:
            return varias
        destinos = destino(urls[0]) if callable(destino) else destino
        return _lineas(urls, codigo, destinos)

    return salida


def _colgado(entrada):
    """A: un plugin en bucle. B: PHP-FPM colgado y WP-CLI bien."""
    remoto = []
    if entrada == "A":
        reglas = [
            ("--posts_per_page=3", 124, ""),
            ("command -v curl", 0, _foto(remoto)),
            ("WIE_CARGA_OK", 124, ""),
        ]
    else:
        reglas = [
            ("command -v curl", 124, _foto(remoto, varias="")),
            ("eval-file", 0, "WIE_JSON []\n"),
            ("WIE_CARGA_OK", 0, "WIE_CARGA_OK"),
        ]
    return remoto, reglas


@pytest.mark.parametrize("args", [(), ("--json",)])
@pytest.mark.parametrize("entrada", ["A", "B"])
def test_un_sitio_colgado_es_alto_y_manda_a_rescue(monkeypatch, entrada, args):
    guardado, reglas = _colgado(entrada)
    monkeypatch.setattr(inspectors, "INSPECTORES", [web])
    remoto, _ = _simular_ssh(monkeypatch, [*reglas, *_reglas_de_abrir()])
    guardado.append(remoto)
    r = runner.invoke(app, ["check", "u@vps", "ejemplo.com", *args])
    assert r.exit_code == 2, r.output
    assert "wie rescue ejemplo.com" in r.stdout and "no se pudo revisar" not in r.output
    ultima = [e for script, e in remoto.llamadas if "command -v curl" in script][-1].decode()
    assert len(ultima.splitlines()) == 1 and ultima.startswith("https://ejemplo.com/?wie=")


def test_con_la_conexion_cortada_es_info():
    s = sitio_falso([("command -v curl", 255, ""), ("eval-file", 255, ""), ("true", 255, "")])
    datos, (h,) = check.revisar(s, [web], _HOY)
    assert datos == {} and h.riesgo == "info" and "no se pudo revisar" in h.evidencia


def test_si_tampoco_contesta_la_prueba_de_conexion_es_info():
    def colgada():
        raise WieError("el VPS tardó demasiado en responder.")

    s = sitio_falso([("--posts_per_page=3", 124, ""), ("true", 0, colgada)])
    _, (h,) = check.revisar(s, [web], _HOY)
    assert h.riesgo == "info" and "no se pudo revisar" in h.evidencia


def test_si_la_portada_si_contesta_se_dice_que_solo_se_miro_ella():
    guardado = []
    s = sitio_falso([
        ("--posts_per_page=3", 124, ""),
        ("command -v curl", 0, lambda: _foto(guardado, codigo="200")().replace("\t0\tno", "\t5000\tno")),
        ("time_starttransfer", 0, "WIE\ttiempo\t0.2\n"),
        ("WIE_CARGA_OK", 0, "WIE_CARGA_OK"),
    ])
    guardado.append(s.remoto)
    datos, (h,) = check.revisar(s, [web], _HOY)
    assert datos["web"]["portada_vista"] is True and datos["web"]["completa"] is False
    assert datos["web"]["segundos"] == 0.2
    assert (h.riesgo, h.confianza) == ("info", "desconocido") and "portada" in h.evidencia


# La portada que solo redirige


@pytest.mark.parametrize(
    "destino",
    [
        lambda url: url,  # A: bucle 301 a la misma URL
        "https://otro.example/",  # B: a otro dominio
    ],
    ids=["bucle", "otro-dominio"],
)
def test_una_portada_que_no_se_llega_a_ver_es_media(monkeypatch, destino):
    guardado = []
    reglas = [
        ("command -v curl", 0, _foto(guardado, codigo="301", destino=destino)),
        ("eval-file", 0, "WIE_JSON []\n"),
        ("WIE_CARGA_OK", 0, "WIE_CARGA_OK"),
    ]
    monkeypatch.setattr(inspectors, "INSPECTORES", [web])
    remoto, _ = _simular_ssh(monkeypatch, [*reglas, *_reglas_de_abrir()])
    guardado.append(remoto)
    r = runner.invoke(app, ["check", "u@vps", "ejemplo.com", "--json"])
    assert r.exit_code == 2, r.output
    salida = json.loads(r.stdout)
    assert salida["datos"]["web"]["portada_vista"] is False
    (h,) = salida["hallazgos"]
    assert (h["recurso"], h["riesgo"], h["confianza"]) == ("portada", "medio", "probable")
    assert h["evidencia"] == "la portada solo redirige: no se llega a ver"


def test_web_una_redireccion_sin_ver_la_portada_no_queda_sin_hallazgo():
    (h,) = web.interpretar(_datos(_pagina(codigo="301", bytes_=0), vista=False), _HOY)
    assert h.riesgo == "medio"


def test_web_si_ya_se_avisa_de_la_portada_no_se_repite():
    (h,) = web.interpretar(_datos(_pagina(codigo="500"), vista=False), _HOY)
    assert h.riesgo == "alto"


def test_web_el_fallo_de_otra_pagina_no_tapa_la_portada():
    datos = _datos(_pagina(codigo="302", bytes_=0), _pagina("/a", "500"), vista=False)
    assert sorted(h.riesgo for h in web.interpretar(datos, _HOY)) == ["alto", "medio"]


def test_web_esta_en_la_lista():
    assert web in inspectors.INSPECTORES and web.NOMBRE == "web"


def test_la_ayuda_lista_check():
    r = runner.invoke(app, ["help"])
    assert "wie check" in r.output


# Lo que no puede salir de `check`, ni en un script ni en el PHP que se le pasa.
_ESCRITURAS = (
    "cache flush", "transient delete", "config set", "option update", "option delete",
    "plugin update", "plugin activate", "plugin deactivate", "core update", "db query", "db import",
    "search-replace", "redis enable", "redis disable", "wo clean", "flushall", "flushdb",
    "systemctl restart", "systemctl reload", "rm ", "mv ", "cp ", "chmod", "chown", "mkdir", "tee ",
    "-delete", "update_option", "delete_option", "wp_insert", "wp_update", "wp_delete",
)


@pytest.mark.parametrize("web_caida", [False, True])
def test_check_solo_mira(monkeypatch, web_caida):
    if web_caida:
        guardado, reglas = _colgado("A")
    else:
        guardado, reglas = _reglas_web()
    abierto = []
    abrir = session.abrir_sitio
    monkeypatch.setattr(
        session, "abrir_sitio", lambda *a, **k: abierto.append(k) or abrir(*a, **k)
    )
    necesita = _inspector("uno", NECESITA_WORDPRESS=True)
    monkeypatch.setattr(inspectors, "INSPECTORES", [necesita, web])
    remoto, _ = _simular_ssh(monkeypatch, [*reglas, *_reglas_de_abrir()])
    guardado.append(remoto)
    r = runner.invoke(app, ["check", "u@vps", "ejemplo.com"])
    assert r.exit_code == 2, r.output
    (opciones,) = abierto
    assert not opciones.get("escribe")
    assert any("command -v curl" in script for script, _ in remoto.llamadas)
    for script, entrada in remoto.llamadas:
        enviado = script + (entrada or b"").decode()
        assert not [v for v in _ESCRITURAS if v in enviado], enviado


# Un corte de SSH no es un sitio roto


def _cortada():
    raise WieError("el VPS tardó demasiado en responder.")


_SIN_CONEXION = [("true", 255, ""), ("true", 0, _cortada)]


@pytest.mark.parametrize("sin_conexion", _SIN_CONEXION, ids=["255", "lanza"])
def test_cortada_antes_de_mirar_si_carga_es_info_por_inspector(sin_conexion):
    vistos = []
    lista = [
        _inspector("uno", vistos=vistos, NECESITA_WORDPRESS=True),
        _inspector("dos", vistos=vistos, NECESITA_WORDPRESS=True),
    ]
    s = sitio_falso([("WIE_CARGA_OK", 255, ""), sin_conexion])
    datos, hallazgos = check.revisar(s, lista, _HOY)
    assert vistos == [] and datos == {}
    assert [(h.recurso, h.riesgo, h.orden) for h in hallazgos] == [
        ("uno", "info", ""), ("dos", "info", "")
    ]
    assert all("no se pudo revisar" in h.evidencia for h in hallazgos)


@pytest.mark.parametrize("sin_conexion", _SIN_CONEXION, ids=["255", "lanza"])
def test_cortada_al_final_de_la_foto_es_info(sin_conexion):
    guardado = []
    s = sitio_falso([
        ("command -v curl", 0, _foto(guardado, codigo="200")),
        ("eval-file", 0, "WIE_JSON []\n"),
        ("WIE_CARGA_OK", 255, ""),
        sin_conexion,
    ])
    guardado.append(s.remoto)
    datos, (h,) = check.revisar(s, [web], _HOY)
    assert datos == {} and (h.riesgo, h.orden) == ("info", "")
    assert "no se pudo revisar" in h.evidencia and "conexión" in h.evidencia


def test_cortada_en_la_segunda_foto_es_info():
    pruebas = []

    def conexion():  # contesta tras la primera foto y ya no vuelve a hacerlo
        pruebas.append(True)
        if len(pruebas) > 1:
            _cortada()
        return ""

    s = sitio_falso([
        ("--posts_per_page=3", 124, ""),
        ("command -v curl", 255, ""),
        ("WIE_CARGA_OK", 255, ""),
        ("true", 0, conexion),
    ])
    datos, (h,) = check.revisar(s, [web], _HOY)
    assert len(pruebas) == 2
    assert datos == {} and (h.riesgo, h.orden) == ("info", "")


def test_web_con_la_foto_incompleta_una_redireccion_no_es_media():
    datos = _datos(_pagina(codigo="301", bytes_=0), vista=False, completa=False)
    (h,) = web.interpretar(datos, _HOY)
    assert (h.riesgo, h.confianza) == ("info", "desconocido") and "portada" in h.evidencia


@pytest.mark.parametrize("modulo", ["wie.check", "wie.inspectors", "wie.inspectors.web"])
def test_se_puede_importar_el_primero(modulo):
    r = subprocess.run(
        [sys.executable, "-c", f"import {modulo}"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr


# `--all`: todos los sitios del servidor


def _candidato(carpeta, resto="htdocs"):
    return f"CANDIDATE\t/var/www/{carpeta}/{resto}\t/var/www/{carpeta}/wp-config.php\t6.8\n"


_TRES = ("dos.com", "tres.com", "uno.com")  # el orden en que se descubren: por ruta


def _todos(monkeypatch, lista, *args, reglas=(), carpetas=_TRES, candidatos=None, orden=None, **abrir):
    """`check --all` con un remoto nuevo por cada `_Remoto`, como en la realidad."""
    monkeypatch.setattr(inspectors, "INSPECTORES", lista)
    candidatos = candidatos or "".join(map(_candidato, carpetas))
    base, cerradas = _simular_ssh(
        monkeypatch, [*reglas, *_reglas_de_abrir(candidatos=candidatos, **abrir)]
    )
    remotos = []

    def nuevo(servidor, opciones):
        remotos.append(RemotoFalso(base.reglas))
        return remotos[-1]

    monkeypatch.setattr(session, "_Remoto", nuevo)
    r = runner.invoke(app, orden or ["check", "u@vps", "--all", *args])
    return r, remotos, cerradas


def _por_sitio(nombre, hallazgos=None, vistos=None, lanza=None):
    """Un inspector que contesta según el sitio abierto."""

    def recoger(s):
        if vistos is not None:
            vistos.append((nombre, s.dominio))
        if lanza and s.dominio in lanza:
            raise lanza[s.dominio]
        return {"sitio": s.dominio, "raiz": s.remoto.root}

    return SimpleNamespace(
        NOMBRE=nombre, recoger=recoger,
        interpretar=lambda datos, hoy: list((hallazgos or {}).get(datos["sitio"], [])),
    )


def _sin_permisos(sitio):
    """El sitio no se puede abrir."""
    return (f"R=/var/www/{sitio}/htdocs\n\nowner=", 1, "")


def _lineas_de(salida):
    return {
        l.split()[0]: l for l in salida.splitlines() if l.split() and l.split()[0].endswith(".com")
    }


@pytest.mark.parametrize(
    "lanza, reglas, motivo",
    [
        (None, [_sin_permisos("tres.com")], "permisos"),
        ({"tres.com": KeyError("clave-secreta")}, [], "KeyError"),
        ({"tres.com": WieError("el VPS tardó demasiado")}, [], "tardó demasiado"),
    ],
    ids=["no-se-abre", "error-interno", "inspector"],
)
def test_all_con_un_sitio_que_falla_muestra_los_tres_y_sale_con_2(
    monkeypatch, lanza, reglas, motivo
):
    r, _, cerradas = _todos(monkeypatch, [_por_sitio("uno", lanza=lanza)], reglas=reglas)
    assert r.exit_code == 2, r.output
    lineas = _lineas_de(r.stdout)
    assert set(lineas) == set(_TRES)
    assert "no se pudo revisar" in lineas["tres.com"] and motivo in lineas["tres.com"]
    assert "sin hallazgos" not in lineas["tres.com"]
    assert "sin hallazgos" in lineas["uno.com"] and "sin hallazgos" in lineas["dos.com"]
    assert "clave-secreta" not in r.output
    assert cerradas == ["u@vps"]


def test_all_json_da_command_y_sitios(monkeypatch):
    hallazgos = {"uno.com": [_hallazgo("bajo", "de uno")]}
    r, _, cerradas = _todos(
        monkeypatch, [_por_sitio("uno", hallazgos)], "--json", reglas=[_sin_permisos("dos.com")]
    )
    assert r.exit_code == 2, r.output
    salida = json.loads(r.stdout)
    assert list(salida) == ["command", "servidor", "sitios"] and salida["command"] == "check"
    assert salida["servidor"] == {"datos": {}, "hallazgos": []}  # no está en la lista
    dos, tres, uno = salida["sitios"]
    for sitio in (dos, tres, uno):
        assert list(sitio) == ["sitio", "ruta", "error", "fecha", "datos", "hallazgos"]
        assert date.fromisoformat(sitio["fecha"])
    assert [s["sitio"] for s in (dos, tres, uno)] == list(_TRES)
    assert "permisos" in dos["error"] and dos["datos"] == {} and dos["hallazgos"] == []
    assert tres["error"] is None and tres["hallazgos"] == []
    assert uno["datos"]["uno"] == {"sitio": "uno.com", "raiz": "/var/www/uno.com/htdocs"}
    assert uno["hallazgos"][0]["recurso"] == "de uno"
    assert cerradas == ["u@vps"]


def test_all_cada_sitio_con_su_remoto(monkeypatch):
    r, remotos, _ = _todos(monkeypatch, [_por_sitio("uno")], "--json")
    assert r.exit_code == 0, r.output
    for sitio, dato in zip(_TRES, json.loads(r.stdout)["sitios"], strict=True):
        assert dato["datos"]["uno"]["raiz"] == f"/var/www/{sitio}/htdocs"
    assert [r.root for r in remotos[1:]] == [f"/var/www/{s}/htdocs" for s in _TRES]


def test_all_el_servidor_se_mira_una_sola_vez(monkeypatch):
    vistos = []
    del_servidor = _hallazgo("medio", "disco /")
    lista = [
        _por_sitio("server", {"dos.com": [del_servidor]}, vistos),
        _por_sitio("otro", None, vistos),
    ]
    r, _, _ = _todos(monkeypatch, lista)
    assert r.exit_code == 2, r.output
    assert [v for v in vistos if v[0] == "server"] == [("server", "dos.com")]
    assert [s for n, s in vistos if n == "otro"] == list(_TRES)
    assert r.stdout.count("disco /") == 1
    assert r.stdout.index("Servidor") < r.stdout.index("disco /") < r.stdout.index("uno.com")
    # Lo del servidor no se le cuenta a ningún sitio.
    assert all("sin hallazgos" in l for l in _lineas_de(r.stdout).values())


def test_all_el_servidor_en_json(monkeypatch):
    lista = [_por_sitio("server", {"dos.com": [_hallazgo("alto", "disco /")]})]
    r, _, _ = _todos(monkeypatch, lista, "--json")
    assert r.exit_code == 2, r.output
    salida = json.loads(r.stdout)
    assert salida["servidor"]["datos"]["server"]["sitio"] == "dos.com"
    assert salida["servidor"]["hallazgos"][0]["recurso"] == "disco /"
    assert all(s["hallazgos"] == [] and s["datos"] == {} for s in salida["sitios"])


def test_all_si_el_primero_no_se_abre_el_servidor_se_mira_desde_otro(monkeypatch):
    vistos = []
    r, _, _ = _todos(
        monkeypatch, [_por_sitio("server", vistos=vistos)], reglas=[_sin_permisos("dos.com")]
    )
    assert r.exit_code == 2, r.output
    assert vistos == [("server", "tres.com")]
    assert "solo se ha mirado el servidor" in _lineas_de(r.stdout)["uno.com"]


def test_all_sin_ningun_sitio_abierto_el_servidor_no_sale_como_bueno(monkeypatch):
    r, _, _ = _todos(
        monkeypatch, [_por_sitio("server")], reglas=[_sin_permisos(s) for s in _TRES]
    )
    assert r.exit_code == 2, r.output
    assert "Sin hallazgos." not in r.stdout
    assert "server: no se pudo revisar" in r.stdout


def test_all_una_linea_por_sitio_con_las_cuentas_y_lo_mas_grave(monkeypatch):
    hallazgos = {
        "uno.com": [
            _hallazgo("medio", "php", "caduca pronto"),
            _hallazgo("alto", "plugin x", "fallo conocido"),
            _hallazgo("medio", "disco", "lleno"),
            _hallazgo("bajo", "meta", "huérfanos"),
        ],
        "dos.com": [_hallazgo("alto", "a\x1b[31m", "b"), _hallazgo("alto", "c", "d")],
    }
    r, _, _ = _todos(monkeypatch, [_por_sitio("uno", hallazgos)])
    assert r.exit_code == 2, r.output
    lineas = {s: " ".join(l.split()) for s, l in _lineas_de(r.stdout).items()}
    assert lineas == {
        "uno.com": "uno.com 1 alto, 2 medios · plugin x: fallo conocido",
        "dos.com": "dos.com 2 altos, 0 medios · a: b",
        "tres.com": "tres.com 0 altos, 0 medios · sin hallazgos",
    }


def test_all_lo_que_no_se_pudo_mirar_se_dice_aunque_el_sitio_responda(monkeypatch):
    lista = [
        _por_sitio("uno", lanza={"uno.com": WieError("no terminó")}),
        _por_sitio("dos", {"dos.com": [_hallazgo("bajo", "meta", "huérfanos")]},
                   lanza={"tres.com": WieError("no terminó")}),
    ]
    r, _, _ = _todos(monkeypatch, lista)
    assert r.exit_code == 0, r.output
    lineas = _lineas_de(r.stdout)
    assert "sin hallazgos" not in lineas["uno.com"] and "no se pudo revisar" in lineas["uno.com"]
    assert "sin hallazgos" not in lineas["tres.com"] and "no se pudo revisar" in lineas["tres.com"]
    assert lineas["dos.com"].endswith("meta: huérfanos")


def test_all_si_quedan_cosas_sin_mirar_detras_de_un_hallazgo_se_cuentan(monkeypatch):
    lista = [
        _por_sitio("uno", {"uno.com": [_hallazgo("alto", "x", "mal")]}),
        _por_sitio("dos", lanza={"uno.com": WieError("no terminó")}),
    ]
    r, _, _ = _todos(monkeypatch, lista)
    assert _lineas_de(r.stdout)["uno.com"].endswith("x: mal · 1 sin comprobar")


def test_all_si_se_corta_la_conexion_el_sitio_no_sale_como_bueno(monkeypatch):
    def cortar(s):
        if s.dominio != "tres.com":
            return {}
        s.remoto.reglas = [("true", 255, "")]
        raise WieError("se cortó")

    corta = SimpleNamespace(NOMBRE="uno", recoger=cortar, interpretar=lambda d, hoy: [])
    # El segundo no usa la conexión y sale bien: aun así no se sabe nada del sitio.
    r, _, _ = _todos(monkeypatch, [corta, _por_sitio("dos")])
    assert r.exit_code == 2, r.output
    lineas = _lineas_de(r.stdout)
    assert "no se pudo revisar" in lineas["tres.com"] and "conexión" in lineas["tres.com"]
    assert "sin hallazgos" in lineas["uno.com"]


def test_all_wordpress_que_no_carga_es_alto_y_no_un_fallo_de_la_revision(monkeypatch):
    necesita = _por_sitio("uno")
    necesita.NECESITA_WORDPRESS = True
    r, _, _ = _todos(monkeypatch, [necesita], "--json", reglas=[(_SIN_PLUGINS, 255, "")])
    assert r.exit_code == 2, r.output
    for sitio in json.loads(r.stdout)["sitios"]:
        assert sitio["error"] is None
        assert sitio["hallazgos"][0]["orden"] == f"wie rescue {sitio['sitio']}"


def test_all_el_dominio_sale_del_home_si_la_ruta_no_lo_dice(monkeypatch):
    info = _INFO + "WIE\thome\thttps://www.cpanel.com\n"
    r, _, _ = _todos(
        monkeypatch, [_por_sitio("uno")], candidatos=_candidato("cuenta", "public_html"), info=info
    )
    assert r.exit_code == 0, r.output
    assert "cpanel.com" in _lineas_de(r.stdout)


def test_all_sin_dominio_se_muestra_la_ruta_como_no_revisado(monkeypatch):
    r, _, _ = _todos(
        monkeypatch, [_por_sitio("uno")], candidatos=_candidato("cuenta", "public_html")
    )
    assert r.exit_code == 2, r.output
    (linea,) = [l for l in r.stdout.splitlines() if "/var/www/cuenta/public_html" in l]
    assert "no se pudo revisar" in linea and "dominio" in linea


def test_all_un_dominio_repetido_se_distingue_por_la_ruta(monkeypatch):
    candidatos = _candidato("uno.com") + _candidato("uno.com", "public_html")
    info = _INFO + "WIE\thome\thttps://uno.com\n"
    r, _, _ = _todos(monkeypatch, [_por_sitio("uno")], candidatos=candidatos, info=info)
    lineas = [l for l in r.stdout.splitlines() if l.startswith("uno.com")]
    assert len(lineas) == 2
    assert "(/var/www/uno.com/htdocs)" in lineas[0]
    assert "(/var/www/uno.com/public_html)" in lineas[1]


@pytest.mark.parametrize("args", [(), ("--json",)])
def test_all_con_un_sitio_escrito_no_conecta(monkeypatch, args):
    r, remotos, cerradas = _todos(
        monkeypatch, [_por_sitio("uno")],
        orden=["check", "u@vps", "uno.com", "--all", *args],
    )
    assert r.exit_code == 1, r.output
    assert "--all" in (r.stdout if args else r.stderr)
    assert remotos == [] and cerradas == []


def test_all_desde_un_dominio_guardado_no_guarda_los_demas(monkeypatch):
    sites.recordar("uno.com", "u@vps", None, None)
    r, _, cerradas = _todos(
        monkeypatch, [_por_sitio("uno")], orden=["check", "uno.com", "--all"]
    )
    assert r.exit_code == 0, r.output
    assert cerradas == ["u@vps"] and set(_lineas_de(r.stdout)) == set(_TRES)
    assert list(sites.leer()) == ["uno.com"]


def test_all_busca_tambien_con_sudo_y_no_repite_sitios(monkeypatch):
    r, remotos, _ = _todos(monkeypatch, [_por_sitio("uno")], "--json")
    busquedas = [script for script, _ in remotos[0].llamadas if "CANDIDATE" in script]
    assert len(busquedas) == 2 and busquedas[1].startswith("sudo -n ")
    assert len(json.loads(r.stdout)["sitios"]) == 3


@pytest.mark.parametrize("args", [(), ("--json",)])
@pytest.mark.parametrize(
    "respuesta, motivo", [((0, ""), "ningún WordPress"), ((255, ""), "conexión")]
)
def test_all_sin_lista_de_sitios_es_un_error(monkeypatch, args, respuesta, motivo):
    r, _, cerradas = _todos(
        monkeypatch, [_por_sitio("uno")], *args, reglas=[("CANDIDATE", *respuesta)]
    )
    assert r.exit_code == 1, r.output
    assert motivo in (r.stdout if args else r.stderr)
    assert cerradas == ["u@vps"]


def test_all_un_dueno_root_no_ejecuta_wordpress(monkeypatch):
    vistos = []
    r, remotos, _ = _todos(
        monkeypatch, [_por_sitio("uno", vistos=vistos)], dueno="WIE\tuid\t0\n"
    )
    assert r.exit_code == 2, r.output
    assert vistos == []
    assert all("root" in l for l in _lineas_de(r.stdout).values())
    assert not any("prefix_line" in script for x in remotos for script, _ in x.llamadas)


def test_all_con_only_solo_mira_los_pedidos(monkeypatch):
    vistos = []
    lista = [_por_sitio(n, vistos=vistos) for n in ("server", "uno", "dos")]
    r, _, _ = _todos(monkeypatch, lista, "--only", "dos")
    assert r.exit_code == 0, r.output
    assert vistos == [("dos", s) for s in _TRES]
    assert "Servidor" not in r.stdout


def test_all_un_corte_que_el_inspector_se_traga_tambien_cuenta_como_fallo(monkeypatch):
    def recoger(s):
        if s.dominio == "tres.com":
            s.remoto.reglas = [("true", 255, "")]
        return {"sitio": s.dominio}

    def interpretar(datos, hoy):
        if datos["sitio"] != "tres.com":
            return []
        return [Hallazgo("registros", "sin comprobar", "no pude leerlos", "desconocido", "info", "x")]

    traga = SimpleNamespace(NOMBRE="uno", recoger=recoger, interpretar=interpretar)
    r, _, _ = _todos(monkeypatch, [traga])
    assert r.exit_code == 2, r.output
    linea = _lineas_de(r.stdout)["tres.com"]
    assert "no se pudo revisar" in linea and "conexión" in linea


# Un sitio colgado no detiene `--all`


def test_all_un_sitio_colgado_al_abrirlo_no_detiene_a_los_demas(monkeypatch):
    limites = []

    class Colgado(RemotoFalso):
        def run(self, script, *, timeout=None, **kw):
            if self.root and ("sudo_owner=" in script or "id -u -- " in script or "prefix_line" in script):
                limites.append(timeout)
            if "prefix_line" in script and self.root == "/var/www/tres.com/htdocs":
                assert 'WIE_LIMITE="timeout -k 5 ' in script
                if timeout:  # sin límite se quedaría esperando para siempre
                    raise WieError("el VPS tardó demasiado en responder.")
            return super().run(script, timeout=timeout, **kw)

    monkeypatch.setattr(sys.modules[__name__], "RemotoFalso", Colgado)
    r, _, cerradas = _todos(monkeypatch, [_por_sitio("uno")])
    assert r.exit_code == 2, r.output
    lineas = _lineas_de(r.stdout)
    assert set(lineas) == set(_TRES)
    assert "no se pudo revisar" in lineas["tres.com"] and "tardó demasiado" in lineas["tres.com"]
    assert "sin hallazgos" in lineas["uno.com"] and "sin hallazgos" in lineas["dos.com"]
    assert len(limites) == 9 and all(limites)  # las tres órdenes de cada sitio
    assert cerradas == ["u@vps"]


def test_abrir_un_solo_sitio_sigue_sin_limite(monkeypatch):
    r, remoto, _ = _check(monkeypatch, [_inspector("uno")])
    assert r.exit_code == 0, r.output
    assert not any('WIE_LIMITE="' in script for script, _ in remoto.llamadas)


_CON_SH = pytest.mark.skipif(
    sys.platform == "win32" or not shutil.which("sh"), reason="hace falta un sh de Unix"
)


def _ejecutable(ruta, texto):
    ruta.write_text(f"#!/bin/sh\n{texto}\n")
    ruta.chmod(0o755)


@_CON_SH
@pytest.mark.parametrize("limite", [75, None])
def test_con_limite_cada_orden_de_wp_cli_lleva_timeout_en_el_servidor(tmp_path, limite):
    registro = tmp_path / "registro"
    _ejecutable(tmp_path / "wp", ":")
    _ejecutable(tmp_path / "timeout", f'echo "$@" >> "{registro}"\nshift 3\nexec "$@"')
    s = sitio_falso([("sudo_owner=", 0, "WIE\towner\tdeploy\nWIE\tme\tdeploy\n"),
                     ("id -u -- ", 0, "WIE\tuid\t33\n"), ("prefix_line", 0, "WIE\twpbin\twp\n")])
    im._leer_sitio(s.remoto, sin_root=True, timeout=limite)
    (script,) = [script for script, _ in s.remoto.llamadas if "prefix_line" in script]
    r = subprocess.run(
        ["sh", "-c", script], capture_output=True, text=True, check=False,
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "HOME": str(tmp_path), "R": str(tmp_path),
             "CFG": str(tmp_path / "no-hay")},
    )
    assert r.returncode == 0, r.stderr
    if limite is None:
        assert not registro.exists()
        return
    ordenes = registro.read_text().splitlines()
    assert len(ordenes) == 4 and all(o.startswith("-k 5 60 ") for o in ordenes)
    assert any(o.endswith("option get home") for o in ordenes)


# `--all` no esconde lo ya confirmado


def test_all_wordpress_que_no_carga_se_ve_aunque_lo_demas_falle(monkeypatch):
    necesita = _por_sitio("uno")
    necesita.NECESITA_WORDPRESS = True
    lista = [necesita, _por_sitio("dos", lanza={"tres.com": WieError("no terminó")})]
    reglas = [(_SIN_PLUGINS, 255, "")]
    r, _, _ = _todos(monkeypatch, lista, reglas=reglas)
    assert r.exit_code == 2, r.output
    linea = _lineas_de(r.stdout)["tres.com"]
    assert "1 alto, 0 medios · WordPress: WordPress no carga" in linea
    assert linea.endswith("1 sin comprobar")


@pytest.mark.parametrize("riesgo, cuentas", [("alto", "1 alto, 0 medios"), ("medio", "0 altos, 1 medio")])
def test_all_un_corte_despues_no_esconde_el_hallazgo(monkeypatch, riesgo, cuentas):
    def cortar(s):
        if s.dominio == "tres.com":
            s.remoto.reglas = [("true", 255, "")]
            raise WieError("se cortó")
        return {}

    hallazgos = {"tres.com": [_hallazgo(riesgo, "plugin x", "fallo conocido")]}
    corta = SimpleNamespace(NOMBRE="dos", recoger=cortar, interpretar=lambda d, hoy: [])
    r, _, _ = _todos(monkeypatch, [_por_sitio("uno", hallazgos), corta])
    assert r.exit_code == 2, r.output
    linea = _lineas_de(r.stdout)["tres.com"]
    assert f"{cuentas} · plugin x: fallo conocido" in linea
    assert "no se pudo revisar: se cortó la conexión" in linea


# La búsqueda de `--all` no se queda en 100


@_CON_SH
def test_all_busca_todos_los_sitios_aunque_pasen_de_cien(monkeypatch, tmp_path):
    casa = tmp_path / "casa"
    (casa / "aaa").mkdir(parents=True)
    (casa / "aaa" / "wp-config.php").write_text("")  # suelto, sin wp-content
    for n in range(120):
        (casa / f"s{n:03}.com" / "wp-content").mkdir(parents=True)
        (casa / f"s{n:03}.com" / "wp-config.php").write_text("")
    _, remotos, _ = _todos(monkeypatch, [_por_sitio("uno")], "--only", "uno")
    script = next(script for script, _ in remotos[0].llamadas if "CANDIDATE" in script)
    assert "/var/www /home;" in script
    r = subprocess.run(  # solo bajo la carpeta del test
        ["sh", "-c", script.replace('"$HOME" /var/www /home;', '"$HOME";')],
        capture_output=True, text=True, check=False,
        env={"PATH": "/usr/bin:/bin", "HOME": str(casa)},
    )
    assert r.stdout.count("CANDIDATE\t") == 120, r.stderr
