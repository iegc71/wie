"""Inspector de PHP: nada se conecta; los scripts se prueban en un `sh` local."""

import http.client
import io
import json
import shlex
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
from wie.inspectors import php, server, web
from wie.session import WieError

_HOY = date(2026, 12, 23)
_SH = pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")

_WPFC = """server {
    server_name ejemplo.com  www.ejemplo.com;
    access_log /var/log/nginx/ejemplo.com.access.log rt_cache;
    root /var/www/ejemplo.com/htdocs;
    # include common/wpfc-php74.conf;
    include common/wpfc-php84.conf;
    include common/locations-wo.conf;
}
"""
_SOCKET = """server {
    server_name ejemplo.com;
    location ~ \\.php$ {
        fastcgi_pass unix:/run/php/php8.4-fpm.sock;
    }
}
"""
_FPM = """cat <<'FIN'
phpinfo()
memory_limit => 64M => 64M
upload_max_filesize => 100M => 100M
post_max_size => 100M => 100M
max_execution_time => 300 => 300
max_input_vars => 500 => 500
otra_cosa => secreto => secreto
FIN"""


@pytest.fixture(autouse=True)
def sin_red(monkeypatch):
    """endoflife.date no contesta salvo que el test diga otra cosa."""
    pedidas = []

    def urlopen(peticion, timeout=None):
        pedidas.append((peticion, timeout))
        raise urllib.error.URLError("sin red")

    monkeypatch.setattr(php.urllib.request, "urlopen", urlopen)
    return pedidas


def _api(monkeypatch, cuerpo: bytes):
    pedidas = []

    def urlopen(peticion, timeout=None):
        pedidas.append((peticion, timeout))
        return io.BytesIO(cuerpo)

    monkeypatch.setattr(php.urllib.request, "urlopen", urlopen)
    return pedidas


def _ejecutar(
    tmp_path, *, vhost=_WPFC, root=True, user_ini=None, fpm=_FPM, log=None, en_conf_d=None,
    cortar=None,
):
    """`recoger` de principio a fin sobre un /etc/nginx y un /var/log de `tmp_path`.

    El vhost es, como en WordOps, un enlace de sites-enabled a sites-available.
    `cortar(script)` puede devolver (código, salida) para simular un fallo de SSH.
    """
    nginx = tmp_path / "etc" / "nginx"
    for carpeta in ("sites-available", "sites-enabled", "conf.d"):
        (nginx / carpeta).mkdir(parents=True, exist_ok=True)
    if vhost is not None:
        (nginx / "sites-available" / "ejemplo.com").write_text(vhost)
        (nginx / "sites-enabled" / "ejemplo.com").symlink_to("../sites-available/ejemplo.com")
    if en_conf_d is not None:
        (nginx / "conf.d" / "ejemplo.conf").write_text(en_conf_d)
    logs = tmp_path / "log"
    (logs / "php" / "8.4").mkdir(parents=True, exist_ok=True)
    if log is not None:
        (logs / "php" / "8.4" / "fpm.log").write_text(log)
    raiz = tmp_path / "htdocs"
    raiz.mkdir(exist_ok=True)
    if user_ini is not None:
        (raiz / ".user.ini").write_text(user_ini)
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    if fpm is not None:
        (bin_ / "php-fpm8.4").write_text(f"#!/bin/sh\n{fpm}\n")
        (bin_ / "php-fpm8.4").chmod(0o755)

    s = sitio_falso([])
    s.root = root
    s.remoto.root = str(raiz)
    enviados = []

    def lanzar(script, **kwargs):
        enviados.append((script, kwargs))
        if cortar is not None and (fallo := cortar(script)) is not None:
            if fallo == "tiempo":
                raise WieError("el VPS tardó demasiado en responder.")
            return subprocess.CompletedProcess([], fallo[0], fallo[1], "")
        local = script.replace("/etc/nginx", str(nginx)).replace("/var/log", str(logs))
        if kwargs.get("sitio", True):
            local = s.remoto.cabecera() + local
        return subprocess.run(
            [shutil.which("sh"), "-c", local],
            env={"PATH": f"{bin_}:/usr/bin:/bin"},
            capture_output=True, text=True, check=False,
        )

    def como_root(script, **kwargs):
        return lanzar(script, como_root=True, sitio=False, **kwargs)

    s.remoto.run = lanzar
    s.remoto.como_root = como_root
    return s, enviados


def _recoger(tmp_path, **opciones):
    s, _ = _ejecutar(tmp_path, **opciones)
    return php.recoger(s)


def _datos(**cambios):
    """Un sitio sin nada que decir."""
    datos = {
        "sitio": "ejemplo.com",
        "root": True,
        "vhost": "/etc/nginx/sites-enabled/ejemplo.com",
        "version": "8.4",
        "fin": "2028-12-31",
        "limites": {"memory_limit": "256M", "max_input_vars": "3000"},
        "user_ini": {},
        "max_children": 0,
    }
    datos.update(cambios)
    return datos


def _riesgos(hoy=_HOY, **cambios):
    return [h.riesgo for h in php.interpretar(_datos(**cambios), hoy)]


# Criterio 1: la versión sale de nginx


@_SH
@pytest.mark.parametrize("vhost", [_WPFC, _SOCKET], ids=["wpfc-php84", "php8.4-fpm.sock"])
def test_la_version_sale_del_vhost_enlazado(tmp_path, vhost):
    datos = _recoger(tmp_path, vhost=vhost)
    assert datos["version"] == "8.4"
    assert datos["vhost"].endswith("sites-enabled/ejemplo.com")
    assert datos["sitio"] == "ejemplo.com" and datos["root"] is True
    json.dumps(datos)


@_SH
def test_el_vhost_de_otro_dominio_no_cuenta(tmp_path):
    otro = "server {\n  server_name otroejemplo.com ejemploxcom;\n  include common/php74.conf;\n}\n"
    datos = _recoger(tmp_path, vhost=otro)
    assert datos["vhost"] is None and datos["version"] is None


@_SH
def test_un_server_name_comentado_no_cuenta(tmp_path):
    otro = "server {\n  # server_name ejemplo.com;\n  server_name b.com;\n  include common/php74.conf;\n}\n"
    assert _recoger(tmp_path, vhost=otro)["vhost"] is None


@_SH
def test_tambien_se_busca_en_conf_d(tmp_path):
    datos = _recoger(tmp_path, vhost=None, en_conf_d=_SOCKET)
    assert datos["version"] == "8.4" and datos["vhost"].endswith("conf.d/ejemplo.conf")


_AJENO = "server {\n  server_name otro.com;\n  include common/php74.conf;\n}\n"
_REDIRIGE = """server {
    listen 80;
    server_name ejemplo.com www.ejemplo.com;
    return 301 https://ejemplo.com$request_uri;
}
"""
_ANIDADO = """server {
    server_name ejemplo.com;
    location / {
        location ~ \\.php$ {
            # fastcgi_pass unix:/run/php/php7.4-fpm.sock;
            fastcgi_pass unix:/run/php/php8.4-fpm.sock;
        }
    }
}
"""


@_SH
@pytest.mark.parametrize(
    "vhost",
    [
        _AJENO + _WPFC,
        _WPFC + _AJENO,
        _REDIRIGE + _WPFC,
        _ANIDADO,
        _AJENO + _ANIDADO,
        _WPFC.replace("ejemplo.com  www.ejemplo.com;", "www.ejemplo.com;"),
    ],
    ids=["ajeno-antes", "ajeno-despues", "redireccion-antes", "anidado", "anidado-tras-ajeno", "www"],
)
def test_la_version_sale_de_los_bloques_server_del_sitio(tmp_path, vhost):
    assert _recoger(tmp_path, vhost=vhost)["version"] == "8.4"


@_SH
def test_si_el_primer_fichero_solo_redirige_se_miran_los_demas(tmp_path):
    datos = _recoger(tmp_path, vhost=_REDIRIGE, en_conf_d=_SOCKET)
    assert datos["version"] == "8.4" and datos["vhost"].endswith("conf.d/ejemplo.conf")


@_SH
@pytest.mark.parametrize(
    "vhost",
    [_REDIRIGE + _AJENO, _AJENO + _REDIRIGE, _REDIRIGE + _AJENO.replace("otro.com", "blog.ejemplo.com")],
    ids=["ajeno-despues", "ajeno-antes", "subdominio"],
)
def test_nunca_se_da_la_version_de_un_bloque_ajeno(tmp_path, vhost):
    datos = _recoger(tmp_path, vhost=vhost)
    assert datos["version"] is None and datos["vhost"].endswith("sites-enabled/ejemplo.com")


@_SH
def test_sin_vhost_o_sin_version_es_desconocido_y_no_se_usa_php_v(tmp_path):
    generico = "server {\n  server_name ejemplo.com;\n  fastcgi_pass unix:/run/php/php-fpm.sock;\n}\n"
    s, enviados = _ejecutar(tmp_path, vhost=generico)
    datos = php.recoger(s)
    assert datos["version"] is None and datos["limites"] == {} and datos["max_children"] is None
    assert all("php -v" not in script for script, _ in enviados)
    (h,) = php.interpretar(datos, _HOY)
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    (h,) = php.interpretar(_datos(vhost=None, version=None, fin=None), _HOY)
    assert (h.riesgo, h.confianza) == ("info", "desconocido") and "nginx" in h.evidencia


# Criterio 2: el fin de soporte


@pytest.mark.parametrize(
    "hoy, riesgos",
    [
        (date(2026, 10, 2), []),  # quedan 90 días
        (date(2026, 10, 3), ["medio"]),
        (date(2026, 12, 23), ["medio"]),
        (date(2026, 12, 31), ["medio"]),  # el último día aún tiene parches
        (date(2027, 1, 1), ["alto"]),
    ],
)
def test_fin_de_soporte_de_8_2(hoy, riesgos):
    assert _riesgos(hoy, version="8.2", fin="2026-12-31") == riesgos


@pytest.mark.parametrize("hoy", [date(2026, 12, 23), date(2027, 1, 1)])
def test_el_fin_de_soporte_manda_a_switch(hoy):
    (h,) = php.interpretar(_datos(version="8.2", fin="2026-12-31"), hoy)
    assert h.orden == "wie php switch ejemplo.com" and h.confianza == "confirmado"
    assert h.recurso == "PHP 8.2" and "31-12-2026" in h.evidencia


@_SH
@pytest.mark.parametrize("hoy, riesgo", [(date(2026, 12, 23), "medio"), (date(2027, 1, 1), "alto")])
def test_8_2_leido_del_servidor(tmp_path, hoy, riesgo):
    datos = _recoger(
        tmp_path, vhost=_WPFC.replace("wpfc-php84", "wpfc-php82"), fpm=None, log=None
    )
    (h,) = php.interpretar(datos, hoy)
    assert (h.recurso, h.riesgo) == ("PHP 8.2", riesgo)


@pytest.mark.parametrize("version", ["7.3", "5.6"])
def test_una_version_anterior_a_la_tabla_no_tiene_soporte(version):
    (h,) = php.interpretar(_datos(version=version, fin=None), _HOY)
    assert h.riesgo == "alto" and h.orden == "wie php switch ejemplo.com"


def test_una_version_que_nadie_conoce_es_desconocida():
    (h,) = php.interpretar(_datos(version="9.9", fin=None), _HOY)
    assert (h.riesgo, h.confianza) == ("info", "desconocido")


# Criterio 3: endoflife.date


@_SH
@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("sin red"),
        TimeoutError(),
        http.client.IncompleteRead(b""),
        urllib.error.HTTPError("u", 500, "mal", {}, None),
    ],
    ids=["red", "tiempo", "cortada", "500"],
)
def test_si_endoflife_no_responde_vale_la_tabla(tmp_path, monkeypatch, error):
    def urlopen(peticion, timeout=None):
        raise error

    monkeypatch.setattr(php.urllib.request, "urlopen", urlopen)
    assert _recoger(tmp_path)["fin"] == "2028-12-31"


@pytest.mark.parametrize(
    "cuerpo",
    [
        b"<html>mantenimiento</html>",
        b"{}",
        b"[]",
        b'{"result": {"releases": null}}',
        b'{"result": {"releases": ["8.4"]}}',
        b'{"result": {"releases": [{"name": "8.4", "eolFrom": "pronto"}]}}',
    ],
)
def test_si_endoflife_responde_otra_cosa_vale_la_tabla(monkeypatch, cuerpo):
    _api(monkeypatch, cuerpo)
    assert php.fines_de_soporte() == php.FIN_PHP


def test_endoflife_actualiza_la_tabla(monkeypatch):
    releases = [
        {"name": "8.4", "eolFrom": "2029-06-30"},
        {"name": "8.7", "eolFrom": "2031-12-31"},
        {"name": "8.2", "eolFrom": None},
    ]
    pedidas = _api(monkeypatch, json.dumps({"result": {"releases": releases}}).encode())
    fines = php.fines_de_soporte()
    assert fines["8.4"] == "2029-06-30" and fines["8.7"] == "2031-12-31"
    assert fines["8.2"] == php.FIN_PHP["8.2"]
    ((peticion, limite),) = pedidas
    assert peticion.full_url == "https://endoflife.date/api/v1/products/php/"
    assert limite == 5 and peticion.get_header("User-agent") == "wie"


@_SH
def test_la_fecha_publicada_llega_a_los_datos(tmp_path, monkeypatch):
    releases = [{"name": "8.4", "eolFrom": "2029-06-30"}]
    _api(monkeypatch, json.dumps({"result": {"releases": releases}}).encode())
    assert _recoger(tmp_path)["fin"] == "2029-06-30"


# Límites y max_children


@_SH
def test_recoger_lee_los_limites_y_solo_esos(tmp_path):
    datos = _recoger(tmp_path)
    assert datos["limites"] == {
        "memory_limit": "64M", "upload_max_filesize": "100M", "post_max_size": "100M",
        "max_execution_time": "300", "max_input_vars": "500",
    }
    assert datos["user_ini"] == {}
    bajos = php.interpretar(datos, _HOY)
    assert [h.riesgo for h in bajos] == ["bajo", "bajo"]
    assert all(h.orden == "wie php limits ejemplo.com" for h in bajos)


@_SH
def test_user_ini_cambia_los_limites(tmp_path):
    ini = (
        "; comentario\n"
        "memory_limit=32M\n"
        '  memory_limit = "512M" ; el último manda\n'
        "max_input_vars = 3000\r\n"
        ";upload_max_filesize = 1M\n"
        "post_max_size = un secreto\n"
        "auto_prepend_file = /var/www/otro.php\n"
    )
    datos = _recoger(tmp_path, user_ini=ini)
    assert datos["user_ini"] == {"memory_limit": "512M", "max_input_vars": "3000"}
    assert php.interpretar(datos, _HOY) == []


@_SH
def test_un_user_ini_mas_bajo_avisa_y_lo_dice(tmp_path):
    datos = _recoger(tmp_path, fpm=None, user_ini="memory_limit = 96M\n")
    (h,) = php.interpretar(datos, _HOY)
    assert h.riesgo == "bajo" and "96M" in h.evidencia and ".user.ini" in h.evidencia


@_SH
def test_user_ini_se_lee_como_el_dueno_nunca_como_root(tmp_path):
    s, enviados = _ejecutar(tmp_path, user_ini="memory_limit = 512M\n")
    php.recoger(s)
    (lectura,) = [k for script, k in enviados if ".user.ini" in script]
    assert "como_root" not in lectura
    assert lectura.get("como_dueno", True) and lectura.get("sitio", True)
    assert all(k["timeout"] > 0 for _, k in enviados)


@pytest.mark.parametrize(
    "valor, riesgos",
    [
        ("127M", ["bajo"]), ("128M", []), ("134217728", []), ("134217727", ["bajo"]),
        ("131072K", []), ("1g", []), ("-1", []), ("raro", []),
    ],
)
def test_memory_limit(valor, riesgos):
    assert _riesgos(limites={"memory_limit": valor}) == riesgos


@pytest.mark.parametrize("valor, riesgos", [("999", ["bajo"]), ("1000", [])])
def test_max_input_vars(valor, riesgos):
    assert _riesgos(limites={"max_input_vars": valor}) == riesgos


@_SH
def test_max_children_se_cuenta_en_el_registro(tmp_path):
    linea = "WARNING: [pool www-php84] server reached pm.max_children setting (5)\n"
    datos = _recoger(tmp_path, log=linea * 12 + "NOTICE: otra cosa\n")
    assert datos["max_children"] == 12
    (h,) = [h for h in php.interpretar(datos, _HOY) if h.riesgo == "medio"]
    assert "12" in h.evidencia and "max_children" in h.evidencia and h.orden == ""


@_SH
def test_sin_root_no_se_cuenta_max_children_y_se_dice(tmp_path):
    s, enviados = _ejecutar(tmp_path, root=False, log="reached pm.max_children\n")
    datos = php.recoger(s)
    assert datos["version"] == "8.4" and datos["max_children"] is None
    assert datos["limites"]["memory_limit"] == "64M"
    assert all("como_root" not in k for _, k in enviados)
    script, kwargs = enviados[0]
    assert kwargs["como_dueno"] is False and kwargs["sitio"] is False and "pm.max" not in script
    info = [h for h in php.interpretar(datos, _HOY) if h.riesgo == "info"]
    assert len(info) == 1 and info[0].confianza == "desconocido" and "root" in info[0].evidencia


@_SH
def test_con_root_el_vhost_se_lee_como_root(tmp_path):
    s, enviados = _ejecutar(tmp_path)
    php.recoger(s)
    assert enviados[0][1]["como_root"] is True


# Un corte de SSH no es un PHP roto


_A_MEDIAS = "WIE\tvhost\t/etc/nginx/x\nWIE\tversion\t74\nWIE\tmax_children\t1"


@_SH
@pytest.mark.parametrize("root", [True, False])
@pytest.mark.parametrize(
    "fallo",
    [(255, ""), (255, _A_MEDIAS), (1, ""), "tiempo"],
    ids=["255", "255-a-medias", "sudo-falla", "tiempo"],
)
def test_si_el_script_del_servidor_no_termina_es_info(tmp_path, root, fallo, sin_red):
    s, _ = _ejecutar(tmp_path, root=root, cortar=lambda script: fallo)
    datos, (h,) = check.revisar(s, [php], _HOY)
    assert datos == {} and (h.riesgo, h.orden) == ("info", "")
    assert "no se pudo revisar" in h.evidencia and sin_red == []


@_SH
@pytest.mark.parametrize(
    "fallo",
    [(255, ""), (255, "WIE\tini.memory_limit\t1"), "tiempo"],
    ids=["255", "255-a-medias", "tiempo"],
)
def test_si_no_se_pudo_leer_user_ini_no_se_juzgan_los_limites(tmp_path, fallo):
    s, _ = _ejecutar(
        tmp_path,
        user_ini="memory_limit = 512M\n",
        cortar=lambda script: fallo if ".user.ini" in script else None,
    )
    datos = php.recoger(s)
    assert datos["version"] == "8.4" and datos["user_ini"] is None
    (h,) = php.interpretar(datos, _HOY)
    assert (h.riesgo, h.confianza) == ("info", "desconocido") and ".user.ini" in h.evidencia


def test_php_va_detras_de_server():
    assert inspectors.INSPECTORES[:2] == [server, php] and web in inspectors.INSPECTORES
    assert php.NOMBRE == "php" and not getattr(php, "NECESITA_WORDPRESS", False)


def test_se_puede_importar_el_primero():
    r = subprocess.run(
        [sys.executable, "-c", "import wie.inspectors.php"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr
