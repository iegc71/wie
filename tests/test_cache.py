"""Cachés de un sitio: nada se conecta a un servidor."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falsos import sitio_falso  # antes que wie.cache
from test_session import _reglas as _reglas_de_abrir, _simular_ssh
import wie.cache as cache
from wie.cli import app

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
