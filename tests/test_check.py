"""`wie check`: nada se conecta a un servidor."""

import json
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from falsos import sitio_falso  # antes que wie.check
from test_session import _reglas as _reglas_de_abrir, _simular_ssh
import wie.check as check
import wie.inspectors as inspectors
import wie.session as session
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
