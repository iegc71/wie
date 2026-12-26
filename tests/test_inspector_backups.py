"""Inspector de salvas: nada se conecta.

El script corre en un `sh` local con el `wie-salva` de verdad sobre carpetas
temporales, y un `wp` de pega para la lista de plugins.
"""

import json
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from falsos import sitio_falso  # antes que wie.check
import wie.check as check
import wie.inspectors as inspectors
from wie.inspectors import backups, ssl_dns, web
from wie.session import WieError

_HOY = date(2026, 12, 26)
_SH = pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
_PROGRAMA_REAL = Path(backups.__file__).parent.parent / "servidor" / "wie_salva.py"


def _hace(horas):
    return (datetime.now(timezone.utc) - timedelta(hours=horas)).isoformat(timespec="seconds")


def _ejecutar(
    tmp_path, *, programa=True, config=True, otros=None, raiz=None, activo=True,
    ultima=1, error="", comprobacion=None, montaje="/", plugins=(), wp_codigo=0,
    root=True, cortar=None, estado_json=None, config_json=None, programa_texto=None,
):
    """El `Sitio` sobre un servidor de pega en `tmp_path`, y las órdenes que recibe.

    `ultima` son las horas desde la última salva correcta (None: no hubo ninguna).
    `otros` son más sitios de la configuración: {nombre: (raíz, horas, error)}.
    `plugins` son pares (nombre, estado) que contesta `wp plugin list`.
    """
    sbin, etc, lib, bin_ = (tmp_path / n for n in ("sbin", "etc", "lib", "bin"))
    htdocs = tmp_path / "htdocs"
    for carpeta in (sbin, etc, lib, bin_, htdocs, tmp_path / "salvas"):
        carpeta.mkdir(exist_ok=True)
    if programa:
        if programa_texto is None:
            shutil.copy(_PROGRAMA_REAL, sbin / "wie-salva")
        else:
            (sbin / "wie-salva").write_text(programa_texto)

    sitios, anotado = {}, {}
    if otros:
        for nombre, (otra, horas, fallo) in otros.items():
            sitios[nombre] = {"raiz": str(otra), "config": f"{otra}/wp-config.php", "activo": True}
            anotado[nombre] = {"ultima_ok": _hace(horas), "error": fallo}
    if raiz != "":  # "": el sitio no está en las salvas
        sitios["ejemplo.com"] = {
            "raiz": str(raiz or htdocs), "config": f"{htdocs}/wp-config.php", "activo": activo,
        }
        datos = {"error": error}
        if ultima is not None:
            datos["ultima_ok"] = _hace(ultima)
        if comprobacion is not None:
            datos["comprobacion_ok"] = comprobacion
        anotado["ejemplo.com"] = datos
    if config:
        (etc / "salvas.json").write_text(config_json or json.dumps({
            "destino": str(tmp_path / "salvas"), "montaje": montaje, "uuid": "",
            "hora": "03:00", "sitios": sitios,
        }))
        (lib / "estado.json").write_text(estado_json or json.dumps(anotado))

    lista = json.dumps([{"name": n, "status": e} for n, e in plugins])
    wp = bin_ / "wp"
    wp.write_text(
        "#!/bin/sh\n"
        f'printf "%s\\n" "$*" >> {shlex.quote(str(tmp_path / "wp.log"))}\n'
        f"printf '%s\\n' {shlex.quote(lista)}\nexit {wp_codigo}\n"
    )
    wp.chmod(0o755)

    s = sitio_falso([])
    s.root = root
    s.remoto.root = str(htdocs)
    s.remoto.wpbin = str(wp)
    enviados = []

    def lanzar(script, **kwargs):
        enviados.append((script, kwargs))
        if cortar is not None and (fallo := cortar(script)) is not None:
            if fallo == "tiempo":
                raise WieError("el VPS tardó demasiado en responder.")
            return subprocess.CompletedProcess([], fallo[0], fallo[1], "")
        local = script.replace("/usr/local/sbin/wie-salva", str(sbin / "wie-salva"))
        local = local.replace("/usr/bin/python3", shlex.quote(sys.executable))
        if kwargs.get("sitio", True):
            local = s.remoto.cabecera() + local
        r = subprocess.run(
            [shutil.which("sh"), "-c", local],
            env={"PATH": "/usr/bin:/bin", "WIE_ETC": str(etc), "WIE_ESTADO": str(lib)},
            capture_output=True, check=False,
        )
        return subprocess.CompletedProcess(
            [], r.returncode, r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"),
        )

    def como_root(script, **kwargs):
        return lanzar(script, como_root=True, sitio=False, **kwargs)

    s.remoto.run = lanzar
    s.remoto.como_root = como_root
    return s, enviados


def _revisar(tmp_path, **opciones):
    s, _ = _ejecutar(tmp_path, **opciones)
    datos = backups.recoger(s)
    return datos, backups.interpretar(datos, _HOY)


def _riesgos(hallazgos):
    return [(h.riesgo, h.confianza) for h in hallazgos]


def _todo(datos, hallazgos) -> str:
    """Lo que sale por pantalla y por `--json`."""
    return json.dumps(
        {"datos": datos, "hallazgos": [asdict(h) for h in hallazgos]}, ensure_ascii=False
    )


# Criterio 1: más de 48 horas sin salva


@_SH
def test_la_salva_de_hace_49_horas_es_riesgo_alto(tmp_path):
    datos, (h,) = _revisar(tmp_path, ultima=49)
    assert h.riesgo == "alto" and h.confianza == "confirmado"
    assert "49 horas" in h.evidencia and h.orden == "wie backup status"
    assert datos["salvas"]["incluido"] is True


@_SH
def test_la_salva_de_hace_47_horas_no_avisa(tmp_path):
    datos, hallazgos = _revisar(tmp_path, ultima=47)
    assert hallazgos == [] and datos["salvas"]["incluido"] is True


@_SH
def test_incluido_sin_ninguna_salva_correcta_es_alto(tmp_path):
    _, (h,) = _revisar(tmp_path, ultima=None, plugins=[("updraftplus", "active")])
    assert h.riesgo == "alto" and "ninguna salva correcta" in h.evidencia


@_SH
def test_el_ultimo_intento_con_error_es_alto_y_no_se_copia_su_texto(tmp_path):
    datos, hallazgos = _revisar(tmp_path, error="falló restic: DB_PASSWORD=s3cr3t juan@correo.com")
    (h,) = hallazgos
    assert h.riesgo == "alto" and "falló" in h.evidencia
    assert "s3cr3t" not in _todo(datos, hallazgos) and "juan@" not in _todo(datos, hallazgos)


@_SH
def test_la_verificacion_fallida_es_alto(tmp_path):
    _, (h,) = _revisar(tmp_path, comprobacion=False)
    assert h.riesgo == "alto" and "verificación" in h.evidencia


@_SH
def test_el_volumen_sin_montar_es_alto(tmp_path):
    _, (h,) = _revisar(tmp_path, montaje=str(tmp_path / "no-montado"))
    assert h.riesgo == "alto" and "volumen" in h.evidencia


# Criterio 2: sin salvas de `wie` pero con un plugin de copias activo


_SIN_SALVAS = {
    "sin_programa": {"programa": False},
    "sin_configurar": {"config": False},
    "no_incluido": {"raiz": ""},
    "ya_no_se_salva": {"activo": False},
}


@_SH
@pytest.mark.parametrize("caso", _SIN_SALVAS)
@pytest.mark.parametrize(
    "plugin", ["updraftplus", "duplicator", "backwpup", "all-in-one-wp-migration"]
)
def test_sin_salvas_con_plugin_de_copias_activo_es_bajo(tmp_path, caso, plugin):
    datos, (h,) = _revisar(tmp_path, plugins=[(plugin, "active")], **_SIN_SALVAS[caso])
    assert h.riesgo == "bajo" and plugin in h.evidencia and h.orden == "wie backup schedule"
    assert datos["plugins"] == [plugin]


@_SH
@pytest.mark.parametrize("caso", _SIN_SALVAS)
def test_sin_salvas_y_sin_plugin_es_medio(tmp_path, caso):
    otros = [("updraftplus", "inactive"), ("akismet", "active")]
    _, (h,) = _revisar(tmp_path, plugins=otros, **_SIN_SALVAS[caso])
    assert h.riesgo == "medio" and h.confianza == "confirmado"
    assert h.orden == "wie backup schedule"


@_SH
def test_plugin_activo_en_toda_la_red_cuenta(tmp_path):
    _, (h,) = _revisar(tmp_path, programa=False, plugins=[("backwpup", "active-network")])
    assert h.riesgo == "bajo"


@_SH
def test_la_lista_de_plugins_no_carga_plugins_ni_temas(tmp_path):
    _revisar(tmp_path, programa=False)
    orden = (tmp_path / "wp.log").read_text()
    assert "plugin list" in orden and "--skip-plugins" in orden and "--skip-themes" in orden


@_SH
@pytest.mark.parametrize("opciones", [{"wp_codigo": 1}, {"cortar": "wp"}])
def test_sin_salvas_y_sin_poder_ver_los_plugins_no_es_medio(tmp_path, opciones):
    if opciones.get("cortar"):
        opciones = {"cortar": lambda script: (255, "") if "plugin list" in script else None}
    _, (h,) = _revisar(tmp_path, programa=False, plugins=[("updraftplus", "active")], **opciones)
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert "no está instalado" in h.evidencia


# Servidores compartidos: solo las salvas de este sitio


@_SH
def test_las_salvas_de_otro_sitio_no_cuentan_ni_salen(tmp_path):
    otra = tmp_path / "vecino" / "htdocs"
    otra.mkdir(parents=True)
    datos, hallazgos = _revisar(tmp_path, raiz="", otros={"vecino.org": (otra, 1, "")})
    assert _riesgos(hallazgos) == [("medio", "confirmado")]
    assert "vecino" not in _todo(datos, hallazgos)


@_SH
def test_el_error_de_otro_sitio_no_se_atribuye_a_este(tmp_path):
    otra = tmp_path / "vecino"
    otra.mkdir()
    _, hallazgos = _revisar(tmp_path, otros={"vecino.org": (otra, 200, "falló")})
    assert hallazgos == []


@_SH
def test_el_mismo_nombre_con_otra_carpeta_no_es_este_sitio(tmp_path):
    otra = tmp_path / "htdocs-antigua"
    otra.mkdir()
    _, hallazgos = _revisar(tmp_path, raiz=otra)
    assert _riesgos(hallazgos) == [("medio", "confirmado")]


@_SH
def test_el_sitio_se_reconoce_por_la_carpeta_aunque_sea_con_un_enlace(tmp_path):
    (tmp_path / "enlace").symlink_to(tmp_path / "htdocs")
    datos, hallazgos = _revisar(tmp_path, raiz=tmp_path / "enlace")
    assert hallazgos == [] and datos["salvas"]["incluido"] is True


@_SH
def test_con_dos_entradas_de_la_misma_carpeta_vale_la_mas_reciente(tmp_path):
    _, hallazgos = _revisar(
        tmp_path, ultima=300, otros={"ejemplo.com-2": (tmp_path / "htdocs", 1, "")},
    )
    assert hallazgos == []


# Lo que no se ha podido mirar es «desconocido»


@_SH
def test_sin_root_con_el_programa_instalado_es_desconocido(tmp_path):
    s, enviados = _ejecutar(tmp_path, root=False, ultima=300)
    datos = backups.recoger(s)
    (h,) = backups.interpretar(datos, _HOY)
    assert (h.riesgo, h.confianza) == ("info", "desconocido") and "root" in h.evidencia
    assert not any(k.get("como_root") for _, k in enviados)


@_SH
def test_sin_root_y_sin_programa_si_se_sabe_que_no_esta(tmp_path):
    _, hallazgos = _revisar(tmp_path, root=False, programa=False)
    assert _riesgos(hallazgos) == [("medio", "confirmado")]


@_SH
@pytest.mark.parametrize("opciones", [
    {"config_json": "{roto"},
    {"estado_json": "{roto"},
    {"estado_json": '{"ejemplo.com": {"ultima_ok": "ayer"}}'},
    {"programa_texto": "raise SystemExit(1)\n"},
    {"programa_texto": "print('[]')\n"},
    {"programa_texto": "print('no soy JSON')\n"},
    {"programa_texto": "print('{\"sitios\": {\"x\": 7}}')\n"},
])
def test_si_el_programa_no_contesta_bien_es_desconocido(tmp_path, opciones):
    datos, (h,) = _revisar(tmp_path, **opciones)
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert datos["salvas"] is None


@_SH
@pytest.mark.parametrize("salida", [
    "no es JSON", "[]", "7", '{"incluido": "no"}', '{"incluido": true, "horas": "49"}',
    '{"incluido": true, "horas": NaN}', "[" * 100_000,
])
def test_una_respuesta_rara_es_desconocido(tmp_path, salida):
    texto = f"WIE\tprograma\tyes\nWIE\tsalvas\t{salida}\nWIE\tfin\tok\n"
    _, (h,) = _revisar(tmp_path, cortar=lambda script: (0, texto) if "wie-salva" in script else None)
    assert (h.riesgo, h.confianza) == ("info", "desconocido")


@_SH
@pytest.mark.parametrize("fallo", [
    (255, ""), (255, "WIE\tprograma\tyes\n"), (1, "WIE\tprograma\tno\n"), (0, ""), "tiempo",
])
def test_un_corte_deja_el_inspector_sin_revisar(tmp_path, monkeypatch, fallo):
    s, _ = _ejecutar(tmp_path, cortar=lambda script: fallo)
    with pytest.raises(WieError):
        backups.recoger(s)
    monkeypatch.setattr(inspectors, "INSPECTORES", [backups])
    datos, (h,) = check.revisar(s, [backups], _HOY)
    assert datos == {} and (h.riesgo, h.confianza) == ("info", "desconocido")


def test_va_despues_de_ssl_y_funciona_sin_wordpress():
    lista = inspectors.INSPECTORES
    assert lista.index(ssl_dns) < lista.index(backups) < lista.index(web)
    assert backups.NOMBRE == "backups"
    assert not getattr(backups, "NECESITA_WORDPRESS", False)
