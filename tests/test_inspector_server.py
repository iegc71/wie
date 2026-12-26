"""Inspector del servidor: nada se conecta; el script se prueba con órdenes falsas."""

import json
import shlex
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from falsos import sitio_falso  # antes que wie.check
import wie.check as check
import wie.inspectors as inspectors
from wie.inspectors import server
from wie.session import WieError

_HOY = date(2026, 12, 25)


def _datos(**cambios):
    """Un servidor sano."""
    datos = {
        "sitio": "ejemplo.com",
        "root": True,
        "servicios": {"nginx": "active", "mariadb": "active", "php8.2-fpm": "active"},
        "discos": {"/": {"usado": 71, "libre_kb": 20_000_000}},
        "inodos": 12,
        "memoria": {"MemTotal": 4_000_000, "MemAvailable": 2_000_000},
        "carga": "0.10 0.20 0.30 2",
        "reinicio": False,
        "nginx_t": "ok",
        "oom": 0,
    }
    datos.update(cambios)
    return datos


def _riesgos(**cambios):
    return [h.riesgo for h in server.interpretar(_datos(**cambios), _HOY)]


# Criterio 1: cada fila de la tabla


def test_un_servidor_sano_no_tiene_hallazgos():
    assert server.interpretar(_datos(), _HOY) == []


@pytest.mark.parametrize("estado", ["inactive", "failed", "activating"])
def test_un_servicio_habilitado_parado_es_alto_y_manda_a_rescue(estado):
    (h,) = server.interpretar(_datos(servicios={"nginx": estado}), _HOY)
    assert (h.riesgo, h.confianza, h.orden) == ("alto", "confirmado", "wie rescue ejemplo.com")
    assert h.recurso == "servicio nginx" and estado in h.evidencia


@pytest.mark.parametrize(
    "usado, riesgos", [(84, []), (85, ["medio"]), (94, ["medio"]), (95, ["alto"]), (100, ["alto"])]
)
def test_disco(usado, riesgos):
    assert _riesgos(discos={"/": {"usado": usado, "libre_kb": 1000}}) == riesgos


def test_cada_disco_se_mira_aparte():
    discos = {"/": {"usado": 50, "libre_kb": 1}, "/var/www": {"usado": 96, "libre_kb": 2048}}
    (h,) = server.interpretar(_datos(discos=discos), _HOY)
    assert h.recurso == "disco /var/www" and "96 %" in h.evidencia and "2.0 MB" in h.evidencia


@pytest.mark.parametrize("inodos, riesgos", [(89, []), (90, ["alto"]), (None, [])])
def test_inodos(inodos, riesgos):
    assert _riesgos(inodos=inodos) == riesgos


def test_nginx_t_mal_es_alto():
    (h,) = server.interpretar(_datos(nginx_t="mal"), _HOY)
    assert h.riesgo == "alto" and "reinicio fallará" in h.evidencia


@pytest.mark.parametrize("oom, riesgos", [(0, []), (1, ["medio"]), (None, [])])
def test_procesos_muertos_por_memoria(oom, riesgos):
    assert _riesgos(oom=oom) == riesgos


@pytest.mark.parametrize(
    "memoria, riesgos",
    [
        ({"MemTotal": 1000, "MemAvailable": 49}, ["medio"]),
        ({"MemTotal": 1000, "MemAvailable": 50}, []),
        ({"MemTotal": 1000, "MemAvailable": 0}, ["medio"]),
        ({"MemTotal": 1000}, []),  # núcleos antiguos no dan MemAvailable
        ({}, []),
    ],
)
def test_memoria_disponible(memoria, riesgos):
    assert _riesgos(memoria=memoria) == riesgos


def test_reinicio_pendiente_es_bajo():
    assert _riesgos(reinicio=True) == ["bajo"]


def test_un_servicio_con_varios_nombres_sale_una_vez():
    servicios = {
        "mariadb": "failed", "mysql": "failed", "mysqld": "failed",
        "redis-server": "inactive", "redis": "inactive",
    }
    hallazgos = server.interpretar(_datos(servicios=servicios), _HOY)
    assert [h.recurso for h in hallazgos] == ["servicio mariadb", "servicio redis-server"]


# El script, con órdenes falsas


_SYSTEMCTL = r"""
case "$1" in
  is-active)
    case "$2" in
      nginx) echo active;;
      mariadb|php8.3-fpm.service) echo failed; exit 3;;
      *) echo inactive; exit 3;;
    esac;;
  is-enabled)
    case "$2" in
      nginx|mariadb|php8.2-fpm.service|php8.3-fpm.service) echo enabled;;
      apache2|php7.4-fpm.service) echo disabled; exit 1;;
      httpd) echo alias;;  # de apache2, desactivado
      *) exit 1;;
    esac;;
  list-units)
    printf '%s loaded %s x PHP\n' php7.4-fpm.service inactive php8.2-fpm.service active \
      php8.3-fpm.service failed;;
esac
"""
_RAIZ = "/var/www/ejemplo.com/htdocs"
# Contesta por las rutas que recibe; la raíz del sitio está en otro montaje.
_DF = r"""
opcion=$1; shift
case "$opcion" in
  -Pk) echo 'Filesystem 1024-blocks Used Available Capacity Mounted'
       for ruta; do
         case "$ruta" in
           /) echo '/dev/a 100 90 10 90% /';;
           /var/www/ejemplo.com/htdocs) echo '/dev/b 200 100 100 50% /var/www';;
         esac
       done;;
  -Pi) echo 'Filesystem Inodes IUsed IFree IUse% Mounted'
       case "$1" in
         /var/www/ejemplo.com/htdocs) echo '/dev/b 100 91 9 91% /var/www';;
       esac;;
esac
"""


def _ejecutar_script(tmp_path, *, root=True, disponible=500_000, reinicio=False):
    """`recoger` de principio a fin, con el script en un `sh` local.

    `/proc/meminfo` y la marca de reinicio se cambian por ficheros de `tmp_path`.
    """
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        "MemTotal:        1000000 kB\nMemFree:           20000 kB\n"
        f"MemAvailable:    {disponible} kB\nSwapTotal:        2000 kB\nSwapFree:         1000 kB\n"
    )
    marca = tmp_path / "reboot-required"
    if reinicio:
        marca.touch()
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    falsas = {
        "systemctl": _SYSTEMCTL,
        "df": _DF,
        "nproc": "echo 2",
        "nginx": "exit 1",
        "journalctl": "echo 'Out of memory: Killed process 1'; echo otra",
    }
    for nombre, cuerpo in falsas.items():
        (bin_ / nombre).write_text(f"#!/bin/sh\n{cuerpo}\n")
        (bin_ / nombre).chmod(0o755)

    enviados = []

    def ejecutar(script, **kwargs):
        enviados.append((script, kwargs))
        local = script.replace("/proc/meminfo", shlex.quote(str(meminfo)))
        local = local.replace("/var/run/reboot-required", shlex.quote(str(marca)))
        return subprocess.run(
            [shutil.which("sh"), "-c", local],
            env={"PATH": f"{bin_}:/usr/bin:/bin"},
            capture_output=True, text=True, check=False,
        )

    s = sitio_falso([])
    s.root = root
    s.remoto.run = ejecutar
    s.remoto.como_root = ejecutar
    return server.recoger(s), enviados


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
def test_recoger_lee_el_servidor(tmp_path):
    datos, ((script, _),) = _ejecutar_script(tmp_path)
    assert datos["sitio"] == "ejemplo.com" and datos["root"] is True
    assert datos["discos"] == {
        "/": {"usado": 90, "libre_kb": 10},
        "/var/www": {"usado": 50, "libre_kb": 100},
    }
    assert datos["inodos"] == 91
    assert datos["nginx_t"] == "mal" and datos["oom"] == 1
    assert f"R={_RAIZ}\n" in script
    json.dumps(datos)


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
@pytest.mark.parametrize("reinicio", [True, False])
def test_lo_leido_de_la_memoria_y_del_reinicio_llega_a_los_hallazgos(tmp_path, reinicio):
    datos, _ = _ejecutar_script(tmp_path, disponible=10_000, reinicio=reinicio)
    assert datos["memoria"] == {
        "MemTotal": 1_000_000, "MemAvailable": 10_000, "SwapTotal": 2000, "SwapFree": 1000,
    }
    assert datos["reinicio"] is reinicio
    riesgos = {(h.recurso, h.tipo): h.riesgo for h in server.interpretar(datos, _HOY)}
    assert riesgos[("memoria", "poca memoria")] == "medio"
    assert riesgos.get(("servidor", "reinicio pendiente")) == ("bajo" if reinicio else None)


# Criterio 2: lo que no está instalado no se menciona


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
def test_solo_cuentan_los_servicios_habilitados(tmp_path):
    datos, _ = _ejecutar_script(tmp_path)
    assert datos["servicios"] == {
        "nginx": "active", "mariadb": "failed", "php8.2-fpm": "active", "php8.3-fpm": "failed",
    }
    hallazgos = server.interpretar(datos, _HOY)
    texto = " ".join(f"{h.recurso} {h.evidencia}" for h in hallazgos)
    for ausente in ("apache", "httpd", "redis", "valkey", "mysql", "php7.4"):
        assert ausente not in texto


def test_un_estado_que_no_se_pudo_preguntar_no_es_un_servicio_parado():
    assert _riesgos(servicios={"nginx": ""}) == []


# Criterio 3: sin root


@pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
def test_sin_root_no_se_prueba_lo_que_lo_necesita(tmp_path):
    datos, ((script, kwargs),) = _ejecutar_script(tmp_path, root=False)
    assert kwargs["como_dueno"] is False and kwargs["sitio"] is False
    assert "nginx -t" not in script and "journalctl" not in script
    assert datos["root"] is False and datos["nginx_t"] is None and datos["oom"] is None
    assert datos["servicios"]["nginx"] == "active" and datos["inodos"] == 91


def test_sin_root_hay_datos_y_un_info_que_lo_explica():
    datos = _datos(root=False, nginx_t=None, oom=None, inodos=95)
    alto, info = server.interpretar(datos, _HOY)
    assert alto.riesgo == "alto"
    assert (info.riesgo, info.confianza) == ("info", "desconocido")
    assert "sin root" in info.evidencia and "nginx" in info.evidencia


def test_con_root_se_usa_como_root():
    s = sitio_falso([("systemctl", 0, "WIE\tfin\tok\n")])
    usados = []
    como_root = s.remoto.como_root
    s.remoto.como_root = lambda script, **k: usados.append(k) or como_root(script, **k)
    server.recoger(s)
    (opciones,) = usados
    assert opciones["timeout"] > 0


# Un corte de SSH no es un servidor roto


_A_MEDIAS = "WIE\tservicio.nginx\t\nWIE\tservicio.mariadb\tfai\nWIE\tdisco./\t99"


def _agotado():
    raise WieError("el VPS tardó demasiado en responder.")


@pytest.mark.parametrize("root", [True, False])
@pytest.mark.parametrize(
    "regla",
    [(255, ""), (255, _A_MEDIAS), (1, ""), (0, _agotado)],
    ids=["255", "255-a-medias", "sudo-falla", "tiempo"],
)
def test_si_el_script_no_termina_es_info(root, regla):
    s = sitio_falso([("systemctl", *regla)])
    s.root = root
    datos, (h,) = check.revisar(s, [server], _HOY)
    assert datos == {} and (h.riesgo, h.orden) == ("info", "")
    assert "no se pudo revisar" in h.evidencia


def test_server_va_el_primero_de_la_lista():
    assert inspectors.INSPECTORES[0] is server and server.NOMBRE == "server"


def test_se_puede_importar_el_primero():
    r = subprocess.run(
        [sys.executable, "-c", "import wie.inspectors.server"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr
