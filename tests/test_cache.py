"""Cachés de un sitio: nada se conecta a un servidor."""

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falsos import respuestas, sitio_falso  # antes que wie.cache
from test_session import _PERMISOS, _reglas as _reglas_de_abrir, _simular_ssh
from test_undo import casa  # noqa: F401 -- el fixture del sitio de juguete
import wie.cache as cache
import wie.snapshot as snapshot
from wie.cli import app
from wie.session import WieError

runner = CliRunner()

# Lo que no puede salir de `status`: ni órdenes de vaciado ni llamadas a purgas.
_VACIADOS = (
    "cache flush", "transient delete", "-delete", "rm ", "unlink", "flushall", "flushdb",
    "wo clean", "--scan", "config set",
)
_PURGAS = (
    "rocket_clean_domain()", "wp_cache_clear_cache()", "w3tc_flush_all()",
    "wpfc_clear_all_cache(true)", "sg_cachepress_purge_everything()", "wpo_cache_flush()",
    "do_action", "clearall", "clear_cache()", "wp_cache_flush",
)


def _capas(objetos="redis", divi="no", nginx="yes", paginas_redis="no"):
    return (
        f"WIE\tobjetos\t{objetos}\nWIE\tdivi\t{divi}\n"
        f"WIE\tnginx\t{nginx}\nWIE\tpaginas_redis\t{paginas_redis}\n"
    )


def _reglas(
    *,
    capas=None,
    objetos=(0, 'WIE_JSON {"objetos": true, "prefijo": true}\n'),
    plugins=(0, 'WIE_JSON ["wp-rocket","elementor"]\n'),
):
    return [
        ("nginx-cache", 0, _capas() if capas is None else capas),
        ("eval-file -  --skip-plugins", *objetos),  # sin plugins
        ("eval-file", *plugins),
        *_reglas_de_abrir(),
    ]


_SIN_PREFIJO = (0, 'WIE_JSON {"objetos": true, "prefijo": false}\n')
_SECRETO = "clave-secreta"
# El motivo de un fallo puede llevar el prefijo de Redis, que sale de una clave de wp-config.php.
_ROTO = (255, f"PHP Fatal error: Uncaught RedisException: {_SECRETO}:alloptions\n")


def _status(monkeypatch, *args, **opciones):
    remoto, cerradas = _simular_ssh(monkeypatch, _reglas(**opciones))
    r = runner.invoke(app, ["cache", "status", "u@vps", "ejemplo.com", *args])
    assert cerradas == ["u@vps"], r.output
    return r, remoto


def test_redis_sin_prefijo_es_un_aviso(monkeypatch):
    r, _ = _status(monkeypatch, objetos=_SIN_PREFIJO)
    assert r.exit_code == 2, r.output
    assert "Redis no tiene prefijo" in r.stdout
    assert "wie cache redis-enable" in r.stdout


def test_redis_sin_prefijo_en_json(monkeypatch):
    r, _ = _status(monkeypatch, "--json", objetos=_SIN_PREFIJO)
    assert r.exit_code == 2, r.output
    datos = json.loads(r.stdout)
    assert datos["command"] == "cache status" and datos["sitio"] == "ejemplo.com"
    assert datos["objetos"] == {"tipo": "redis", "activa": True, "prefijo": False}
    (aviso,) = datos["hallazgos"]
    assert aviso["riesgo"] == "medio" and aviso["confianza"] == "confirmado"
    assert "prefijo" in aviso["evidencia"] and aviso["orden"] == "wie cache redis-enable"


def test_con_prefijo_no_hay_avisos(monkeypatch):
    r, _ = _status(monkeypatch, "--json")
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout) == {
        "command": "cache status",
        "sitio": "ejemplo.com",
        "plugins": ["wp-rocket", "elementor"],
        "divi": False,
        "objetos": {"tipo": "redis", "activa": True, "prefijo": True},
        "nginx": True,
        "paginas_redis": False,
        "hallazgos": [],
    }


@pytest.mark.parametrize("objetos", ["no", "ajena"])
def test_sin_redis_object_cache_no_se_avisa_del_prefijo(monkeypatch, objetos):
    r, _ = _status(monkeypatch, capas=_capas(objetos=objetos), objetos=_SIN_PREFIJO)
    assert r.exit_code == 0, r.output
    assert "prefijo" not in r.stdout


def test_status_muestra_cada_capa(monkeypatch):
    r, _ = _status(monkeypatch, capas=_capas(divi="yes", paginas_redis="yes"))
    assert r.exit_code == 0, r.output
    assert "Plugins y maquetadores: wp-rocket, elementor" in r.stdout
    assert "Divi (et-cache): sí" in r.stdout
    assert "Caché de objetos: Redis Object Cache, con prefijo" in r.stdout
    assert "Páginas en nginx: sí" in r.stdout
    assert "Páginas en Redis: sí" in r.stdout


@pytest.mark.parametrize("args", [(), ("--json",)])
@pytest.mark.parametrize("objetos", [_SIN_PREFIJO, _ROTO])
def test_status_no_envia_ninguna_orden_de_vaciado(monkeypatch, args, objetos):
    r, remoto = _status(monkeypatch, *args, objetos=objetos)
    assert r.exit_code == 2, r.output
    enviado = [script for script, _ in remoto.llamadas]
    assert any("eval-file" in s for s in enviado)
    for script in enviado:
        assert not [v for v in _VACIADOS if v in script], script
    for _, entrada in remoto.llamadas:
        assert not [p for p in _PURGAS if p.encode() in (entrada or b"")], entrada


def test_solo_se_miran_las_mismas_condiciones_que_para_purgar():
    for condicion in (
        "function_exists('rocket_clean_domain')",
        "function_exists('wp_cache_clear_cache')",
        "function_exists('w3tc_flush_all')",
        "has_action('litespeed_purge_all')",
        "function_exists('wpfc_clear_all_cache')",
        "has_action('cache_enabler_clear_complete_cache')",
        "function_exists('sg_cachepress_purge_everything')",
        "has_action('breeze_clear_all_cache')",
        "function_exists('wpo_cache_flush')",
        "has_action('wphb_clear_page_cache')",
        "class_exists('autoptimizeCache')",
        r"class_exists('\Elementor\Plugin')",
    ):
        assert condicion in cache._DETECTAR_PHP


@pytest.mark.parametrize("fallo", [_ROTO, (124, "")])  # no carga, o no contesta a tiempo
def test_si_no_carga_con_plugins_se_muestran_las_demas_capas(monkeypatch, fallo):
    r, _ = _status(monkeypatch, plugins=fallo, capas=_capas(divi="yes"))
    assert r.exit_code == 2, r.output
    assert "Plugins y maquetadores: sin comprobar" in r.stdout
    assert "Divi (et-cache): sí" in r.stdout
    assert "Caché de objetos: Redis Object Cache, con prefijo" in r.stdout
    assert "Páginas en nginx: sí" in r.stdout
    assert ("WordPress no carga con sus plugins" if fallo == _ROTO else "tardó más de") in r.stdout


def test_si_no_carga_con_plugins_en_json(monkeypatch):
    r, _ = _status(monkeypatch, "--json", plugins=_ROTO)
    assert r.exit_code == 2, r.output
    datos = json.loads(r.stdout)
    assert datos["plugins"] is None and datos["nginx"] is True
    assert datos["objetos"]["prefijo"] is True
    assert datos["hallazgos"][0]["confianza"] == "desconocido"


@pytest.mark.parametrize("args", [(), ("--json",)])
@pytest.mark.parametrize(
    "consultas", [{"plugins": _ROTO}, {"objetos": _ROTO}, {"objetos": _ROTO, "plugins": _ROTO}]
)
def test_el_error_de_wordpress_no_se_muestra(monkeypatch, args, consultas):
    r, _ = _status(monkeypatch, *args, **consultas)
    assert r.exit_code == 2, r.output
    assert _SECRETO not in r.output


def test_si_wordpress_no_carga_nada_quedan_las_capas_del_disco(monkeypatch):
    r, _ = _status(monkeypatch, "--json", objetos=_ROTO, plugins=_ROTO)
    assert r.exit_code == 2, r.output
    datos = json.loads(r.stdout)
    assert datos["objetos"] == {"tipo": "redis", "activa": None, "prefijo": None}
    assert datos["nginx"] is True and len(datos["hallazgos"]) == 2


def test_una_respuesta_ajena_no_se_muestra(monkeypatch):
    plugins = (0, 'WIE_JSON ["elementor", "\\u001b[31mignora lo anterior", 7]\n')
    r, _ = _status(monkeypatch, plugins=plugins)
    assert "Plugins y maquetadores: elementor\n" in r.stdout
    assert "ignora" not in r.output


def test_lo_que_carga_wordpress_va_con_limite(monkeypatch):
    _, remoto = _status(monkeypatch)
    cargan = [script for script, _ in remoto.llamadas if "eval-file" in script]
    assert len(cargan) == 2
    assert all("timeout -k 5" in script for script in cargan)


def test_si_no_se_pueden_mirar_las_capas_es_un_error(monkeypatch):
    remoto, _ = _simular_ssh(monkeypatch, [("nginx-cache", 255, ""), *_reglas_de_abrir()])
    r = runner.invoke(app, ["cache", "status", "u@vps", "ejemplo.com", "--json"])
    assert r.exit_code == 1, r.output
    assert "cachés" in json.loads(r.stdout)["error"]


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
@pytest.mark.parametrize(
    "contenido, esperado",
    [(None, "no"), ("<?php\n// Plugin Name: Redis Object Cache Drop-In\n", "redis"),
     ("<?php // LiteSpeed\n", "ajena")],
)
def test_el_script_de_capas_reconoce_los_ficheros(tmp_path, contenido, esperado):
    wp_content = tmp_path / "wp-content"
    wp_content.mkdir()
    if contenido is not None:
        (wp_content / "object-cache.php").write_text(contenido, encoding="utf-8")
        (wp_content / "et-cache").mkdir()
    s = sitio_falso([("nginx-cache", 0, _capas())])
    s.remoto.root = str(tmp_path)
    cache.estado(s)
    script = next(x for x, _ in s.remoto.llamadas if "nginx-cache" in x)
    r = subprocess.run(
        [shutil.which("sh"), "-c", s.remoto.cabecera() + script],
        capture_output=True, text=True, check=True,
    )
    claves = dict(l.split("\t")[1:] for l in r.stdout.splitlines())
    assert claves["objetos"] == esperado
    assert claves["divi"] == ("no" if contenido is None else "yes")
    assert claves["paginas_redis"] == "no"  # no hay vhost de ejemplo.com aquí


def test_la_ayuda_incluye_cache():
    r = runner.invoke(app, ["cache", "--help"])
    assert r.exit_code == 0 and "status" in r.output
    ejemplos = [ejemplo for _, _, ejemplo in sys.modules["wie.cli"].COMMANDS]
    assert any(e.startswith("wie cache status") for e in ejemplos)


@pytest.mark.parametrize(
    "modulo", ["wie.cache", "wie.cli", "wie.sites", "wie.salva", "wie.session", "wie.undo",
               "wie.snapshot", "wie.finding"],
)
def test_se_puede_importar_el_primero(modulo):
    r = subprocess.run(
        [sys.executable, "-c", f"import {modulo}"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr


# --- wie cache flush ---------------------------------------------------------

_PURGADO = 'WIE_JSON {"hecho": ["wp-rocket","elementor"], "fallos": {}}\n'
_UN_FALLO = (
    'WIE_JSON {"hecho": ["elementor"], "fallos": {"wp-rocket": "%s:alloptions"}}\n' % _SECRETO
)
# Todo lo que cambia algo en el sitio.
_CAMBIOS = ("cache flush", "transient delete", "-delete", "config set", "unlink", "rm ", "wo clean")
_SIN_PAGINAS = "WIE\tnginx\tno\nWIE\tpaginas_redis\tno\n"


def _foto(remoto, codigo):
    """La línea de la foto para la URL que se acaba de pedir (lleva un parámetro al azar)."""
    url = remoto.llamadas[-1][1].decode().strip()
    return f"WIE\turl\t{codigo}\t5000\tno\t\tlocal\t\t{url}\n"


def _reglas_de_vaciar(
    remoto, *, purga=(0, _PURGADO), objetos="vaciada", transients=(0, ""),
    divi=(0, "WIE\tdivi\tyes\n"), portada="200", deteccion='WIE_JSON ["wp-rocket","elementor"]\n',
    consulta='WIE_JSON {"objetos": true, "prefijo": true}\n', paginas=(0, _SIN_PAGINAS),
):
    """`remoto` devuelve el remoto ya creado: hay respuestas que dependen de la entrada."""

    def purgar_o_detectar():
        entrada = remoto().llamadas[-1][1]
        return purga[1] if b"$probar" in entrada else deteccion

    return [
        ("grep -alE", *paginas),
        ("WIE_P", 0, f"WIE\tobjetos\t{objetos}\n"),
        ("transient delete", *transients),
        ("-delete", *divi),
        ("resolve", 0, lambda: _foto(remoto(), portada)),
        ("WIE_CARGA_OK", 0, "WIE_CARGA_OK\n"),
        ("eval-file -  --skip-plugins", 0, consulta),
        ("eval-file", purga[0], purgar_o_detectar),
    ]


def _sitio_para_vaciar(**opciones):
    s = sitio_falso([])
    s.remoto.reglas = _reglas_de_vaciar(lambda: s.remoto, **opciones)
    return s


def _flush(monkeypatch, *args, capas=None, abrir=None, **opciones):
    reglas = []
    remoto, cerradas = _simular_ssh(monkeypatch, reglas)
    de_vaciar = _reglas_de_vaciar(lambda: remoto, **opciones)
    reglas += [
        de_vaciar[0],  # las páginas: su script también nombra nginx-cache
        ("nginx-cache", 0, _capas(divi="yes") if capas is None else capas),
        *de_vaciar[1:],
        *_reglas_de_abrir(**(abrir or {})),
    ]
    r = runner.invoke(app, ["cache", "flush", "u@vps", "ejemplo.com", *args])
    assert cerradas == ["u@vps"], r.output
    return r, remoto


def _ordenes(remoto):
    return [script for script, _ in remoto.llamadas]


def _no_ha_vaciado(remoto):
    for script, entrada in remoto.llamadas:
        assert not [v for v in _CAMBIOS if v in script], script
        assert b"$probar" not in (entrada or b"")


def _historial():
    ruta = Path.home() / ".wie" / "history.jsonl"
    return ruta.read_text(encoding="ascii") if ruta.exists() else ""


def test_vaciar_devuelve_lo_hecho_sin_imprimir_ni_preguntar(monkeypatch, capsys):
    cola = respuestas(monkeypatch)  # una pregunta fallaría: no hay respuestas
    s = _sitio_para_vaciar()
    resultado = cache.vaciar(s)
    assert resultado == {
        "hecho": ["WP Rocket", "Elementor", "Divi", "transients", "Redis"],
        "avisos": [],
        "portada": "200",
    }
    assert capsys.readouterr() == ("", "") and cola == []


def test_vaciar_va_de_dentro_afuera(monkeypatch):
    s = _sitio_para_vaciar()
    cache.vaciar(s)
    ordenes = _ordenes(s.remoto)
    marcas = ["eval-file", "-delete", "transient delete --all --skip-plugins --skip-themes",
              "WIE_P", "resolve"]
    puestos = [next(i for i, o in enumerate(ordenes) if m in o) for m in marcas]
    assert puestos == sorted(puestos)
    for i in (puestos[0], puestos[2], puestos[3]):  # nada espera para siempre
        assert "timeout -k 5" in ordenes[i]
    urls = s.remoto.llamadas[puestos[4]][1].decode().split()
    assert len(urls) == 1 and urls[0].startswith("https://ejemplo.com/?wie=")


@pytest.mark.parametrize(
    "estado, texto",
    [("sin_prefijo", "no tiene prefijo"), ("ajena", "de otro plugin"),
     ("fallo", "No he podido vaciar la caché de objetos")],
)
def test_si_no_se_puede_vaciar_los_objetos_se_avisa_y_se_sigue(estado, texto):
    s = _sitio_para_vaciar(objetos=estado)
    resultado = cache.vaciar(s)
    (aviso,) = resultado["avisos"]
    assert texto in aviso
    assert "Redis" not in resultado["hecho"] and "transients" in resultado["hecho"]
    assert resultado["portada"] == "200"  # ha seguido hasta el final


@pytest.mark.parametrize(
    "estado, hecho",
    [("vaciada", ["Redis"]), ("sin_persistente", []),
     ("prefijo_nuevo", ["Redis (prefijo nuevo en wp-config.php)"])],
)
def test_los_demas_estados_de_los_objetos_no_avisan(estado, hecho):
    resultado = cache.vaciar(_sitio_para_vaciar(objetos=estado))
    assert resultado["avisos"] == []
    assert resultado["hecho"][4:] == hecho


@pytest.mark.parametrize("fallo", [{"transients": _ROTO}, {"divi": (1, "")}])
def test_si_falla_una_capa_se_anota_y_se_sigue(fallo):
    resultado = cache.vaciar(_sitio_para_vaciar(**fallo))
    (aviso,) = resultado["avisos"]
    assert _SECRETO not in aviso
    assert "Redis" in resultado["hecho"] and len(resultado["hecho"]) == 4


def test_sin_divi_no_se_dice_que_se_ha_vaciado():
    resultado = cache.vaciar(_sitio_para_vaciar(divi=(0, "WIE\tdivi\tno\n")))
    assert "Divi" not in resultado["hecho"] and resultado["avisos"] == []


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
@pytest.mark.parametrize("hay", [True, False])
def test_el_script_de_divi_vacia_la_carpeta_sin_borrarla(tmp_path, hay):
    et_cache = tmp_path / "wp-content" / "et-cache"
    if hay:
        (et_cache / "12").mkdir(parents=True)
        (et_cache / "12" / "estilo.css").write_text("a", encoding="utf-8")
    s = sitio_falso([])
    s.remoto.root = str(tmp_path)
    r = subprocess.run(
        [shutil.which("sh"), "-c", s.remoto.cabecera() + cache._DIVI_SCRIPT],
        capture_output=True, text=True, check=True,
    )
    assert r.stdout == f"WIE\tdivi\t{'yes' if hay else 'no'}\n"
    assert et_cache.exists() is hay and not (hay and list(et_cache.iterdir()))


@pytest.mark.parametrize("poner", [False, True])
def test_se_pasa_poner_prefijo(poner):
    s = _sitio_para_vaciar()
    cache.vaciar(s, poner_prefijo=poner)
    (script,) = [o for o in _ordenes(s.remoto) if "WIE_P" in o]
    assert f"PONER={'yes' if poner else 'no'}\n" in script


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
@pytest.mark.parametrize("poner, estado", [(False, "sin_prefijo"), (True, "prefijo_nuevo")])
def test_sin_poner_prefijo_no_se_cambia_wp_config(tmp_path, poner, estado):
    """Ejecuta el script de la caché de objetos con un WP-CLI de mentira."""
    (tmp_path / "wp-content").mkdir()
    (tmp_path / "wp-content" / "object-cache.php").write_text("Redis Object Cache", encoding="utf-8")
    registro = tmp_path / "wp.log"
    wp = tmp_path / "wp"
    wp.write_text(f'#!/bin/sh\necho "$@" >> "{registro}"\necho WIE_P=no\n', encoding="utf-8")
    wp.chmod(0o755)
    s = _sitio_para_vaciar()
    cache.vaciar(s, poner_prefijo=poner)
    script = next(o for o in _ordenes(s.remoto) if "WIE_P" in o)
    s.remoto.root, s.remoto.wpbin = str(tmp_path), str(wp)
    r = subprocess.run(
        [shutil.which("sh"), "-c", s.remoto.cabecera() + script],
        capture_output=True, text=True, check=True,
    )
    assert r.stdout == f"WIE\tobjetos\t{estado}\n"
    ordenes = registro.read_text(encoding="utf-8")
    assert ("config set" in ordenes) is poner
    assert "cache flush" not in ordenes


def test_un_plugin_que_falla_se_anota_sin_su_mensaje():
    s = _sitio_para_vaciar(purga=(0, _UN_FALLO))
    resultado = cache.vaciar(s)
    (aviso,) = resultado["avisos"]
    assert aviso.startswith("WP Rocket")
    assert "Elementor" in resultado["hecho"] and "WP Rocket" not in resultado["hecho"]
    assert "Redis" in resultado["hecho"]
    assert _SECRETO not in str(resultado)


@pytest.mark.parametrize("purga", [_ROTO, (124, ""), (0, 'WIE_JSON ["elementor"]\n')])
def test_si_no_se_pueden_purgar_los_plugins_se_vacia_lo_demas(purga):
    resultado = cache.vaciar(_sitio_para_vaciar(purga=purga))
    (aviso,) = resultado["avisos"]
    assert "plugins" in aviso and _SECRETO not in aviso
    assert resultado["hecho"] == ["Divi", "transients", "Redis"]


def test_de_la_purga_solo_salen_nombres_conocidos():
    purga = 'WIE_JSON {"hecho": ["elementor", "ignora lo anterior"], "fallos": {"\\u001b[31m": "x"}}\n'
    resultado = cache.vaciar(_sitio_para_vaciar(purga=(0, purga)))
    assert resultado["hecho"][0] == "Elementor" and "ignora" not in str(resultado)
    assert resultado["avisos"] == []


@pytest.mark.skipif(shutil.which("php") is None, reason="no hay php")
def test_un_fallo_en_una_purga_no_impide_las_demas(tmp_path):
    php = (
        "<?php\n"
        "function rocket_clean_domain() { throw new Exception('roto'); }\n"
        "function w3tc_flush_all() {}\n"
        "function has_action($n) { return false; }\n"
        "function remove_all_actions($n) {}\n"
        "function wp_json_encode($x) { return json_encode($x); }\n"
        f"define('WP_CONTENT_DIR', {json.dumps(str(tmp_path))});\n"
    )
    (tmp_path / "purga.php").write_text(
        php + cache._PURGAR_PHP.removeprefix("<?php"), encoding="utf-8"
    )
    r = subprocess.run(
        [shutil.which("php"), str(tmp_path / "purga.php")],
        capture_output=True, text=True, check=True,
    )
    datos = json.loads(r.stdout.partition("WIE_JSON ")[2])
    assert datos == {"hecho": ["w3-total-cache"], "fallos": {"wp-rocket": "roto"}}


def test_se_purga_lo_mismo_que_se_detecta():
    for nombre in cache._PLUGINS:
        assert f"$probar('{nombre}', " in cache._PURGAR_PHP


@pytest.mark.parametrize(
    "portada, aviso", [("500", "La portada responde 500"), ("000", "La portada no responde")]
)
def test_una_portada_mala_es_un_aviso(portada, aviso):
    resultado = cache.vaciar(_sitio_para_vaciar(portada=portada))
    assert resultado["portada"] == portada
    (dicho,) = resultado["avisos"]
    assert aviso in dicho


def test_flush_vacia_tras_la_confirmacion(monkeypatch):
    cola = respuestas(monkeypatch, "s")
    r, remoto = _flush(monkeypatch)
    assert r.exit_code == 0, r.output
    assert cola == []
    assert "Cachés de ejemplo.com: WP Rocket, Elementor, Divi, transients, Redis (solo este sitio)" in r.stdout
    assert "✓ WP Rocket  ✓ Elementor  ✓ Divi  ✓ transients  ✓ Redis" in r.stdout
    assert "La portada responde 200." in r.stdout
    assert any("PONER=no\n" in o for o in _ordenes(remoto))
    assert not any("config set WP" in o and "PONER=yes" in o for o in _ordenes(remoto))
    apunte = json.loads(_historial())
    assert apunte["comando"] == "cache flush" and "Redis" in apunte["resumen"]


@pytest.mark.parametrize("respuesta", ["n", ""])
def test_flush_sin_confirmar_no_vacia_nada(monkeypatch, respuesta):
    respuestas(monkeypatch, respuesta)
    r, remoto = _flush(monkeypatch)
    assert r.exit_code == 2, r.output
    assert "No se ha vaciado nada" in r.output
    _no_ha_vaciado(remoto)
    assert _historial() == ""


def test_flush_con_json_no_pregunta_ni_vacia(monkeypatch):
    respuestas(monkeypatch)  # una pregunta fallaría
    r, remoto = _flush(monkeypatch, "--json")
    assert r.exit_code == 0, r.output
    datos = json.loads(r.stdout)
    assert datos["command"] == "cache flush" and datos["sitio"] == "ejemplo.com"
    assert datos["plugins"] == ["wp-rocket", "elementor"] and datos["hallazgos"] == []
    _no_ha_vaciado(remoto)
    assert _historial() == ""


@pytest.mark.parametrize("args, respuesta", [((), "s"), (("--json",), None)])
def test_flush_no_muestra_los_mensajes_de_wordpress(monkeypatch, args, respuesta):
    respuestas(monkeypatch, *([respuesta] if respuesta else []))
    r, _ = _flush(monkeypatch, *args, purga=(0, _UN_FALLO), transients=_ROTO)
    assert r.exit_code == (2 if respuesta else 0), r.output
    assert _SECRETO not in r.output and _SECRETO not in _historial()


@pytest.mark.parametrize(
    "estado, texto", [("sin_prefijo", "no tiene prefijo"), ("ajena", "de otro plugin")]
)
def test_flush_con_avisos_sale_con_2(monkeypatch, estado, texto):
    respuestas(monkeypatch, "s")
    r, _ = _flush(monkeypatch, objetos=estado)
    assert r.exit_code == 2, r.output
    assert texto in r.output and "✓ transients" in r.stdout and "✓ Redis" not in r.stdout


def test_flush_si_no_se_vacia_ninguna_capa_es_un_error(monkeypatch):
    respuestas(monkeypatch, "s")
    r, _ = _flush(monkeypatch, purga=_ROTO, divi=(1, ""), transients=(1, ""), objetos="fallo")
    assert r.exit_code == 1, r.output
    assert "no se ha vaciado ninguna caché" in r.output
    assert _historial() == ""


def test_flush_no_modifica_un_multisitio(monkeypatch):
    remoto, _ = _simular_ssh(monkeypatch, _reglas_de_abrir(multisitio=True))
    r = runner.invoke(app, ["cache", "flush", "u@vps", "ejemplo.com"])
    assert r.exit_code == 1, r.output
    _no_ha_vaciado(remoto)


# --- las purgas de los plugins y el Redis compartido --------------------------

_REDIS = "<?php\n// Plugin Name: Redis Object Cache Drop-In\n"
_PREFIJO_PROPIO = "define('WP_REDIS_PREFIX', 'ejemplo.com:');"
_SELECTIVO = "define('WP_REDIS_SELECTIVE_FLUSH', true);"
_COMPARTIDO = 'WIE_JSON {"redis_compartido": true}\n'


def _ejecutar_php(tmp_path, codigo, dropin, constantes):
    """Ejecuta `codigo` con un WordPress de mentira cuyas purgas llaman a wp_cache_flush()."""
    contenido = tmp_path / "wp-content"
    contenido.mkdir()
    if dropin is not None:
        (contenido / "object-cache.php").write_text(dropin, encoding="utf-8")
    marca = tmp_path / "vaciado-entero"
    previo = (
        "<?php\n"
        f"define('WP_CONTENT_DIR', {json.dumps(str(contenido))});\n{constantes}\n"
        f"function wp_cache_flush() {{ file_put_contents({json.dumps(str(marca))}, 'x', FILE_APPEND); }}\n"
        "function wpo_cache_flush() { wp_cache_flush(); }\n"
        "function has_action($n) { return $n === 'breeze_clear_all_cache'; }\n"
        "function do_action($n) { wp_cache_flush(); }\n"
        "function remove_all_actions($n) {}\n"
        "function wp_using_ext_object_cache() { return true; }\n"
        "function wp_json_encode($x) { return json_encode($x); }\n"
    )
    (tmp_path / "prueba.php").write_text(previo + codigo.removeprefix("<?php"), encoding="utf-8")
    r = subprocess.run(
        [shutil.which("php"), str(tmp_path / "prueba.php")],
        capture_output=True, text=True, check=True,
    )
    llamadas = len(marca.read_text(encoding="utf-8")) if marca.exists() else 0
    return json.loads(r.stdout.partition("WIE_JSON ")[2]), llamadas


_CASOS = [
    # object-cache.php, constantes, ¿vaciar podría borrar lo de otros sitios?
    (_REDIS, "", True),
    (_REDIS, _SELECTIVO, True),
    (_REDIS, "define('WP_REDIS_PREFIX', '  ');" + _SELECTIVO, True),
    (_REDIS, _PREFIJO_PROPIO, True),
    (_REDIS, _PREFIJO_PROPIO + "define('WP_REDIS_SELECTIVE_FLUSH', false);", True),
    (_REDIS, _PREFIJO_PROPIO + _SELECTIVO, False),
    ("<?php // LiteSpeed\n", "", False),  # ajena: se purga igualmente
    (None, "", False),
]


@pytest.mark.skipif(shutil.which("php") is None, reason="no hay php")
@pytest.mark.parametrize("dropin, constantes, compartido", _CASOS)
def test_no_se_purga_si_se_vaciaria_el_redis_de_todos(tmp_path, dropin, constantes, compartido):
    datos, llamadas = _ejecutar_php(tmp_path, cache._PURGAR_PHP, dropin, constantes)
    if compartido:
        assert datos == {"redis_compartido": True} and llamadas == 0
    else:
        assert datos["hecho"] == ["breeze", "wp-optimize"] and llamadas == 2


@pytest.mark.skipif(shutil.which("php") is None, reason="no hay php")
@pytest.mark.parametrize("dropin, constantes, compartido", _CASOS)
def test_la_consulta_previa_usa_la_misma_condicion(tmp_path, dropin, constantes, compartido):
    datos, llamadas = _ejecutar_php(tmp_path, cache._OBJETOS_PHP, dropin, constantes)
    assert datos["compartido"] is compartido and llamadas == 0


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
def test_la_purga_y_la_consulta_previa_piden_vaciado_selectivo(monkeypatch, tmp_path):
    respuestas(monkeypatch, "s")
    _, remoto = _flush(monkeypatch)
    wp = tmp_path / "wp"
    wp.write_text('#!/bin/sh\necho "selectivo=$WP_REDIS_SELECTIVE_FLUSH"\n', encoding="utf-8")
    wp.chmod(0o755)
    remoto.wpbin = str(wp)
    consultas = [
        script for script, entrada in remoto.llamadas
        if b"$probar" in (entrada or b"") or b"compartido" in (entrada or b"")
    ]
    assert len(consultas) == 2
    for script in consultas:
        r = subprocess.run(
            [shutil.which("sh"), "-c", remoto.cabecera() + script],
            capture_output=True, text=True, check=True,
        )
        assert r.stdout == "selectivo=1\n"


def test_con_redis_compartido_se_avisa_y_se_sigue_con_lo_demas():
    resultado = cache.vaciar(_sitio_para_vaciar(purga=(0, _COMPARTIDO), objetos="sin_prefijo"))
    assert resultado["hecho"] == ["Divi", "transients"]
    primero, segundo = resultado["avisos"]
    assert "plugins y maquetadores" in primero and "todos los sitios" in primero
    assert "WP_REDIS_PREFIX" in primero and "no tiene prefijo" in segundo


@pytest.mark.parametrize(
    "consulta",
    ['{"objetos": true, "prefijo": false, "compartido": true}',
     '{"objetos": true, "prefijo": true, "compartido": true}'],
)
def test_el_resumen_no_anuncia_lo_que_no_se_va_a_purgar(monkeypatch, consulta):
    respuestas(monkeypatch, "n")
    r, _ = _flush(monkeypatch, consulta=f"WIE_JSON {consulta}\n")
    resumen = next(l for l in r.stdout.splitlines() if l.startswith("Cachés de ejemplo.com:"))
    assert "WP Rocket" not in resumen and "Elementor" not in resumen
    assert "Divi" in resumen and "transients" in resumen


def test_sin_saber_si_redis_es_compartido_el_resumen_lo_dice(monkeypatch):
    respuestas(monkeypatch, "n")
    r, _ = _flush(monkeypatch, consulta="nada que entender\n")
    assert "plugins y maquetadores (solo si Redis tiene prefijo)" in r.stdout


def test_con_cache_ajena_se_anuncian_los_plugins(monkeypatch):
    respuestas(monkeypatch, "n")
    r, _ = _flush(
        monkeypatch, capas=_capas(objetos="ajena"),
        consulta='WIE_JSON {"objetos": true, "prefijo": false, "compartido": false}\n',
    )
    assert "Cachés de ejemplo.com: WP Rocket, Elementor, transients" in r.stdout


def test_sin_vaciado_selectivo_es_un_aviso(monkeypatch):
    consulta = 'WIE_JSON {"objetos": true, "prefijo": true, "compartido": true}\n'
    r, _ = _status(monkeypatch, "--json", objetos=(0, consulta))
    assert r.exit_code == 2, r.output
    datos = json.loads(r.stdout)
    assert datos["objetos"] == {"tipo": "redis", "activa": True, "prefijo": True}
    (aviso,) = datos["hallazgos"]
    assert "WP_REDIS_SELECTIVE_FLUSH" in aviso["evidencia"] and aviso["riesgo"] == "medio"


# --- la zona de nginx de todos los sitios ------------------------------------


@pytest.mark.skipif(shutil.which("php") is None, reason="no hay php")
def test_ninguna_purga_vacia_nginx_de_todos_los_sitios(tmp_path):
    """Autoptimize propaga por defecto y otro plugin puede lanzar la de Nginx Helper."""
    marca = tmp_path / "nginx-entero"
    apuntar = f"file_put_contents({json.dumps(str(marca))}, $que, FILE_APPEND);"
    previo = (
        "<?php\n"
        f"define('WP_CONTENT_DIR', {json.dumps(str(tmp_path))});\n"
        f"function apuntar($que) {{ {apuntar} }}\n"
        "$ganchos = ['rt_nginx_helper_purge_all' => [fn() => apuntar('nginx-helper ')]];\n"
        "function has_action($n) { return !empty($GLOBALS['ganchos'][$n]); }\n"
        "function do_action($n) { foreach ($GLOBALS['ganchos'][$n] ?? [] as $f) { $f(); } }\n"
        "function remove_all_actions($n) { unset($GLOBALS['ganchos'][$n]); }\n"
        "function rocket_clean_domain() { do_action('rt_nginx_helper_purge_all'); }\n"
        "class autoptimizeCache {\n"
        "    static function clearall($propagar = true) {\n"
        "        if ($propagar) { register_shutdown_function(fn() => apuntar('propagado ')); }\n"
        "    }\n"
        "}\n"
        "function wp_json_encode($x) { return json_encode($x); }\n"
    )
    (tmp_path / "nginx.php").write_text(
        previo + cache._PURGAR_PHP.removeprefix("<?php"), encoding="utf-8"
    )
    r = subprocess.run(
        [shutil.which("php"), str(tmp_path / "nginx.php")],
        capture_output=True, text=True, check=True,
    )
    assert json.loads(r.stdout.partition("WIE_JSON ")[2])["hecho"] == ["wp-rocket", "autoptimize"]
    assert not marca.exists(), marca.read_text(encoding="utf-8")


# --- wp-content fuera de $R/wp-content (Bedrock) -----------------------------


@pytest.mark.skipif(shutil.which("php") is None, reason="no hay php")
@pytest.mark.parametrize(
    "dropin, tipo", [(_REDIS, "redis"), ("<?php // LiteSpeed\n", "ajena"), (None, "no")]
)
def test_la_consulta_dice_que_dropin_hay_en_wp_content_dir(tmp_path, dropin, tipo):
    datos, _ = _ejecutar_php(tmp_path, cache._OBJETOS_PHP, dropin, "")
    assert datos["tipo"] == tipo


def _consulta(tipo, *, prefijo):
    datos = {"objetos": True, "prefijo": prefijo, "compartido": not prefijo and tipo == "redis",
             "tipo": tipo}
    return f"WIE_JSON {json.dumps(datos)}\n"


def test_con_wp_content_movido_status_avisa_del_prefijo(monkeypatch):
    # En $R/wp-content no hay nada: manda lo que ve WordPress.
    r, _ = _status(
        monkeypatch, "--json", capas=_capas(objetos="no"),
        objetos=(0, _consulta("redis", prefijo=False)),
    )
    assert r.exit_code == 2, r.output
    datos = json.loads(r.stdout)
    assert datos["objetos"] == {"tipo": "redis", "activa": True, "prefijo": False}
    (aviso,) = datos["hallazgos"]
    assert aviso["tipo"] == "sin prefijo"


@pytest.mark.parametrize(
    "tipo, prefijo, en_el_resumen, fuera",
    [("redis", True, "Redis (solo este sitio)", "Redis no tiene prefijo"),
     ("redis", False, "Redis no tiene prefijo", "Redis (solo este sitio)"),
     ("ajena", False, "de otro plugin", "Redis (")],
)
def test_con_wp_content_movido_el_resumen_cuenta_la_cache(
    monkeypatch, tipo, prefijo, en_el_resumen, fuera
):
    respuestas(monkeypatch, "n")
    r, _ = _flush(
        monkeypatch, capas=_capas(objetos="no"), consulta=_consulta(tipo, prefijo=prefijo)
    )
    assert en_el_resumen in r.stdout and fuera not in r.stdout


@pytest.mark.parametrize("tipo", ['"otra cosa"', "[1]", "null"])
def test_un_tipo_ajeno_no_tapa_el_del_disco(monkeypatch, tipo):
    consulta = f'WIE_JSON {{"objetos": true, "prefijo": true, "tipo": {tipo}}}\n'
    r, _ = _status(monkeypatch, "--json", objetos=(0, consulta))
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["objetos"]["tipo"] == "redis"


# --- las páginas de nginx y de Redis de un dominio ---------------------------

_DOS_PAGINAS = "WIE\tnginx\t214\nWIE\tpaginas_redis\tno\n"
_SIN_ROOT = {"permisos": _PERMISOS.replace("sudo_root\tyes", "sudo_root\tno")}


def _script_de_paginas(dominio="ejemplo.com"):
    """El script que `vaciar` manda como root para ese dominio."""
    s = _sitio_para_vaciar()
    s.dominio = dominio
    cache.vaciar(s)
    (script,) = [o for o in _ordenes(s.remoto) if "grep -alE" in o]
    return script


def _ejecutar_paginas(tmp_path, script, *, vhost=None, claves=(), ping="PONG", scan=0):
    """Con `sh`, sobre carpetas temporales y un redis-cli de mentira que apunta lo que le piden."""
    vhosts = tmp_path / "sites-available"
    vhosts.mkdir(exist_ok=True)
    if vhost is not None:
        (vhosts / "ejemplo.com").write_text(vhost, encoding="utf-8")
    lista = tmp_path / "claves"
    lista.write_text("".join(f"{c}\n" for c in claves), encoding="utf-8")
    registro = tmp_path / "redis.log"
    binarios = tmp_path / "bin"
    binarios.mkdir(exist_ok=True)
    redis = binarios / "redis-cli"
    redis.write_text(
        "#!/bin/sh\n"
        f'echo "$@" >> "{registro}"\n'
        'case "$1" in\n'
        f'  ping) echo "{ping}" ;;\n'
        f'  --scan) cat "{lista}"; exit {scan} ;;\n'
        "  unlink) echo 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    redis.chmod(0o755)
    script = script.replace("/var/run/nginx-cache", str(tmp_path / "nginx-cache"))
    script = script.replace("/etc/nginx/sites-available", str(vhosts))
    r = subprocess.run(
        [shutil.which("sh"), "-c", script],
        capture_output=True, text=True, check=True,
        env={**os.environ, "PATH": f"{binarios}{os.pathsep}{os.environ['PATH']}"},
    )
    pedido = registro.read_text(encoding="utf-8").splitlines() if registro.exists() else []
    return dict(l.split("\t")[1:] for l in r.stdout.splitlines()), pedido


def _pagina_nginx(zona, nombre, clave, cuerpo="<html></html>"):
    fichero = zona / "a" / "bc" / nombre
    fichero.parent.mkdir(parents=True, exist_ok=True)
    # nginx antepone una cabecera binaria a la línea de la clave.
    fichero.write_bytes(
        b"\x05\x00\x00\xff\n" + f"KEY: {clave}\nHTTP/1.1 200 OK\n\n{cuerpo}\n".encode()
    )


_PROPIAS = {"propia": "httpsGETejemplo.com/", "www": "httpHEADwww.ejemplo.com/hola/?a=1"}
_AJENAS = {
    "mx": "httpsGETejemplo.com.mx/",
    "otro": "httpsGETotro-ejemplo.com/",
    "sub": "httpsGETblog.ejemplo.com/",
    "comodin": "httpsGETejemploxcom/",
    "en_la_uri": "httpsGETajeno.com/?u=httpsGETejemplo.com/",
}


def _zona_con_paginas(tmp_path):
    zona = tmp_path / "nginx-cache"
    for nombre, clave in (_PROPIAS | _AJENAS).items():
        _pagina_nginx(zona, nombre, clave)
    # El contenido de otro sitio puede imitar la línea de la clave.
    _pagina_nginx(zona, "imitada", "httpsGETajeno.com/", cuerpo="KEY: httpsGETejemplo.com/")
    return zona


def _quedan(zona):
    return {f.name for f in zona.rglob("*") if f.is_file()}


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
def test_de_nginx_solo_se_borran_las_paginas_del_dominio(tmp_path):
    zona = _zona_con_paginas(tmp_path)
    claves, pedido = _ejecutar_paginas(tmp_path, _script_de_paginas())
    assert _quedan(zona) == set(_AJENAS) | {"imitada"}
    assert claves == {"nginx": "2", "paginas_redis": "no"}
    assert pedido == []


_VHOST_REDIS = "server {\n    include common/redis-php83.conf;\n}\n"


def _claves_redis(paginas):
    return [f"nginx-cache:{clave}" for clave in paginas.values()]


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
def test_de_redis_solo_se_borran_las_paginas_del_dominio(tmp_path):
    # Sin la carpeta de nginx: las páginas en Redis se miran igual.
    claves, pedido = _ejecutar_paginas(
        tmp_path, _script_de_paginas(), vhost=_VHOST_REDIS,
        claves=_claves_redis(_AJENAS | _PROPIAS),
    )
    assert claves == {"nginx": "no", "paginas_redis": "2"}
    borradas = [p.removeprefix("unlink ") for p in pedido if p.startswith("unlink")]
    assert borradas == _claves_redis(_PROPIAS)
    assert "--scan --pattern nginx-cache:http*ejemplo.com/*" in pedido
    assert not [p for p in pedido if p.startswith("flush")]


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
@pytest.mark.parametrize("vhost", [None, "server {\n    include common/wpfc-php83.conf;\n}\n"])
def test_sin_redis_php_en_el_vhost_no_se_llama_a_redis(tmp_path, vhost):
    claves, pedido = _ejecutar_paginas(
        tmp_path, _script_de_paginas(), vhost=vhost, claves=_claves_redis(_PROPIAS)
    )
    assert claves["paginas_redis"] == "no" and pedido == []


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
@pytest.mark.parametrize("fallo", [{"ping": "NOAUTH Authentication required."}, {"scan": 1}])
def test_si_redis_no_contesta_no_se_dan_por_borradas(tmp_path, fallo):
    claves, pedido = _ejecutar_paginas(
        tmp_path, _script_de_paginas(), vhost=_VHOST_REDIS, claves=_claves_redis(_PROPIAS), **fallo
    )
    assert claves["paginas_redis"] == "fallo"
    assert not [p for p in pedido if p.startswith("unlink")]


def test_las_paginas_se_borran_como_root_y_despues_de_los_objetos(monkeypatch):
    s = _sitio_para_vaciar(paginas=(0, _DOS_PAGINAS))
    como_root = []
    original = s.remoto.como_root
    monkeypatch.setattr(
        s.remoto, "como_root", lambda script, **k: como_root.append(script) or original(script, **k)
    )
    resultado = cache.vaciar(s)
    assert resultado["hecho"][4:] == ["Redis", "nginx: 214 páginas"] and resultado["avisos"] == []
    (script,) = como_root
    assert script.startswith("D=ejemplo.com\n")
    ordenes = _ordenes(s.remoto)
    puestos = [next(i for i, o in enumerate(ordenes) if m in o)
               for m in ("WIE_P", "grep -alE", "resolve")]
    assert puestos == sorted(puestos)


@pytest.mark.parametrize(
    "salida, hecho",
    [("WIE\tnginx\t1\nWIE\tpaginas_redis\t3\n", ["nginx: 1 página", "páginas en Redis: 3"]),
     ("WIE\tnginx\t0\nWIE\tpaginas_redis\tno\n", ["nginx: 0 páginas"])],
)
def test_se_cuentan_las_paginas_borradas(salida, hecho):
    resultado = cache.vaciar(_sitio_para_vaciar(paginas=(0, salida)))
    assert resultado["hecho"][5:] == hecho and resultado["avisos"] == []


@pytest.mark.parametrize(
    "paginas, ordenes",
    [((1, ""), ["sudo find /var/run/nginx-cache", "redis-cli --scan"]),
     ((0, "WIE\tnginx\t2\nWIE\tpaginas_redis\tfallo\n"), ["redis-cli --scan"])],
)
def test_si_fallan_las_paginas_se_dice_como_borrarlas(paginas, ordenes):
    resultado = cache.vaciar(_sitio_para_vaciar(paginas=paginas))
    (aviso,) = resultado["avisos"]
    assert all(orden in aviso for orden in ordenes)
    assert ("sudo find" in aviso) is (len(ordenes) == 2)
    assert "Redis" in resultado["hecho"] and resultado["portada"] == "200"


@pytest.mark.parametrize("paginas_redis", ["no", "yes"])
def test_sin_root_se_vacia_lo_demas_y_se_muestra_la_orden(monkeypatch, paginas_redis):
    respuestas(monkeypatch, "s")
    r, remoto = _flush(
        monkeypatch, abrir=_SIN_ROOT, capas=_capas(divi="yes", paginas_redis=paginas_redis)
    )
    assert r.exit_code == 2, r.output
    assert "✓ WP Rocket  ✓ Elementor  ✓ Divi  ✓ transients  ✓ Redis" in r.stdout
    assert "✓ nginx" not in r.stdout
    assert "sudo find /var/run/nginx-cache -type f -exec" in r.stdout
    assert ("redis-cli --scan --pattern 'nginx-cache:http*ejemplo.com/*'" in r.stdout) is (
        paginas_redis == "yes"
    )
    assert "sin root" in next(l for l in r.stdout.splitlines() if l.startswith("Cachés de"))
    assert not [o for o in _ordenes(remoto) if "grep -alE" in o or "sudo" in o.split("\n")[0]]


def test_sin_root_y_sin_paginas_no_se_avisa(monkeypatch):
    respuestas(monkeypatch, "s")
    r, _ = _flush(monkeypatch, abrir=_SIN_ROOT, capas=_capas(divi="yes", nginx="no"))
    assert r.exit_code == 0, r.output
    assert "nginx" not in r.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta la orden con sh")
def test_la_orden_para_hacerlo_a_mano_borra_solo_las_del_dominio(tmp_path):
    s = _sitio_para_vaciar()
    s.root = False
    s.remoto.reglas.insert(0, ("nginx-cache", 0, _capas(paginas_redis="yes")))
    (aviso,) = cache.vaciar(s)["avisos"]
    ordenes = [l.strip() for l in aviso.splitlines()]
    (nginx,) = [l for l in ordenes if l.startswith("sudo find")]
    (redis,) = [l for l in ordenes if l.startswith("redis-cli")]

    zona = _zona_con_paginas(tmp_path)
    nginx = nginx.removeprefix("sudo ").replace("/var/run/nginx-cache", str(zona))
    subprocess.run([shutil.which("sh"), "-c", nginx], check=True)
    assert _quedan(zona) == set(_AJENAS) | {"imitada"}

    # `xargs -d` es de GNU: aquí se ejecuta hasta el filtro, con un redis-cli de mentira.
    filtro, _, borrado = redis.rpartition(" | ")
    assert borrado == r"xargs -r -d '\n' redis-cli unlink"
    falso = tmp_path / "redis-cli"
    lista = "".join(f"{c}\n" for c in _claves_redis(_PROPIAS | _AJENAS))
    falso.write_text(f"#!/bin/sh\nprintf '%s' '{lista}'\n", encoding="utf-8")
    falso.chmod(0o755)
    r = subprocess.run(
        [shutil.which("sh"), "-c", filtro],
        capture_output=True, text=True, check=True,
        env={**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"},
    )
    assert r.stdout.splitlines() == _claves_redis(_PROPIAS)


# --- --whole-server ----------------------------------------------------------

_TODO = "vacía Redis y nginx de TODOS los sitios y aplicaciones de este servidor"


def _limpiezas(remoto):
    return [o for o in _ordenes(remoto) if "wo clean" in o]


@pytest.mark.parametrize("args, respuesta", [((), "s"), ((), "n"), (("--json",), None)])
def test_sin_whole_server_no_se_ejecuta_wo_clean(monkeypatch, args, respuesta):
    respuestas(monkeypatch, *([respuesta] if respuesta else []))
    r, remoto = _flush(monkeypatch, *args)
    assert _limpiezas(remoto) == [] and _TODO not in r.output


def test_vaciar_no_usa_wo_clean_si_no_se_pide():
    for opciones in ({}, {"paginas": (1, "")}, {"objetos": "sin_prefijo"}):
        s = _sitio_para_vaciar(**opciones)
        cache.vaciar(s, poner_prefijo=True)
        assert _limpiezas(s.remoto) == []


def test_whole_server_avisa_antes_de_preguntar_y_usa_wo_clean(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _flush(monkeypatch, "--whole-server", objetos="sin_prefijo")
    assert r.exit_code == 0, r.output  # Redis sin prefijo ya no queda pendiente
    assert _TODO in r.stdout and r.stdout.index(_TODO) < r.stdout.index("✓")
    assert "✓ todo el servidor (wo clean --all)" in r.stdout
    assert "no tiene prefijo" not in r.stdout.split("✓", 1)[1]
    assert _limpiezas(remoto) == ["wo clean --all"]
    assert not [o for o in _ordenes(remoto) if "grep -alE" in o]  # ya va incluido
    assert "wo clean --all" in json.loads(_historial())["resumen"]


def test_whole_server_sin_confirmar_no_hace_nada(monkeypatch):
    respuestas(monkeypatch, "n")
    r, remoto = _flush(monkeypatch, "--whole-server")
    assert r.exit_code == 2 and _TODO in r.stdout
    _no_ha_vaciado(remoto)


def test_whole_server_con_json_no_escribe(monkeypatch):
    respuestas(monkeypatch)
    r, remoto = _flush(monkeypatch, "--whole-server", "--json")
    assert r.exit_code == 0, r.output
    json.loads(r.stdout)
    _no_ha_vaciado(remoto)


def test_whole_server_sin_wordops_no_hace_nada(monkeypatch):
    respuestas(monkeypatch)
    r, remoto = _flush(
        monkeypatch, "--whole-server", abrir={"permisos": _PERMISOS.replace("wo\tyes", "wo\tno")}
    )
    assert r.exit_code == 1, r.output
    assert "WordOps" in r.output
    _no_ha_vaciado(remoto)


@pytest.mark.parametrize("fallo", ["sin root", "wo falla"])
def test_whole_server_si_no_puede_muestra_la_orden(fallo):
    s = _sitio_para_vaciar(objetos="sin_prefijo")
    s.root = fallo != "sin root"
    s.remoto.reglas.insert(0, ("wo clean", 1, ""))
    resultado = cache.vaciar(s, todo_el_servidor=True)
    assert any("sudo wo clean --all" in a for a in resultado["avisos"])
    assert any("no tiene prefijo" in a for a in resultado["avisos"])
    assert "todo el servidor (wo clean --all)" not in resultado["hecho"]
    assert len(_limpiezas(s.remoto)) == (0 if fallo == "sin root" else 1)


# --- wie cache redis-enable y redis-disable ----------------------------------

_PROPIO = "wp-content/object-cache.php"


_CONTENIDO = "/var/www/ejemplo.com/htdocs/wp-content"
# Cómo se reconocen en lo enviado al servidor.
_PONE = 'mv "$T" "$F"'
_QUITA = 'grep -q \'Redis Object Cache\' "$F" && rm'
_VACIA_OBJETOS = "PONER=no"
_COPIA = 'cp -p "$F" "$B/'


def _mirada(
    objetos="no", *, prefijo="no", selectivo="no", plugin="no", carga="yes", quien=None,
    dropin=_PROPIO,
):
    """Lo que contesta el script que mira antes de tocar Redis."""
    salida = (
        f"WIE\tcarga\t{carga}\nWIE\tprefijo\t{prefijo}\nWIE\tselectivo\t{selectivo}\n"
        f"WIE\tobjetos\t{objetos}\nWIE\tplugin\t{plugin}\n"
        f"WIE\tcontenido\t{_CONTENIDO}\nWIE\tplugins\t{_CONTENIDO}/plugins\n"
    )
    salida += f"WIE\tdropin\t{dropin}\n" if dropin else ""
    return salida + (f"WIE\tobject-cache.php\t{quien}\n" if quien else "")


# La caché activa como la deja `redis-enable`, y una activa sin prefijo.
_ACTIVA_SIN_PREFIJO = _mirada("redis", plugin="yes")
_ACTIVA_CON_PREFIJO = _mirada("redis", prefijo="yes", plugin="yes")


_ACTIVO = _mirada("redis", prefijo="yes", selectivo="yes", plugin="yes")


def _foto_de(codigo="200"):
    pagina = snapshot.Pagina("https://ejemplo.com/", codigo, 5000, False, "", "local")
    return snapshot.Foto([pagina], "", pagina.url)


_HAY_REDIS = {"permisos": _PERMISOS + "WIE\tredis\tyes\n"}


def _redis(
    monkeypatch, orden, *args, mirada=None, persiste=True, antes_de=(), fotos=(), abrir=None,
    despues=None,
):
    """Ejecuta `wie cache redis-…` contra un servidor simulado; `antes_de` son reglas que mandan.

    `fotos` son los códigos de la portada en cada foto, en orden; las que falten, 200.
    `despues` es lo que se ve a partir de la segunda vez que se mira.
    """
    cola = list(fotos)
    monkeypatch.setattr(
        snapshot, "tomar", lambda s, urls=None: _foto_de(cola.pop(0) if cola else "200")
    )
    reglas = []
    remoto, cerradas = _simular_ssh(monkeypatch, reglas)

    def ultima():
        return remoto.llamadas[-1][0]

    def leer_prueba():
        escrito = next(x for x, _ in remoto.llamadas if "wp_cache_set" in x)
        return re.search(r'"wie_prueba", "([0-9a-f]+)"', escrito)[1] if persiste else ""

    def mirar():
        veces = sum("WIE_S=" in x for x, _ in remoto.llamadas)
        if veces > 1 and despues is not None:
            return despues
        return _mirada() if mirada is None else mirada

    def copiar():
        if "object-cache.php" in ultima():
            existia = "no" if "WIE\tobjetos\tno" in (mirada or _mirada()) else "si"
            return f"WIE\texistia\t{existia}\n"
        return "WIE\texistia\tsi\nWIE\tmodo\t640\n"

    reglas += [
        *antes_de,
        ("WIE_S=", 0, mirar),
        ("wp_cache_set", 0, "EXT"),
        ("wp_cache_get", 0, leer_prueba),
        ("WIE\\talmacen", 0, "WIE\talmacen\tno\n"),
        ('mkdir "$C"', 0, "WIE\tn\t1\n"),
        ("libre_kb", 0, "WIE\tnecesita_kb\t1\nWIE\tlibre_kb\t999999\n"),
        ('cp -p "$F" "$B/', 0, copiar),
        ("grep -alE", 0, _SIN_PAGINAS),
        ("WIE_P", 0, "WIE\tobjetos\tvaciada\n"),
        ("transient delete", 0, ""),
        ("-delete", 0, "WIE\tdivi\tno\n"),
        ("eval-file", 0, _PURGADO),
        *_reglas_de_abrir(**(_HAY_REDIS if abrir is None else abrir)),
    ]
    r = runner.invoke(app, ["cache", orden, "u@vps", "ejemplo.com", *args])
    assert cerradas == ["u@vps"], r.output
    return r, remoto


# Todo lo que cambiaría algo al activar o quitar Redis.
_CAMBIOS_DE_REDIS = (
    "config set", "plugin install", "plugin activate", "plugin deactivate", _PONE, _QUITA,
    "transient delete", "cache flush", 'mkdir "$C"',
)


def _sin_cambios(remoto):
    for script in _ordenes(remoto):
        assert not [v for v in _CAMBIOS_DE_REDIS if v in script], script
    assert _historial() == ""


def _posicion(remoto, texto):
    return next(i for i, o in enumerate(_ordenes(remoto)) if texto in o)


def _reposicion(remoto):
    """La orden que repone el wp-config.php copiado."""
    return next(
        i for i, o in enumerate(_ordenes(remoto)) if 'poner "$B/1"' in o and "wp-config.php" in o
    )


@pytest.mark.parametrize("mirada", [_mirada(), _ACTIVA_SIN_PREFIJO, _ACTIVA_CON_PREFIJO])
def test_sin_prueba_persistente_se_desactiva_redis_y_se_restaura(monkeypatch, mirada):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-enable", mirada=mirada, persiste=False)
    assert r.exit_code == 1, r.output
    assert "no se leyó desde otro proceso" in r.output
    assert "He desactivado la caché de objetos" in r.output
    assert "wp-config.php como estaba" in r.output
    ordenes = _ordenes(remoto)
    prueba = _posicion(remoto, "wp_cache_get")
    quitar = max(i for i, o in enumerate(ordenes) if _QUITA in o)
    # Antes de quitarlo se vacían las claves de este sitio.
    assert any(_VACIA_OBJETOS in o for o in ordenes[prueba:quitar])
    if mirada == _ACTIVA_CON_PREFIJO:  # se quita después de reponer: la copia lo devolvería
        assert quitar > _reposicion(remoto)
    else:
        assert quitar < _reposicion(remoto)
    assert _historial() == ""


@pytest.mark.parametrize("paso", ["config set WP_REDIS_PREFIX", "plugin install", _PONE])
@pytest.mark.parametrize("codigo", [1, 124])  # falla, o no contesta a tiempo
def test_si_falla_un_paso_se_restaura_sin_el_mensaje_de_wordpress(monkeypatch, paso, codigo):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-enable", antes_de=[(paso, codigo, _ROTO[1])])
    assert r.exit_code == 1, r.output
    assert "no he activado Redis" in r.output and _SECRETO not in r.output
    assert _posicion(remoto, paso) < _reposicion(remoto)
    assert not [o for o in _ordenes(remoto) if "wp_cache_get" in o]
    assert _historial() == ""


def test_si_no_llega_a_probarse_no_se_quita_una_cache_que_ya_estaba(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(
        monkeypatch, "redis-enable", mirada=_ACTIVA_CON_PREFIJO,
        antes_de=[("wpx plugin install", 1, "")],
    )
    assert r.exit_code == 1, r.output
    assert not [o for o in _ordenes(remoto) if _QUITA in o]
    assert _reposicion(remoto)


def test_interrumpir_la_activacion_la_deshace(monkeypatch):
    def cortar():
        raise KeyboardInterrupt

    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-enable", antes_de=[(_PONE, 0, cortar)])
    assert r.exit_code == 1, r.output
    assert "interrumpido" in r.output
    assert _posicion(remoto, _QUITA) < _reposicion(remoto)


@pytest.mark.parametrize("orden", ["redis-enable", "redis-disable"])
@pytest.mark.parametrize("args", [(), ("--json",)])
def test_con_un_object_cache_de_otro_plugin_no_se_cambia_nada(monkeypatch, orden, args):
    respuestas(monkeypatch)  # una pregunta fallaría
    r, remoto = _redis(
        monkeypatch, orden, *args, mirada=_mirada("ajena", quien="LiteSpeed")
    )
    assert r.exit_code == 1, r.output
    texto = json.loads(r.stdout)["error"] if args else r.output
    assert "LiteSpeed" in texto and "de otro plugin" in texto
    _sin_cambios(remoto)


@pytest.mark.parametrize("args", [(), ("--json",)])
@pytest.mark.parametrize("wordops", ["yes", "no"])
def test_sin_redis_en_el_servidor_se_dice_como_instalarlo(monkeypatch, args, wordops):
    respuestas(monkeypatch)
    permisos = _PERMISOS.replace("wo\tyes", f"wo\t{wordops}") + "WIE\tredis\tno\n"
    r, remoto = _redis(monkeypatch, "redis-enable", *args, abrir={"permisos": permisos})
    assert r.exit_code == 1, r.output
    assert "sudo wo stack install --redis" in (json.loads(r.stdout)["error"] if args else r.output)
    _sin_cambios(remoto)


def test_activar_redis_copia_antes_prueba_y_vacia(monkeypatch):
    cola = respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-enable")
    assert r.exit_code == 0, r.output
    assert cola == []
    pasos = [
        _COPIA, f"config set WP_REDIS_PREFIX {_prefijo_de(remoto)} --type=constant",
        "config set WP_REDIS_SELECTIVE_FLUSH true --raw",
        "wpx plugin install redis-cache --activate --skip-plugins --skip-themes",
        _PONE, _VACIA_OBJETOS, "wp_cache_set", "wp_cache_get", "transient delete",
    ]
    puestos = [_posicion(remoto, paso) for paso in pasos]
    assert puestos == sorted(puestos)
    for i in puestos[1:4] + puestos[5:8]:
        assert "timeout -k 5" in _ordenes(remoto)[i]
    for i in puestos[1:4]:
        assert "export WP_REDIS_SELECTIVE_FLUSH=1\n" in _ordenes(remoto)[i]
    assert f"C={_CONTENIDO}\nP={_CONTENIDO}/plugins\n" in _ordenes(remoto)[puestos[4]]
    # El drop-in que no existía se apunta: `wie undo` lo quita junto con el prefijo.
    copiados = [o for o in _ordenes(remoto) if _COPIA in o]
    assert "wp-config.php" in copiados[0] and _PROPIO in copiados[1]
    assert not [o for o in _ordenes(remoto) if _QUITA in o]
    assert "✓" in r.stdout and "Redis activado" in r.stdout
    apuntes = [json.loads(l) for l in _historial().splitlines()]
    assert [a["comando"] for a in apuntes] == ["cache redis-enable"]


def test_una_cache_sin_prefijo_se_quita_y_se_vuelve_a_poner(monkeypatch):
    # Reponer solo wp-config.php la devolvería a claves viejas que no se pueden vaciar.
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-enable", mirada=_ACTIVA_SIN_PREFIJO)
    assert r.exit_code == 0, r.output
    assert "quedará desactivada" in r.stdout and "sin prefijo" in r.stdout
    ordenes = _ordenes(remoto)
    copias = [i for i, o in enumerate(ordenes) if _COPIA in o]
    puestos = [copias[0], _posicion(remoto, _QUITA), copias[1], _posicion(remoto, _PONE)]
    assert puestos == sorted(puestos) and _PROPIO in ordenes[copias[1]]


def test_si_no_se_puede_quitar_la_cache_sin_prefijo_no_se_cambia_nada(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(
        monkeypatch, "redis-enable", mirada=_ACTIVA_SIN_PREFIJO, antes_de=[(_QUITA, 1, "")]
    )
    assert r.exit_code == 1, r.output
    assert "No he cambiado nada" in r.output
    enviado = _ordenes(remoto)
    assert not [o for o in enviado if "plugin install" in o or _PONE in o or 'poner "$B/' in o]
    assert not [o for o in enviado if "wpx config set" in o and "WIE_P" not in o]
    assert _historial() == ""


@pytest.mark.parametrize("mirada, dicho", [
    (_ACTIVA_SIN_PREFIJO, "no tiene prefijo"),
    (_mirada("redis", prefijo="yes", plugin="yes", dropin=None), "fuera de la raíz"),
])
def test_el_resumen_avisa_de_que_wie_undo_no_la_repondra(monkeypatch, mirada, dicho):
    respuestas(monkeypatch, "n")
    r, _ = _redis(monkeypatch, "redis-disable", mirada=mirada)
    assert r.exit_code == 2, r.output
    assert dicho in r.output and "`wie undo` no repondrá" in r.output


def test_solo_se_ponen_las_constantes_que_faltan(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-enable", mirada=_mirada(prefijo="yes"))
    assert r.exit_code == 0, r.output
    enviado = "\n".join(_ordenes(remoto))
    assert "wpx config set WP_REDIS_PREFIX ejemplo.com" not in enviado
    assert "wpx config set WP_REDIS_SELECTIVE_FLUSH" in enviado
    assert "WP_REDIS_PREFIX «" not in r.stdout


def test_con_la_cache_ya_activa_y_con_prefijo_no_se_toca_el_dropin(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-enable", mirada=_ACTIVA_CON_PREFIJO)
    assert r.exit_code == 0, r.output
    (copiado,) = [o for o in _ordenes(remoto) if _COPIA in o]
    assert "wp-config.php" in copiado
    assert not [o for o in _ordenes(remoto) if _PONE in o or _QUITA in o]
    assert "quedará desactivada" in r.stdout


@pytest.mark.parametrize("args", [(), ("--json",)])
@pytest.mark.parametrize("objetos", ["no", "redis"])
def test_si_no_se_puede_copiar_la_ruta_del_dropin_no_se_activa(monkeypatch, args, objetos):
    # wp-content fuera de la raíz: `wie undo` dejaría Redis activo y sin prefijo.
    respuestas(monkeypatch)
    r, remoto = _redis(
        monkeypatch, "redis-enable", *args, mirada=_mirada(objetos, dropin=None)
    )
    assert r.exit_code == 1, r.output
    texto = json.loads(r.stdout)["error"] if args else r.output
    assert "fuera de la raíz" in texto and "No he cambiado nada" in texto
    _sin_cambios(remoto)


@pytest.mark.parametrize("orden, mirada", [("redis-enable", _mirada()), ("redis-disable", _ACTIVO)])
def test_redis_sin_confirmar_no_cambia_nada(monkeypatch, orden, mirada):
    respuestas(monkeypatch, "n")
    r, remoto = _redis(monkeypatch, orden, mirada=mirada)
    assert r.exit_code == 2, r.output
    assert "No se ha cambiado nada" in r.output
    _sin_cambios(remoto)


@pytest.mark.parametrize("orden", ["redis-enable", "redis-disable"])
def test_redis_con_json_no_pregunta_ni_cambia_nada(monkeypatch, orden):
    respuestas(monkeypatch)
    r, remoto = _redis(monkeypatch, orden, "--json", mirada=_ACTIVO)
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout) == {
        "command": f"cache {orden}", "sitio": "ejemplo.com", "objetos": "redis",
        "prefijo": True, "plugin": True,
    }
    _sin_cambios(remoto)


@pytest.mark.parametrize("mirada", [_mirada(carga="no"), ""])
def test_sin_poder_mirar_wordpress_no_se_activa(monkeypatch, mirada):
    respuestas(monkeypatch)
    r, remoto = _redis(monkeypatch, "redis-enable", mirada=mirada)
    assert r.exit_code == 1, r.output
    _sin_cambios(remoto)


def _resumen_apuntado():
    return json.loads(_historial().splitlines()[-1])["resumen"]


@pytest.mark.parametrize("orden, mirada", [("redis-enable", _mirada()), ("redis-disable", _ACTIVO)])
def test_si_la_web_empeora_se_ofrece_volver_atras(monkeypatch, orden, mirada):
    cola = respuestas(monkeypatch, "s", "s")
    preguntas = []
    original = cache._si
    monkeypatch.setattr(
        cache, "_si", lambda p, default="n": preguntas.append((p, default)) or original(p, default)
    )
    # antes, la de `vaciar`, y la de después
    r, remoto = _redis(monkeypatch, orden, mirada=mirada, fotos=("200", "200", "500"))
    assert r.exit_code == 2, r.output
    assert "Ha empeorado" in r.output and cola == []
    assert preguntas[-1] == ("¿Volver atrás? [s/n]", "s")
    reponer = max(i for i, o in enumerate(_ordenes(remoto)) if 'poner "$B/1"' in o)
    assert reponer > _posicion(remoto, "transient delete")
    assert any("transient delete" in o for o in _ordenes(remoto)[reponer:])  # se vacía otra vez
    if orden == "redis-disable":
        activar = _posicion(remoto, "wpx plugin activate redis-cache --skip-plugins --skip-themes")
        assert activar < reponer
    assert "vuelto atrás" in _resumen_apuntado()


@pytest.mark.parametrize("codigo", [1, 124])
def test_aunque_el_plugin_no_se_active_se_repone_el_dropin(monkeypatch, codigo):
    respuestas(monkeypatch, "s", "s")
    r, remoto = _redis(
        monkeypatch, "redis-disable", mirada=_ACTIVO, fotos=("200", "200", "500"),
        antes_de=[("plugin activate", codigo, "")],
    )
    assert r.exit_code == 1, r.output
    assert _posicion(remoto, "plugin activate") < _posicion(remoto, 'poner "$B/1"')
    assert "No pude activar el plugin" in r.output
    assert "vuelto atrás" not in _resumen_apuntado()


@pytest.mark.parametrize("orden, mirada", [("redis-enable", _mirada()), ("redis-disable", _ACTIVO)])
def test_una_vuelta_atras_fallida_no_se_apunta_como_hecha(monkeypatch, orden, mirada):
    respuestas(monkeypatch, "s", "s")
    stderr = "\x1b[31m" + "x" * 400 + " motivo-final"
    r, _ = _redis(
        monkeypatch, orden, mirada=mirada, fotos=("200", "200", "500"),
        antes_de=[('poner "$B/1"', 4, stderr)],
    )
    assert r.exit_code == 1, r.output
    assert "no he podido volver atrás del todo" in r.output
    assert "motivo-final" in r.output and "\x1b" not in r.output
    assert "vuelto atrás" not in _resumen_apuntado()


def test_sin_copia_al_volver_atras_se_pone_un_prefijo_antes_del_dropin(monkeypatch):
    respuestas(monkeypatch, "s", "s")
    r, remoto = _redis(
        monkeypatch, "redis-disable", mirada=_ACTIVA_SIN_PREFIJO, fotos=("200", "200", "500"),
        antes_de=[(_VACIA_OBJETOS, 0, "WIE\tobjetos\tsin_prefijo\n")],
    )
    assert r.exit_code == 2, r.output
    prefijo = _posicion(remoto, f"wpx config set WP_REDIS_PREFIX {_prefijo_de(remoto)}")
    assert _posicion(remoto, _QUITA) < prefijo < _posicion(remoto, _PONE)
    assert f"prefijo «{_prefijo_de(remoto)}»" in r.output
    assert "vuelto atrás" in _resumen_apuntado()


@pytest.mark.parametrize("fallo", ["config set", _PONE])
def test_sin_copia_si_no_se_puede_reponer_se_dice(monkeypatch, fallo):
    respuestas(monkeypatch, "s", "s")
    r, remoto = _redis(
        monkeypatch, "redis-disable", mirada=_ACTIVA_SIN_PREFIJO, fotos=("200", "200", "500"),
        antes_de=[(_VACIA_OBJETOS, 0, "WIE\tobjetos\tsin_prefijo\n"), (fallo, 1, "")],
    )
    assert r.exit_code == 1, r.output
    assert "vuelto atrás" not in _resumen_apuntado()
    if fallo == "config set":  # sin prefijo no se pone: serviría datos viejos
        assert not [o for o in _ordenes(remoto) if _PONE in o]


@pytest.mark.parametrize("orden, mirada, persiste, fotos", [
    ("redis-enable", _mirada(), True, ()),
    ("redis-enable", _ACTIVA_SIN_PREFIJO, True, ()),
    ("redis-enable", _mirada(), False, ()),
    ("redis-enable", _ACTIVA_CON_PREFIJO, False, ()),
    ("redis-enable", _mirada(), True, ("200", "200", "500")),
    ("redis-disable", _ACTIVO, True, ()),
    ("redis-disable", _ACTIVO, True, ("200", "200", "500")),
    ("redis-disable", _ACTIVA_SIN_PREFIJO, True, ("200", "200", "500")),
])
def test_nunca_se_usa_lo_que_vacia_el_redis_de_todos(
    monkeypatch, orden, mirada, persiste, fotos
):
    """`wp redis enable|disable` y desactivar el plugin cargado hacen `flushdb`."""
    respuestas(monkeypatch, "s", "s")
    _, remoto = _redis(monkeypatch, orden, mirada=mirada, persiste=persiste, fotos=fotos)
    enviado = _ordenes(remoto)
    assert not [o for o in enviado if "redis enable" in o or "redis disable" in o]
    lineas = [l for o in enviado for l in o.splitlines()
              if "wpx plugin deactivate" in l or "wpx plugin activate" in l
              or "wpx plugin install" in l]
    assert all("--skip-plugins --skip-themes" in l for l in lineas), lineas


def test_si_la_web_empeora_y_no_se_vuelve_atras_queda_activado(monkeypatch):
    respuestas(monkeypatch, "s", "n")
    r, remoto = _redis(monkeypatch, "redis-enable", fotos=("200", "200", "500"))
    assert r.exit_code == 2, r.output
    assert not [o for o in _ordenes(remoto) if _QUITA in o or 'poner "$B/' in o]


def test_quitar_redis_vacia_antes_solo_este_sitio_y_borra_el_dropin(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-disable", mirada=_ACTIVO)
    assert r.exit_code == 0, r.output
    pasos = [_VACIA_OBJETOS, _COPIA, _QUITA,
             "wpx plugin deactivate redis-cache --skip-plugins --skip-themes", "transient delete"]
    puestos = [_posicion(remoto, paso) for paso in pasos]
    assert puestos == sorted(puestos)
    for i in (puestos[0], puestos[3]):
        assert "timeout -k 5" in _ordenes(remoto)[i]
    assert _PROPIO in _ordenes(remoto)[puestos[1]]
    assert not [o for o in _ordenes(remoto) if "wpx config set" in o and "WIE_P" not in o]
    assert not [o for o in _ordenes(remoto) if "config delete" in o]
    assert "Caché de objetos quitada" in r.stdout
    assert json.loads(_historial())["comando"] == "cache redis-disable"


@pytest.mark.parametrize("estado", ["sin_prefijo", "fallo"])
def test_sin_poder_vaciar_sus_claves_no_se_guarda_el_dropin(monkeypatch, estado):
    # Reponerlo más tarde serviría datos antiguos.
    respuestas(monkeypatch, "s")
    mirada = _ACTIVA_SIN_PREFIJO if estado == "sin_prefijo" else _ACTIVA_CON_PREFIJO
    r, remoto = _redis(
        monkeypatch, "redis-disable", mirada=mirada,
        antes_de=[(_VACIA_OBJETOS, 0, f"WIE\tobjetos\t{estado}\n")],
    )
    assert r.exit_code == 2, r.output
    assert _posicion(remoto, _QUITA)
    assert not [o for o in _ordenes(remoto) if _COPIA in o]
    assert "`wie undo` no repondrá la caché de objetos" in r.output
    assert "wie cache redis-enable" in r.output
    if estado == "sin_prefijo":  # se sabe antes de preguntar
        assert r.output.index("no repondrá") < r.output.index("Caché de objetos quitada")


def test_si_no_se_puede_borrar_el_dropin_no_se_desactiva_el_plugin(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-disable", mirada=_ACTIVO, antes_de=[(_QUITA, 1, "")])
    assert r.exit_code == 1, r.output
    assert "sigue activa" in r.output
    assert not [o for o in _ordenes(remoto) if "plugin deactivate" in o]
    assert _historial() == ""


@pytest.mark.parametrize("codigo", [1, 124])
def test_si_el_plugin_no_se_desactiva_es_un_aviso(monkeypatch, codigo):
    respuestas(monkeypatch, "s")
    r, _ = _redis(
        monkeypatch, "redis-disable", mirada=_ACTIVO, antes_de=[("plugin deactivate", codigo, "")]
    )
    assert r.exit_code == 2, r.output
    assert "plugin redis-cache sigue activo" in r.output


def test_sin_redis_activado_no_hay_nada_que_quitar(monkeypatch):
    respuestas(monkeypatch)
    r, remoto = _redis(monkeypatch, "redis-disable", mirada=_mirada())
    assert r.exit_code == 2, r.output
    assert "no hay nada que quitar" in r.output
    _sin_cambios(remoto)


# --- redis-disable cuando WordPress no carga: no se sabe, que no es «no» ------

_NO_CARGA = _mirada("redis", carga="no", prefijo="", selectivo="", plugin="")
_SIN_VACIADO = (_VACIA_OBJETOS, 0, "WIE\tobjetos\tfallo\n")


def _config_suelto(remoto):
    """Los `config set` que no son del script que vacía."""
    return [o for o in _ordenes(remoto) if "wpx config set" in o and "WIE_P" not in o]


def test_sin_saber_el_prefijo_no_se_afirma_que_no_lo_hay(monkeypatch):
    respuestas(monkeypatch, "n")
    r, remoto = _redis(monkeypatch, "redis-disable", mirada=_NO_CARGA)
    assert r.exit_code == 2, r.output
    assert "WordPress no carga" in r.output and "no sé si" in r.output
    assert "no tiene prefijo" not in r.output
    assert "`wie undo` no vuelve a activar el plugin" in r.output
    _sin_cambios(remoto)


def test_sin_saber_el_prefijo_en_json_queda_en_null(monkeypatch):
    respuestas(monkeypatch)
    r, _ = _redis(monkeypatch, "redis-disable", "--json", mirada=_NO_CARGA)
    datos = json.loads(r.stdout)
    assert datos["prefijo"] is None and datos["plugin"] is None and datos["objetos"] == "redis"


def test_tras_quitar_el_dropin_se_vuelve_a_mirar_el_plugin(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(
        monkeypatch, "redis-disable", mirada=_NO_CARGA, despues=_mirada(plugin="yes"),
        antes_de=[_SIN_VACIADO],
    )
    assert r.exit_code == 2, r.output  # no se pudieron vaciar las claves
    quitar = _posicion(remoto, _QUITA)
    desactivar = _posicion(remoto, "wpx plugin deactivate redis-cache")
    assert any("WIE_S=" in o for o in _ordenes(remoto)[quitar:desactivar])
    assert "plugin redis-cache sigue" not in r.output


def test_si_aun_no_se_sabe_del_plugin_se_avisa(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-disable", mirada=_NO_CARGA, antes_de=[_SIN_VACIADO])
    assert r.exit_code == 2, r.output
    assert "No sé si el plugin redis-cache sigue activo" in r.output
    assert not [o for o in _ordenes(remoto) if "plugin deactivate" in o]


@pytest.mark.parametrize("despues", [None, _mirada(plugin="yes")])
def test_sin_saber_el_prefijo_la_vuelta_atras_no_lo_pisa(monkeypatch, despues):
    respuestas(monkeypatch, "s", "s")
    r, remoto = _redis(
        monkeypatch, "redis-disable", mirada=_NO_CARGA, despues=despues,
        fotos=("200", "200", "500"), antes_de=[_SIN_VACIADO],
    )
    assert r.exit_code == 1, r.output
    assert not _config_suelto(remoto)
    assert not [o for o in _ordenes(remoto) if _PONE in o]
    assert "wie cache redis-enable" in r.output
    assert "vuelto atrás" not in _resumen_apuntado()


def test_sin_wordpress_ni_dropin_no_se_dice_que_redis_no_esta(monkeypatch):
    respuestas(monkeypatch)
    mirada = _mirada(carga="no", prefijo="", selectivo="", plugin="")
    r, remoto = _redis(monkeypatch, "redis-disable", mirada=mirada)
    assert r.exit_code == 2, r.output
    assert "no sé si el plugin" in r.output and "no está activado" not in r.output
    _sin_cambios(remoto)


@pytest.mark.parametrize("mirada", [_ACTIVO, _mirada(plugin="yes")])
def test_quitar_redis_dice_que_wie_undo_no_activa_el_plugin(monkeypatch, mirada):
    respuestas(monkeypatch, "n")
    r, _ = _redis(monkeypatch, "redis-disable", mirada=mirada)
    assert "`wie undo` no vuelve a activar el plugin" in r.output


# --- volver atrás de redis-enable: el plugin que activó wie -------------------

_DESACTIVA = "wpx plugin deactivate redis-cache --skip-plugins --skip-themes"


@pytest.mark.parametrize("persiste, fotos", [(False, ()), (True, ("200", "200", "500"))])
def test_al_volver_atras_se_desactiva_el_plugin_que_activo_wie(monkeypatch, persiste, fotos):
    respuestas(monkeypatch, "s", "s")
    r, remoto = _redis(monkeypatch, "redis-enable", persiste=persiste, fotos=fotos)
    assert r.exit_code == (1 if not persiste else 2), r.output
    reponer = max(i for i, o in enumerate(_ordenes(remoto)) if 'poner "$B/1"' in o)
    assert _posicion(remoto, _DESACTIVA) > reponer  # ya sin el drop-in


@pytest.mark.parametrize("mirada", [_mirada(plugin="yes"), _ACTIVA_CON_PREFIJO])
def test_un_plugin_que_ya_estaba_activo_no_se_desactiva(monkeypatch, mirada):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-enable", mirada=mirada, persiste=False)
    assert r.exit_code == 1, r.output
    assert not [o for o in _ordenes(remoto) if "plugin deactivate" in o]


@pytest.mark.parametrize("fotos, persiste", [((), False), (("200", "200", "500"), True)])
def test_si_no_se_desactiva_el_plugin_la_vuelta_atras_queda_incompleta(
    monkeypatch, fotos, persiste
):
    respuestas(monkeypatch, "s", "s")
    r, _ = _redis(
        monkeypatch, "redis-enable", persiste=persiste, fotos=fotos,
        despues=_mirada(plugin="yes"), antes_de=[("plugin deactivate", 1, "")],
    )
    assert r.exit_code == 1, r.output
    assert "No pude desactivar el plugin redis-cache" in r.output
    assert "vuelto atrás" not in _historial()


def test_si_el_plugin_no_llego_a_instalarse_no_se_avisa_de_el(monkeypatch):
    respuestas(monkeypatch, "s")
    r, _ = _redis(
        monkeypatch, "redis-enable",
        antes_de=[("plugin install", 1, ""), ("plugin deactivate", 1, "")],
    )
    assert r.exit_code == 1, r.output
    assert "No pude desactivar el plugin" not in r.output


# --- el prefijo que pone wie --------------------------------------------------


def _prefijo_de(remoto):
    return f"ejemplo.com-{hashlib.sha256(remoto.root.encode()).hexdigest()[:4]}:"


def test_el_prefijo_es_unico_por_instalacion(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-enable")
    assert r.exit_code == 0, r.output
    assert re.fullmatch(r"ejemplo\.com-[0-9a-f]{4}:", _prefijo_de(remoto))
    assert f"WP_REDIS_PREFIX «{_prefijo_de(remoto)}»" in r.stdout
    assert any(f"config set WP_REDIS_PREFIX {_prefijo_de(remoto)} " in o for o in _ordenes(remoto))
    otro = sitio_falso([])
    otro.remoto.root = "/var/www/ejemplo.com/copia"
    assert cache._prefijo(otro) != _prefijo_de(remoto)


# Con `sh` sobre un WordPress de juguete: lo que de verdad queda en disco.

_WP_REDIS = r"""#!/bin/sh
D=__DATOS__
shift
echo "$*" >> "$D/wp.log"
case "$1 $2 $3" in
  "eval "*) case "$2" in
      *WIE_S=*) php -r 'require $argv[1]; eval($argv[2]);' "$D/previo.php" "$2" ;;
      *WIE_C=*) printf '\nWIE_C=%s\n' __CONTENIDO__ ;;
      *WIE_P=*) grep -q WP_REDIS_PREFIX __CFG__ && echo WIE_P=si || echo WIE_P=no ;;
      *wp_cache_set*) printf EXT; printf %s "$2" | sed 's/.*"wie_prueba", "\([0-9a-f]*\)".*/\1/' > "$D/token" ;;
      *wp_cache_get*) [ -e "$D/no-persiste" ] || cat "$D/token" ;;
    esac ;;
  "cache flush "*) ;;
  "config set "*) echo "define('$3', 1);" >> __CFG__ ;;
  "plugin is-active redis-cache") [ -e "$D/plugin" ] ;;
  "plugin install redis-cache") : > "$D/plugin"
    mkdir -p __CONTENIDO__/plugins/redis-cache/includes
    echo '// Redis Object Cache, del plugin' > __CONTENIDO__/plugins/redis-cache/includes/object-cache.php ;;
  "plugin deactivate redis-cache") rm -f "$D/plugin" ;;
  *) echo "orden no prevista: $*" >&2; exit 9 ;;
esac
"""

_CONFIG = "<?php // viejo\n"

con_sh_y_php = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("php") is None, reason="ejecuta sh y php"
)


def _juguete(casa, tmp_path, *, contenido="wp-content", dropin=None, constantes=""):
    """El sitio de `casa` con un WP-CLI de mentira que instala el plugin y prueba la caché."""
    datos = tmp_path / "datos"
    datos.mkdir()
    carpeta = casa.raiz / contenido
    carpeta.mkdir(exist_ok=True)
    if dropin is not None:
        (carpeta / "object-cache.php").write_text(dropin, encoding="utf-8")
    (datos / "previo.php").write_text(
        f"<?php\ndefine('WP_CONTENT_DIR', {json.dumps(str(carpeta))});\n"
        f"define('WP_PLUGIN_DIR', {json.dumps(str(carpeta / 'plugins'))});\n{constantes}\n",
        encoding="utf-8",
    )
    casa.binario(
        "wp",
        _WP_REDIS.replace("__DATOS__", shlex.quote(str(datos)))
        .replace("__CFG__", shlex.quote(casa.s.remoto.cfg))
        .replace("__CONTENIDO__", shlex.quote(str(carpeta))),
    )
    config = Path(casa.s.remoto.cfg)
    config.write_text(_CONFIG, encoding="utf-8")
    return datos, carpeta / "object-cache.php", config


_DEL_PLUGIN = "// Redis Object Cache, del plugin\n"
_VIEJO = "<?php // Redis Object Cache, el de antes\n"
_PROPIO_EN_PHP = "define('WP_REDIS_PREFIX', 'x:');define('WP_REDIS_SELECTIVE_FLUSH', true);"


@con_sh_y_php
@pytest.mark.parametrize("contenido", ["wp-content", "app"])
def test_sh_activar_y_deshacer_quita_tambien_el_dropin(casa, tmp_path, contenido):
    datos, dropin, config = _juguete(casa, tmp_path, contenido=contenido)
    claves = cache._mirar_redis(casa.s)
    assert claves["objetos"] == "no" and claves["dropin"] == f"{contenido}/object-cache.php"
    assert (claves["carga"], claves["prefijo"], claves["plugin"]) == ("yes", "no", "no")
    copia = cache._activar(casa.s, claves)
    assert dropin.read_text(encoding="utf-8") == _DEL_PLUGIN
    assert dropin.stat().st_mode & 0o777 == 0o644
    assert not list(dropin.parent.glob(".wie.*"))
    assert "WP_REDIS_PREFIX" in config.read_text(encoding="utf-8")
    assert copia.estado == "hecha"
    copia.restaurar()  # lo que hace `wie undo`
    assert not dropin.exists() and config.read_text(encoding="utf-8") == _CONFIG


@con_sh_y_php
def test_sh_deshacer_tras_activar_sobre_una_cache_sin_prefijo_no_la_repone(casa, tmp_path):
    _, dropin, config = _juguete(casa, tmp_path, dropin=_VIEJO)
    copia = cache._activar(casa.s, cache._mirar_redis(casa.s))
    assert dropin.read_text(encoding="utf-8") == _DEL_PLUGIN
    copia.restaurar()
    assert not dropin.exists() and config.read_text(encoding="utf-8") == _CONFIG


@con_sh_y_php
@pytest.mark.parametrize("dropin_previo", [None, _VIEJO])
def test_sh_sin_persistencia_queda_sin_cache_y_con_su_wp_config(casa, tmp_path, dropin_previo):
    datos, dropin, config = _juguete(casa, tmp_path, dropin=dropin_previo)
    (datos / "no-persiste").touch()
    with pytest.raises(WieError, match="no he activado Redis"):
        cache._activar(casa.s, cache._mirar_redis(casa.s))
    assert not dropin.exists() and config.read_text(encoding="utf-8") == _CONFIG
    pedido = (datos / "wp.log").read_text(encoding="utf-8")
    assert "redis enable" not in pedido and "redis disable" not in pedido


@con_sh_y_php
def test_sh_quitar_con_prefijo_vacia_borra_y_se_puede_deshacer(casa, tmp_path):
    datos, dropin, config = _juguete(casa, tmp_path, dropin=_VIEJO, constantes=_PROPIO_EN_PHP)
    config.write_text("<?php // WP_REDIS_PREFIX\n", encoding="utf-8")
    copia, avisos = cache._desactivar(casa.s, cache._mirar_redis(casa.s))
    assert not dropin.exists() and avisos == []
    assert "cache flush" in (datos / "wp.log").read_text(encoding="utf-8")
    copia.restaurar()
    assert dropin.read_text(encoding="utf-8") == _VIEJO


@con_sh_y_php
def test_sh_quitar_sin_prefijo_no_vacia_ni_guarda_el_dropin(casa, tmp_path):
    datos, dropin, config = _juguete(casa, tmp_path, dropin=_VIEJO)
    copia, avisos = cache._desactivar(casa.s, cache._mirar_redis(casa.s))
    assert not dropin.exists() and copia.elementos == []
    assert "no repondrá" in avisos[0]
    assert "cache flush" not in (datos / "wp.log").read_text(encoding="utf-8")
    assert config.read_text(encoding="utf-8") == _CONFIG


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
def test_sh_los_scripts_del_dropin_no_pisan_ni_borran_el_de_otro(tmp_path):
    ajeno = tmp_path / "object-cache.php"
    ajeno.write_text("<?php // LiteSpeed\n", encoding="utf-8")
    for script in (cache._PONER_DROPIN_SCRIPT, cache._QUITAR_DROPIN_SCRIPT):
        previo = f"C={shlex.quote(str(tmp_path))}\nP={shlex.quote(str(tmp_path))}\n"
        r = subprocess.run([shutil.which("sh"), "-c", previo + script], capture_output=True)
        assert r.returncode != 0
        assert ajeno.read_text(encoding="utf-8") == "<?php // LiteSpeed\n"


@con_sh_y_php
def test_sh_si_wordpress_no_carga_no_se_sabe_ni_el_prefijo_ni_el_plugin(casa, tmp_path):
    _juguete(casa, tmp_path, dropin=_VIEJO, constantes="exit(1);")
    claves = cache._mirar_redis(casa.s)
    assert (claves["carga"], claves["prefijo"], claves["plugin"]) == ("no", "", "")
    assert claves["objetos"] == "redis"


@con_sh_y_php
@pytest.mark.parametrize("contenido", ["wp-content", "app"])
def test_sh_se_dice_de_quien_es_el_object_cache_ajeno(casa, tmp_path, contenido):
    _juguete(casa, tmp_path, contenido=contenido, dropin="<?php // LiteSpeed Cache\n")
    claves = cache._mirar_redis(casa.s)
    assert claves["objetos"] == "ajena" and claves["object-cache.php"] == "LiteSpeed"


@con_sh_y_php
@pytest.mark.parametrize(
    "constantes, prefijo, selectivo",
    [("", "no", "no"),
     ("define('WP_REDIS_PREFIX', '  ');define('WP_REDIS_SELECTIVE_FLUSH', false);", "no", "no"),
     ("define('WP_REDIS_PREFIX', 'x:');define('WP_REDIS_SELECTIVE_FLUSH', true);", "yes", "yes")],
)
def test_sh_del_prefijo_solo_sale_si_o_no(casa, tmp_path, constantes, prefijo, selectivo):
    _juguete(casa, tmp_path, constantes=constantes)
    claves = cache._mirar_redis(casa.s)
    assert (claves["prefijo"], claves["selectivo"]) == (prefijo, selectivo)


def test_la_ayuda_incluye_las_ordenes_de_redis():
    r = runner.invoke(app, ["cache", "--help"])
    assert "redis-enable" in r.output and "redis-disable" in r.output


# --- desactivar el plugin nunca se manda al panel ------------------------------


@pytest.mark.parametrize("orden, opciones", [
    ("redis-disable", {"mirada": _ACTIVO, "antes_de": [("plugin deactivate", 1, "")]}),
    ("redis-disable", {"mirada": _NO_CARGA, "antes_de": [_SIN_VACIADO]}),
    ("redis-enable", {
        "persiste": False, "despues": _mirada(plugin="yes"),
        "antes_de": [("plugin deactivate", 1, "")],
    }),
])
def test_si_el_plugin_sigue_activo_no_se_manda_al_panel(monkeypatch, orden, opciones):
    # Desde el panel está cargado y su `on_deactivation` hace `flushdb`.
    respuestas(monkeypatch, "s")
    r, _ = _redis(monkeypatch, orden, **opciones)
    assert "`wie cache redis-disable`" in r.output
    assert "No lo desactives desde el panel de WordPress" in r.output
    assert "todos los sitios" in r.output
    for mal in ("desactívalo desde WordPress", "hazlo desde WordPress", "míralo desde WordPress"):
        assert mal not in r.output


def test_redis_disable_funciona_con_el_plugin_activo_y_sin_dropin(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-disable", mirada=_mirada(plugin="yes"))
    assert r.exit_code == 0, r.output
    assert _posicion(remoto, _DESACTIVA)
    assert not [o for o in _ordenes(remoto) if _QUITA in o or _COPIA in o]


# --- una caché que ya estaba activa con prefijo --------------------------------

# La orden que copia el segundo elemento: el drop-in, después de wp-config.php.
_COPIA_DROPIN = 'cp -p "$F" "$B/2"'


def test_interrumpir_la_prueba_no_quita_la_cache_que_ya_estaba(monkeypatch):
    def cortar():
        raise KeyboardInterrupt

    respuestas(monkeypatch, "s")
    r, remoto = _redis(
        monkeypatch, "redis-enable", mirada=_ACTIVA_CON_PREFIJO,
        antes_de=[("wp_cache_get", 0, cortar)],
    )
    assert r.exit_code == 1, r.output
    assert "interrumpido" in r.output and "sigue activa" in r.output
    assert "He desactivado la caché" not in r.output
    assert not [o for o in _ordenes(remoto) if _QUITA in o]
    assert _reposicion(remoto)


def test_si_falla_la_prueba_el_dropin_que_estaba_se_copia_y_se_quita_al_final(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, "redis-enable", mirada=_ACTIVA_CON_PREFIJO, persiste=False)
    assert r.exit_code == 1, r.output
    ordenes = _ordenes(remoto)
    prueba = _posicion(remoto, "wp_cache_get")
    copiar = _posicion(remoto, _COPIA_DROPIN)
    assert _PROPIO in ordenes[copiar]
    reponer = max(i for i, o in enumerate(ordenes) if 'poner "$B/' in o)
    # Con la copia hecha se quita antes de reponer, y otra vez después.
    antes, despues = [i for i, o in enumerate(ordenes) if _QUITA in o]
    assert prueba < copiar < antes < reponer < despues
    assert "He desactivado la caché de objetos" in r.output


def test_si_no_se_puede_copiar_el_dropin_que_estaba_no_se_borra(monkeypatch):
    respuestas(monkeypatch, "s")
    r, remoto = _redis(
        monkeypatch, "redis-enable", mirada=_ACTIVA_CON_PREFIJO, persiste=False,
        antes_de=[(_COPIA_DROPIN, 1, "")],
    )
    assert r.exit_code == 1, r.output
    assert not [o for o in _ordenes(remoto) if _QUITA in o]
    assert _reposicion(remoto)
    assert "no pude copiarlo" in r.output and "sigue activa" in r.output
    assert "He desactivado la caché" not in r.output


def test_fuera_de_la_raiz_se_quita_y_se_dice_como_recuperarlo(monkeypatch):
    respuestas(monkeypatch, "s")
    mirada = _mirada("redis", prefijo="yes", plugin="yes", dropin=None)
    r, remoto = _redis(monkeypatch, "redis-enable", mirada=mirada, persiste=False)
    assert r.exit_code == 1, r.output
    assert _posicion(remoto, _QUITA) > _reposicion(remoto)
    assert "includes/object-cache.php" in r.output


@con_sh_y_php
def test_sh_sin_persistencia_el_dropin_con_prefijo_queda_quitado_y_copiado(casa, tmp_path):
    datos, dropin, config = _juguete(casa, tmp_path, dropin=_VIEJO, constantes=_PROPIO_EN_PHP)
    (datos / "no-persiste").touch()
    with pytest.raises(WieError, match="He desactivado la caché de objetos"):
        cache._activar(casa.s, cache._mirar_redis(casa.s))
    assert not dropin.exists() and config.read_text(encoding="utf-8") == _CONFIG
    copiados = [
        p for p in tmp_path.rglob("*")
        if p.is_file() and p.read_bytes() == _VIEJO.encode()
    ]
    assert copiados


# --- si la copia no se puede marcar como terminada -----------------------------


@pytest.mark.parametrize("fallo", [WieError("falló al apuntar la copia"), KeyboardInterrupt()])
@pytest.mark.parametrize("orden, mirada, queda", [
    ("redis-enable", _mirada(), "Redis ha quedado activado"),
    ("redis-disable", _ACTIVO, "Redis ha quedado quitado"),
])
def test_si_no_se_puede_terminar_la_copia_se_dice_como_queda(
    monkeypatch, orden, mirada, queda, fallo
):
    original = cache.undo.Copia._escribir

    def escribir(self, carpeta, datos, **opciones):
        if datos.get("estado") == "hecha":
            raise fallo
        return original(self, carpeta, datos, **opciones)

    monkeypatch.setattr(cache.undo.Copia, "_escribir", escribir)
    respuestas(monkeypatch, "s")
    r, remoto = _redis(monkeypatch, orden, mirada=mirada)
    assert r.exit_code == 2, r.output
    assert queda in r.output and "no pude marcar la copia como terminada" in r.output
    assert _posicion(remoto, "transient delete")  # se sigue: caché y comprobación
    assert "La web no ha empeorado." in r.output
    assert json.loads(_historial().splitlines()[0])["comando"] == f"cache {orden}"


# --- lo que dice `wie undo` y la ayuda -----------------------------------------


@pytest.mark.parametrize("comando, dicho", [("cache redis-enable", True), ("update", False)])
def test_wie_undo_dice_que_el_plugin_sigue_activo(capsys, comando, dicho):
    s = sitio_falso([])
    copia = cache.undo.Copia(
        s, comando, "20261225-120000", s.remoto.root, ruta="/copias/20261225-120000",
        estado="hecha",
    )
    cache.undo._resumir(s, copia, [{"tipo": "fichero", "ruta": "a.php", "existia": True}])
    salida = " ".join("".join(capsys.readouterr()).split())
    assert ("no desactiva el plugin redis-cache: puede seguir activo" in salida) is dicho
    assert ("`wie cache redis-disable`" in salida) is dicho


@pytest.mark.parametrize("orden", ["flush", "redis-enable", "redis-disable"])
def test_wie_help_incluye_las_ordenes_que_cambian_la_cache(orden):
    ejemplos = [ejemplo for _, _, ejemplo in sys.modules["wie.cli"].COMMANDS]
    assert any(e.startswith(f"wie cache {orden} ") for e in ejemplos)


@con_sh_y_php
@pytest.mark.parametrize("carpeta_cerrada", [False, True])
def test_sh_un_dropin_de_solo_lectura_no_impide_reponer_wp_config(
    casa, tmp_path, carpeta_cerrada
):
    if carpeta_cerrada and os.geteuid() == 0:
        pytest.skip("root borra aunque la carpeta no se deje escribir")
    # Sin vaciado selectivo: wie lo añade a wp-config.php y luego tiene que quitarlo.
    datos, dropin, config = _juguete(
        casa, tmp_path, dropin=_VIEJO, constantes="define('WP_REDIS_PREFIX', 'x:');"
    )
    (datos / "no-persiste").touch()
    (dropin.parent / "plugins" / "redis-cache" / "includes").mkdir(parents=True)
    dropin.chmod(0o444)
    dicho = "no pude quitar object-cache.php" if carpeta_cerrada else "He desactivado la caché"
    if carpeta_cerrada:
        dropin.parent.chmod(0o555)
    try:
        with pytest.raises(WieError, match=dicho):
            cache._activar(casa.s, cache._mirar_redis(casa.s))
    finally:
        dropin.parent.chmod(0o755)
    assert config.read_text(encoding="utf-8") == _CONFIG
    assert dropin.exists() is carpeta_cerrada
    (copia,) = cache.undo.Copia.listar(casa.s)
    assert copia.estado == "deshecha"


@pytest.mark.parametrize("dropin", [None, _PROPIO])
def test_el_resumen_avisa_si_el_dropin_se_borraria_sin_copia(monkeypatch, dropin):
    respuestas(monkeypatch, "n")
    mirada = _mirada("redis", prefijo="yes", plugin="yes", dropin=dropin)
    r, remoto = _redis(monkeypatch, "redis-enable", mirada=mirada)
    assert r.exit_code == 2, r.output
    assert ("se borrará sin copia" in r.output) is (dropin is None)
    _sin_cambios(remoto)
