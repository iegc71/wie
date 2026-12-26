"""Inspector de WordPress: nada se conecta; los scripts se ejecutan en un `sh` local.

`wp` es un script falso que contesta como WP-CLI 2.12.
"""

import http.client
import io
import json
import shutil
import subprocess
import sys
import urllib.error
from datetime import date
from pathlib import Path

import pytest

from falsos import sitio_falso  # antes que wie.check
import wie.check as check
import wie.inspectors as inspectors
from wie.inspectors import php, server, web, wordpress
from wie.session import WieError

_HOY = date(2026, 12, 25)
_SH = pytest.mark.skipif(sys.platform == "win32", reason="ejecuta los scripts con sh")
_PHP = shutil.which("php")

@pytest.fixture(autouse=True)
def sin_red(monkeypatch):
    """wordpress.org no contesta salvo que el test diga otra cosa.

    Las vulnerabilidades se prueban en `test_vulnerabilities.py`: aquí no se consultan.
    """
    monkeypatch.setattr(wordpress.vulnerabilities, "consultar", lambda tipo, slugs: {})
    pedidas = []

    def urlopen(peticion, timeout=None):
        pedidas.append((peticion, timeout))
        raise urllib.error.URLError("sin red")

    monkeypatch.setattr(wordpress.urllib.request, "urlopen", urlopen)
    return pedidas


_RETIRADO = {"error": "closed", "name": "Display Widgets", "slug": "display-widgets"}
_NO_ESTA = {"error": "Plugin not found."}


def _api(monkeypatch, fichas, codigo=404):
    """La API de wordpress.org: `fichas` es {slug: ficha}; los errores, con `codigo`."""
    pedidas = []

    def urlopen(peticion, timeout=None):
        pedidas.append((peticion, timeout))
        ficha = fichas[peticion.full_url.rpartition("=")[2]]
        cuerpo = ficha if isinstance(ficha, bytes) else json.dumps(ficha).encode()
        if codigo != 200 and (isinstance(ficha, bytes) or "error" in ficha):
            raise urllib.error.HTTPError(
                peticion.full_url, codigo, "mal", {}, io.BytesIO(cuerpo)
            )
        return io.BytesIO(cuerpo)

    monkeypatch.setattr(wordpress.urllib.request, "urlopen", urlopen)
    return pedidas


_WP = r"""#!/bin/sh
printf '%s\n' "$*" >> "$D/llamadas"
case " $* " in *" --skip-plugins --skip-themes "*) ;; *) echo 'Error: sin --skip' >&2; exit 9;; esac
case "$*" in
  *"core check-update"*) k=nucleo;;
  *"plugin list"*) k=plugins;;
  *"theme list"*wporg_status*) echo 'Error: Invalid field: wporg_status.' >&2; exit 1;;
  *"theme list"*) k=temas;;
  *"core verify-checksums"*) k=verify_nucleo;;
  *"plugin verify-checksums"*) k=verify_plugins;;
  *"eval-file -"*)
    if [ -f "$D/ajustes.php" ]; then cat "$D/ajustes.php" - | "$PHPBIN"; exit; fi
    k=ajustes;;
  *) echo "Error: orden inesperada: $*" >&2; exit 9;;
esac
cat "$D/$k.err" >&2
cat "$D/$k.out"
exit "$(cat "$D/$k.code")"
"""


def _plugin(nombre="akismet", **cambios):
    plugin = {
        "name": nombre, "title": nombre.title(), "status": "active", "version": "1.0",
        "update": "none", "update_version": "", "requires_php": "7.4", "wporg_status": "active",
    }
    plugin.update(cambios)
    return plugin


def _tema(nombre="twentytwentyfive", **cambios):
    tema = _plugin(nombre, **cambios)
    del tema["wporg_status"]
    return tema


_AJUSTES = {"blog_public": "1", "debug": False, "debug_display": True, "administradores": 1}


def _respuestas():
    """Lo que dice WP-CLI de un sitio sin nada que contar: (salida, errores, código)."""
    return {
        "nucleo": ("[]", "", 0),
        "plugins": (json.dumps([_plugin()]), "", 0),
        "temas": (json.dumps([_tema()]), "", 0),
        "verify_nucleo": ("Success: WordPress installation verifies against checksums.\n", "", 0),
        "verify_plugins": ("Success: Verified 1 of 1 plugins.\n", "", 0),
        "ajustes": (f"WIE_JSON {json.dumps(_AJUSTES)}\n", "", 0),
    }


def _ajustes(**cambios):
    return (f"WIE_JSON {json.dumps({**_AJUSTES, **cambios})}\n", "", 0)


def _ejecutar(tmp_path, *, subidos=None, cortar=None, extra_bin=None, **respuestas):
    """Un sitio en `tmp_path` cuyos scripts se ejecutan de verdad.

    `subidos` es {ruta dentro de uploads: bytes}. `cortar(script)` puede devolver
    (código, salida, errores) o «tiempo» para simular un fallo de SSH.
    """
    datos = tmp_path / "wp"
    datos.mkdir(exist_ok=True)
    for clave, (salida, errores, codigo) in {**_respuestas(), **respuestas}.items():
        (datos / f"{clave}.out").write_text(salida)
        (datos / f"{clave}.err").write_text(errores)
        (datos / f"{clave}.code").write_text(str(codigo))
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    for nombre, cuerpo in {"wp": _WP, **(extra_bin or {})}.items():
        (bin_ / nombre).write_text(cuerpo)
        (bin_ / nombre).chmod(0o755)
    raiz = tmp_path / "htdocs"
    raiz.mkdir(exist_ok=True)
    for ruta, contenido in (subidos or {}).items():
        fichero = raiz / "wp-content" / "uploads" / ruta
        fichero.parent.mkdir(parents=True, exist_ok=True)
        fichero.write_bytes(contenido)

    s = sitio_falso([])
    s.remoto.root = str(raiz)
    s.remoto.wpbin = str(bin_ / "wp")
    enviados = []

    def run(script, *, entrada=None, como_dueno=True, sitio=True, timeout=None):
        enviados.append((script, {"como_dueno": como_dueno, "sitio": sitio, "timeout": timeout}))
        if cortar is not None and (fallo := cortar(script)) is not None:
            if fallo == "tiempo":
                raise WieError("el VPS tardó demasiado en responder.")
            return subprocess.CompletedProcess([], *fallo)
        local = (s.remoto.cabecera() if sitio else "") + script
        r = subprocess.run(
            [shutil.which("sh"), "-c", local],
            env={"PATH": f"{bin_}:/usr/bin:/bin", "D": str(datos), "PHPBIN": _PHP or ""},
            input=entrada or b"", capture_output=True, check=False,
        )
        return subprocess.CompletedProcess(
            [], r.returncode, r.stdout.decode(), r.stderr.decode()
        )

    def como_root(script, **kwargs):
        raise AssertionError("nada de WordPress se ejecuta como root")

    s.remoto.run = run
    s.remoto.como_root = como_root
    return s, enviados


def _recoger(tmp_path, **opciones):
    s, _ = _ejecutar(tmp_path, **opciones)
    return wordpress.recoger(s)


def _datos(**cambios):
    datos = {
        "sitio": "ejemplo.com",
        "nucleo": [],
        "plugins": [_plugin()],
        "temas": [_tema()],
        "nucleo_alterados": [],
        "plugins_alterados": [],
        "plugins_incompletos": False,
        "uploads_php": [],
        "ajustes": dict(_AJUSTES),
    }
    datos.update(cambios)
    return datos


def _hallazgos(**cambios):
    return wordpress.interpretar(_datos(**cambios), _HOY)


# Criterio 1: una frase en vez de JSON es que no hay fallos


@_SH
@pytest.mark.parametrize(
    "salida, errores",
    [
        ("Success: Verified 23 of 23 plugins.\n", ""),
        (
            "Success: Verified 1 of 2 plugins (1 skipped).\n",
            "Warning: Could not retrieve the checksums for version 2.1 of plugin x, skipping.\n",
        ),
    ],
    ids=["todos", "alguno-sin-sumas"],
)
def test_una_frase_en_vez_de_json_es_que_no_hay_fallos(tmp_path, salida, errores):
    datos = _recoger(tmp_path, verify_plugins=(salida, errores, 0))
    assert datos["plugins_alterados"] == []
    assert wordpress.interpretar(datos, _HOY) == []


@_SH
def test_los_fallos_de_los_plugins_salen_del_json(tmp_path):
    fallos = [
        {"plugin_name": "akismet", "file": "akismet.php", "message": "Checksum does not match"},
        {"plugin_name": "akismet", "file": "shell.php", "message": "File was added"},
        {"plugin_name": "hello", "file": "readme.txt", "message": "File is missing"},
    ]
    datos = _recoger(
        tmp_path,
        verify_plugins=(json.dumps(fallos), "Error: No plugins verified (2 failed).\n", 1),
    )
    (h,) = wordpress.interpretar(datos, _HOY)
    assert (h.recurso, h.riesgo, h.orden) == (
        "plugin akismet", "alto", "wie files verify ejemplo.com"
    )
    assert "akismet.php" in h.evidencia and "shell.php" in h.evidencia


@_SH
def test_un_verify_que_falla_sin_json_es_desconocido(tmp_path):
    datos = _recoger(tmp_path, verify_plugins=("", "Error: algo ha ido mal.\n", 1))
    assert datos["plugins_alterados"] is None
    (h,) = wordpress.interpretar(datos, _HOY)
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert "ficheros de los plugins" in h.evidencia


@_SH
def test_los_ficheros_del_nucleo_salen_de_los_avisos(tmp_path):
    errores = (
        "Warning: File doesn't verify against checksum: wp-includes/version.php\n"
        "Warning: File doesn't exist: readme.html\n"
        "Warning: File should not exist: wp-admin/x.php\n"
        "Error: WordPress installation doesn't verify against checksums.\n"
    )
    datos = _recoger(tmp_path, verify_nucleo=("", errores, 1))
    assert datos["nucleo_alterados"] == ["wp-includes/version.php", "wp-admin/x.php"]
    (h,) = wordpress.interpretar(datos, _HOY)
    assert (h.recurso, h.riesgo, h.orden) == ("WordPress", "alto", "wie files verify ejemplo.com")
    assert h.evidencia.startswith("2 ")


@_SH
def test_un_fichero_que_sobra_cuenta_aunque_wp_cli_diga_que_verifica(tmp_path):
    datos = _recoger(
        tmp_path,
        verify_nucleo=(
            "Success: WordPress installation verifies against checksums.\n",
            "Warning: File should not exist: wp-includes/x.php\n",
            0,
        ),
    )
    assert datos["nucleo_alterados"] == ["wp-includes/x.php"]


@_SH
def test_si_solo_faltan_ficheros_del_nucleo_no_hay_hallazgo(tmp_path):
    errores = (
        "Warning: File doesn't exist: readme.html\n"
        "Error: WordPress installation doesn't verify against checksums.\n"
    )
    datos = _recoger(tmp_path, verify_nucleo=("", errores, 1))
    assert datos["nucleo_alterados"] == []


@_SH
def test_sin_sumas_de_wordpress_org_el_nucleo_es_desconocido(tmp_path):
    datos = _recoger(
        tmp_path, verify_nucleo=("", "Error: Couldn't get checksums from WordPress.org.\n", 1)
    )
    assert datos["nucleo_alterados"] is None
    (h,) = wordpress.interpretar(datos, _HOY)
    assert h.riesgo == "info" and "ficheros de WordPress" in h.evidencia


# Criterio 2: PHP en uploads


@_SH
def test_un_index_php_de_30_bytes_no_avisa(tmp_path):
    datos = _recoger(tmp_path, subidos={"index.php": b"x" * 30, "2026/index.php": b"x" * 99})
    assert datos["uploads_php"] == []
    assert wordpress.interpretar(datos, _HOY) == []


@_SH
def test_el_php_de_uploads_se_encuentra(tmp_path):
    datos = _recoger(
        tmp_path,
        subidos={
            "2026/12/a b.php": b"x", "c.PHTML": b"x", "d.phar": b"x", "2026/index.php": b"x" * 100,
            "vacio.php": b"", "foto.jpg": b"x",
        },
    )
    assert sorted(datos["uploads_php"]) == [
        "wp-content/uploads/2026/12/a b.php",
        "wp-content/uploads/2026/index.php",
        "wp-content/uploads/c.PHTML",
        "wp-content/uploads/d.phar",
    ]
    (h,) = wordpress.interpretar(datos, _HOY)
    assert (h.riesgo, h.confianza, h.orden) == ("alto", "probable", "wie files verify ejemplo.com")
    assert h.evidencia.startswith("4 ")


@_SH
def test_muchos_index_php_pequenos_no_tapan_lo_demas(tmp_path):
    subidos = {f"d{i}/index.php": b"x" * 30 for i in range(80)}
    subidos["z/shell.php"] = b"x"
    assert _recoger(tmp_path, subidos=subidos)["uploads_php"] == ["wp-content/uploads/z/shell.php"]


@_SH
def test_como_mucho_50_y_se_dice(tmp_path):
    datos = _recoger(tmp_path, subidos={f"{i}.php": b"x" for i in range(60)})
    assert len(datos["uploads_php"]) == 50
    (h,) = wordpress.interpretar(datos, _HOY)
    assert h.evidencia.startswith("al menos 50 ")


@_SH
def test_uploads_puede_ser_un_enlace(tmp_path):
    fuera = tmp_path / "subidas"
    fuera.mkdir()
    (fuera / "x.php").write_bytes(b"x")
    (tmp_path / "htdocs" / "wp-content").mkdir(parents=True)
    (tmp_path / "htdocs" / "wp-content" / "uploads").symlink_to(fuera)
    assert _recoger(tmp_path)["uploads_php"] == ["wp-content/uploads/x.php"]


@_SH
@pytest.mark.parametrize("sale", ["", "wp-content/uploads/x.php\\n"], ids=["nada", "algo"])
def test_si_find_falla_no_se_da_por_limpio(tmp_path, sale):
    falso = f"#!/bin/sh\nprintf '{sale}'\nexit 1\n"
    datos = _recoger(tmp_path, subidos={"foto.jpg": b"x"}, extra_bin={"find": falso})
    assert datos["uploads_php"] == (["wp-content/uploads/x.php"] if sale else None)


# Criterio 3: blog_public


def test_blog_public_0_es_riesgo_alto():
    (h,) = _hallazgos(ajustes={**_AJUSTES, "blog_public": "0"})
    assert h.riesgo == "alto" and "Google" in h.evidencia


@_SH
def test_blog_public_0_leido_del_servidor(tmp_path):
    datos = _recoger(tmp_path, ajustes=_ajustes(blog_public="0"))
    (h,) = wordpress.interpretar(datos, _HOY)
    assert h.riesgo == "alto"


@_SH
@pytest.mark.skipif(_PHP is None, reason="necesita php")
def test_el_php_de_los_ajustes_lee_lo_que_dice(tmp_path):
    previo = r"""<?php
define('WP_DEBUG', true);
define('WP_DEBUG_DISPLAY', true);
function get_option($n) { return $n === 'blog_public' ? '0' : null; }
function get_users($a) { return $a === ['role' => 'administrator', 'fields' => 'ID'] ? [1, 7] : []; }
function wp_json_encode($v) { return json_encode($v); }
?>"""
    (tmp_path / "wp").mkdir()
    (tmp_path / "wp" / "ajustes.php").write_text(previo)
    datos = _recoger(tmp_path)
    assert datos["ajustes"] == {
        "blog_public": "0", "debug": True, "debug_display": True, "administradores": 2,
    }
    assert [h.riesgo for h in wordpress.interpretar(datos, _HOY)] == ["alto", "medio"]


@pytest.mark.parametrize(
    "debug, mostrar, riesgos",
    [(True, True, ["medio"]), (True, False, []), (False, True, [])],
)
def test_wp_debug_display_solo_cuenta_con_wp_debug(debug, mostrar, riesgos):
    ajustes = {**_AJUSTES, "debug": debug, "debug_display": mostrar}
    assert [h.riesgo for h in _hallazgos(ajustes=ajustes)] == riesgos


# Actualizaciones y plugins retirados


@_SH
def test_recoger_pide_los_listados_con_sus_campos(tmp_path):
    nucleo = [{"version": "7.3", "update_type": "major", "package_url": "https://x/w.zip"}]
    datos = _recoger(
        tmp_path,
        nucleo=(json.dumps(nucleo), "", 0),
        plugins=(
            "PHP Deprecated: [aviso] en x.php\n" + json.dumps([_plugin(update="available")]), "", 0
        ),
    )
    assert datos["sitio"] == "ejemplo.com"
    assert datos["nucleo"] == nucleo
    assert datos["plugins"] == [_plugin(update="available")]
    assert datos["temas"] == [_tema()]
    json.dumps(datos)
    llamadas = (tmp_path / "wp" / "llamadas").read_text()
    campos = "--fields=name,title,status,version,update,update_version,requires_php"
    assert f"plugin list {campos},wporg_status --format=json" in llamadas
    assert f"theme list {campos} --format=json" in llamadas
    assert "plugin verify-checksums --all --strict --format=json" in llamadas


@_SH
@pytest.mark.parametrize(
    "salida", ["", "[]", "Success: WordPress is at the latest version.\n"],
    ids=["vacia", "lista", "frase"],
)
def test_sin_actualizaciones_de_wordpress(tmp_path, salida):
    assert _recoger(tmp_path, nucleo=(salida, "", 0))["nucleo"] == []


def test_las_actualizaciones_van_en_una_sola_linea_con_el_total():
    (h,) = _hallazgos(
        nucleo=[{"version": "7.3"}, {"version": "7.2.1"}],
        plugins=[_plugin("a", update="available"), _plugin("b", update="available"), _plugin("c"),
                 _plugin("d", update="unavailable")],
        temas=[_tema(update="available")],
    )
    assert (h.riesgo, h.orden) == ("bajo", "wie update ejemplo.com")
    assert h.evidencia == "4 pendientes: WordPress, 2 plugins y 1 tema"


def test_una_sola_actualizacion():
    (h,) = _hallazgos(plugins=[_plugin(update="available")])
    assert h.evidencia == "1 pendiente: 1 plugin"


def test_un_plugin_retirado_del_directorio_es_riesgo_medio():
    (h,) = _hallazgos(
        plugins=[_plugin("viejo", wporg_status="closed", retirado=True), _plugin(wporg_status="")]
    )
    assert (h.recurso, h.riesgo) == ("plugin viejo", "medio")


# El `closed` de WP-CLI se confirma en la API de wordpress.org


def _cerrados(*nombres):
    return (json.dumps([_plugin(n, wporg_status="closed") for n in nombres]), "", 0)


@_SH
@pytest.mark.parametrize("codigo", [404, 200])
def test_un_closed_confirmado_por_la_api_es_riesgo_medio(tmp_path, monkeypatch, codigo):
    pedidas = _api(monkeypatch, {"display-widgets": _RETIRADO}, codigo)
    datos = _recoger(tmp_path, plugins=_cerrados("display-widgets"))
    (h,) = wordpress.interpretar(datos, _HOY)
    assert (h.recurso, h.riesgo) == ("plugin display-widgets", "medio")
    ((peticion, limite),) = pedidas
    assert peticion.full_url == (
        "https://api.wordpress.org/plugins/info/1.2/"
        "?action=plugin_information&request[slug]=display-widgets"
    )
    assert limite == 5 and peticion.get_header("User-agent") == "wie"


@_SH
def test_un_closed_que_la_api_no_confirma_no_es_nada(tmp_path, monkeypatch):
    _api(monkeypatch, {"a-medida": _NO_ESTA, "akismet": {"slug": "akismet", "version": "5"}})
    datos = _recoger(tmp_path, plugins=_cerrados("a-medida", "akismet"))
    assert [p["retirado"] for p in datos["plugins"]] == [False, False]
    assert wordpress.interpretar(datos, _HOY) == []


@_SH
def test_sin_red_un_closed_queda_como_desconocido(tmp_path, sin_red):
    datos = _recoger(tmp_path, plugins=_cerrados("akismet", "hello"))
    (h,) = wordpress.interpretar(datos, _HOY)
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert "akismet" in h.evidencia and "hello" in h.evidencia
    assert len(sin_red) == 2


@pytest.mark.parametrize(
    "ficha",
    [b"<html>Checking your browser</html>", b"false", b"[]", b"{}", {"error": "otra cosa"}],
    ids=["html", "false", "lista", "vacio", "otro-error"],
)
@pytest.mark.parametrize("codigo", [200, 403])
def test_una_respuesta_rara_de_la_api_no_confirma_nada(monkeypatch, ficha, codigo):
    _api(monkeypatch, {"x": ficha}, codigo)
    assert wordpress._retirado("x") is None


@pytest.mark.parametrize(
    "error",
    [TimeoutError(), http.client.IncompleteRead(b""),
     urllib.error.HTTPError("u", 500, "mal", {}, None)],
    ids=["tiempo", "cortada", "500-sin-cuerpo"],
)
def test_si_la_api_falla_no_se_sabe(monkeypatch, error):
    def urlopen(peticion, timeout=None):
        raise error

    monkeypatch.setattr(wordpress.urllib.request, "urlopen", urlopen)
    assert wordpress._retirado("x") is None


@_SH
def test_solo_se_pregunta_por_los_closed_y_por_slugs_validos(tmp_path, sin_red):
    plugins = [
        _plugin("activo"),
        _plugin("object-cache.php", status="dropin", wporg_status="closed"),
        _plugin("Mio_2&x=1", wporg_status="closed"),
    ]
    datos = _recoger(tmp_path, plugins=(json.dumps(plugins), "", 0))
    (h,) = wordpress.interpretar(datos, _HOY)  # que no se ha mirado, no que esté bien
    assert sin_red == [] and (h.riesgo, h.confianza) == ("info", "desconocido")
    assert "Mio_2&x=1" in h.evidencia and "object-cache.php" not in h.evidencia


# Las sumas que no se pudieron bajar


_SUMAS = "https://downloads.wordpress.org/plugin-checksums/akismet/1.0.json"
_SALTADO = "Warning: Could not retrieve the checksums for version 1.0 of plugin akismet, skipping.\n"
_SIN_BAJAR = {
    "sin-red": f"Warning: Failed to get url '{_SUMAS}': cURL error 28: timed out.\n",
    "503": f"Warning: Couldn't fetch response from {_SUMAS} (HTTP code 503).\n",
    "403": f"Warning: Couldn't fetch response from {_SUMAS} (HTTP code 403).\n",
}


@_SH
@pytest.mark.parametrize("aviso", _SIN_BAJAR.values(), ids=_SIN_BAJAR.keys())
def test_si_no_se_bajan_las_sumas_se_dice_que_faltan_plugins(tmp_path, aviso):
    datos = _recoger(
        tmp_path,
        verify_plugins=(
            "Success: Verified 0 of 3 plugins (3 skipped).\n", aviso + _SALTADO, 0
        ),
    )
    assert datos["plugins_alterados"] == []
    (h,) = wordpress.interpretar(datos, _HOY)
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert "faltan plugins por comprobar" in h.evidencia


@_SH
def test_un_404_de_las_sumas_es_normal_y_no_avisa(tmp_path):
    aviso = f"Warning: Couldn't fetch response from {_SUMAS} (HTTP code 404).\n"
    datos = _recoger(
        tmp_path,
        verify_plugins=("Success: Verified 0 of 1 plugins (1 skipped).\n", aviso + _SALTADO, 0),
    )
    assert wordpress.interpretar(datos, _HOY) == []


@_SH
def test_un_plugin_sin_version_no_cuenta_como_sumas_que_faltan(tmp_path):
    # Lo que imprimen WP-CLI 2.12 y 3.0 con un plugin propio sin cabecera `Version`.
    aviso = (
        "Warning: Couldn't fetch response from "
        "https://downloads.wordpress.org/plugin-checksums/propio/.json (HTTP code 434).\n"
        "Warning: Could not retrieve the checksums for version  of plugin propio, skipping.\n"
    )
    datos = _recoger(
        tmp_path, verify_plugins=("Success: Verified 0 of 1 plugins (1 skipped).\n", aviso, 0)
    )
    assert wordpress.interpretar(datos, _HOY) == []


@_SH
def test_que_falten_sumas_no_pierde_los_fallos_encontrados(tmp_path):
    fallos = [{"plugin_name": "hello", "file": "x.php", "message": "File was added"}]
    errores = _SIN_BAJAR["503"] + _SALTADO + "Error: No plugins verified (1 failed, 1 skipped).\n"
    datos = _recoger(tmp_path, verify_plugins=(json.dumps(fallos), errores, 1))
    assert [(h.recurso, h.riesgo) for h in wordpress.interpretar(datos, _HOY)] == [
        ("plugin hello", "alto"), ("plugins", "info"),
    ]


# Lo que no se pudo leer no es un fallo del sitio


_PARTES = [
    "core check-update", "plugin list", "theme list", "core verify-checksums",
    "plugin verify-checksums", "eval-file", "find",
]
_A_MEDIAS = (
    "[{\"name\": \"x\", \"wporg_status\": \"closed\"}]\nwp-content/uploads/x.php\n"
    "WIE_JSON {\"blog_public\": \"0\"\nWIE\tfin\t0"
)
_AVISO = "Warning: File should not exist: x.php\n"


@_SH
@pytest.mark.parametrize(
    "fallo",
    [(255, "", ""), (255, _A_MEDIAS, _AVISO), "tiempo"],
    ids=["255", "255-a-medias", "tiempo"],
)
@pytest.mark.parametrize("parte", _PARTES)
def test_un_corte_en_una_orden_es_info_y_lo_demas_vale(tmp_path, parte, fallo):
    s, _ = _ejecutar(
        tmp_path,
        ajustes=_ajustes(blog_public="0"),
        cortar=lambda script: fallo if parte in script else None,
    )
    hallazgos = wordpress.interpretar(wordpress.recoger(s), _HOY)
    altos = [h for h in hallazgos if h.riesgo in ("alto", "medio")]
    assert [h.tipo for h in altos] == ([] if parte == "eval-file" else ["no indexable"])
    (h,) = [h for h in hallazgos if h.riesgo == "info"]
    assert h.confianza == "desconocido" and "no he podido revisar" in h.evidencia


@_SH
@pytest.mark.parametrize("fallo", [(255, "", ""), "tiempo"], ids=["255", "tiempo"])
def test_sin_conexion_solo_hay_un_info(tmp_path, fallo):
    s, _ = _ejecutar(tmp_path, cortar=lambda script: fallo)
    (h,) = wordpress.interpretar(wordpress.recoger(s), _HOY)
    assert (h.riesgo, h.orden) == ("info", "")


@_SH
def test_una_orden_que_agota_su_limite_en_el_servidor_es_desconocida(tmp_path):
    # Un `timeout` que dice que se ha agotado sin ejecutar nada.
    datos = _recoger(
        tmp_path, subidos={"x.php": b"x"}, extra_bin={"timeout": "#!/bin/sh\nexit 124\n"}
    )
    assert datos.pop("plugins_incompletos") is False
    assert all(datos[k] is None for k in datos if k != "sitio")
    datos["plugins_incompletos"] = False
    (h,) = wordpress.interpretar(datos, _HOY)
    assert h.riesgo == "info"


@_SH
def test_todo_va_con_limite_como_el_dueno_y_nunca_como_root(tmp_path):
    registro = tmp_path / "limites"
    falso = f'#!/bin/sh\nshift 2\necho "$*" >> "{registro}"\nshift\nexec "$@"\n'
    s, enviados = _ejecutar(tmp_path, subidos={"x.php": b"x"}, extra_bin={"timeout": falso})
    datos = wordpress.recoger(s)
    assert datos["uploads_php"] == ["wp-content/uploads/x.php"]
    assert enviados and all(
        k["como_dueno"] and k["sitio"] and k["timeout"] > 0 for _, k in enviados
    )
    limitadas = registro.read_text()
    for parte in _PARTES:
        orden = parte.replace("eval-file", "eval-file -")
        assert orden in limitadas


def test_wordpress_va_detras_de_php_y_necesita_wordpress():
    assert inspectors.INSPECTORES[:3] == [server, php, wordpress] and web in inspectors.INSPECTORES
    assert wordpress.NOMBRE == "wordpress" and wordpress.NECESITA_WORDPRESS


@_SH
def test_check_no_da_nada_grave_si_se_corta_la_conexion(tmp_path):
    s, _ = _ejecutar(tmp_path, cortar=lambda script: (255, "", ""))
    datos, hallazgos = check.revisar(s, [wordpress], _HOY)
    assert hallazgos and all(h.riesgo == "info" for h in hallazgos) and datos == {}


def test_se_puede_importar_el_primero():
    r = subprocess.run(
        [sys.executable, "-c", "import wie.inspectors.wordpress"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr
