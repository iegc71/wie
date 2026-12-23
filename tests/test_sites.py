"""Sitios recordados y apunte de cambios: todo en la carpeta personal de prueba."""

import json
import os
import stat
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from falsos import sitio_falso  # antes que wie.session
from test_session import _abrir, _candidatos, _reglas, _simular_ssh, _web
import wie.importar as im
import wie.session as session
import wie.sites as sites
from wie.cli import app

runner = CliRunner()
_POSIX = pytest.mark.skipif(os.name == "nt", reason="Windows no tiene permisos POSIX")


def _fichero() -> Path:
    return Path.home() / ".wie" / "sites.json"


def _historial() -> Path:
    return Path.home() / ".wie" / "history.jsonl"


def _escribir(contenido) -> bytes:
    _fichero().parent.mkdir(exist_ok=True)
    if isinstance(contenido, dict):
        contenido = json.dumps(contenido)
    if isinstance(contenido, str):
        contenido = contenido.encode()
    _fichero().write_bytes(contenido)
    return contenido


def _leidos() -> dict:
    return json.loads(_fichero().read_text(encoding="utf-8"))


def _clave(tmp_path, nombre="clave") -> Path:
    ruta = tmp_path / nombre
    ruta.touch()
    return ruta


def _entrada(servidor="deploy@203.0.113.5", identity=None, port=None):
    return {"servidor": servidor, "identity": identity, "port": port, "visto": "2026-12-01"}


def _conexiones(monkeypatch):
    """Simula SSH y apunta con qué se conecta: (servidor, clave, puerto)."""
    _simular_ssh(monkeypatch, _reglas())
    hechas = []
    monkeypatch.setattr(
        session, "_conectar",
        lambda servidor, opciones, identity, port, **k: hechas.append((servidor, identity, port)),
    )
    return hechas


def test_los_tests_no_tocan_la_carpeta_personal_real(tmp_path):
    assert Path.home() == tmp_path


# --- Usar lo guardado ------------------------------------------------------


def test_un_dominio_guardado_usa_su_servidor_clave_y_puerto(monkeypatch, tmp_path):
    clave = _clave(tmp_path)
    _escribir({"ejemplo.com": _entrada(identity=str(clave), port=2222)})
    hechas = _conexiones(monkeypatch)
    with _abrir(servidor=" Ejemplo.COM ", sitio=None) as s:
        assert (s.servidor, s.dominio) == ("deploy@203.0.113.5", "ejemplo.com")
    assert hechas == [("deploy@203.0.113.5", clave, 2222)]


@pytest.mark.parametrize("as_json", [False, True])
def test_un_dominio_guardado_con_otro_sitio_es_un_error_sin_conectar(monkeypatch, capsys, as_json):
    antes = _escribir({"ejemplo.com": _entrada()})
    remoto, _ = _simular_ssh(monkeypatch, _reglas())
    monkeypatch.setattr(session, "_conectar", lambda *a, **k: pytest.fail("ha conectado"))
    with pytest.raises(typer.Exit) as salida:
        with _abrir(servidor="ejemplo.com", sitio="otro.com", as_json=as_json):
            pytest.fail("ha abierto un sitio")
    assert salida.value.exit_code == 1 and remoto.llamadas == []
    out, err = capsys.readouterr()
    mensaje = json.loads(out)["error"] if as_json else err
    assert "`wie prueba ejemplo.com`" in mensaje
    assert "`wie prueba usuario@host otro.com`" in mensaje
    assert _fichero().read_bytes() == antes


@pytest.mark.parametrize("as_json", [False, True])
def test_un_dominio_guardado_repetido_como_sitio_sigue(monkeypatch, capsys, as_json):
    _escribir({"ejemplo.com": _entrada()})
    hechas = _conexiones(monkeypatch)
    with _abrir(servidor="ejemplo.com", sitio=" Ejemplo.COM ", as_json=as_json) as s:
        assert s.dominio == "ejemplo.com"
    assert hechas == [("deploy@203.0.113.5", None, None)]
    assert "Error" not in "".join(capsys.readouterr())


@pytest.mark.parametrize("servidor", ["u@ejemplo.com", "otro.com", "vps"])
def test_lo_que_no_es_un_dominio_guardado_se_usa_tal_cual(monkeypatch, servidor):
    _escribir({"ejemplo.com": _entrada(), "u@ejemplo.com": _entrada(), "vps": _entrada()})
    hechas = _conexiones(monkeypatch)
    with _abrir(servidor=servidor):
        pass
    assert hechas == [(servidor, None, None)]


@pytest.mark.parametrize("escribe_clave, puerto", [(True, None), (False, 22), (True, 22)])
def test_la_clave_y_el_puerto_escritos_mandan(monkeypatch, tmp_path, escribe_clave, puerto):
    guardada, escrita = _clave(tmp_path, "guardada"), _clave(tmp_path, "escrita")
    _escribir({"ejemplo.com": _entrada(identity=str(guardada), port=2222)})
    hechas = _conexiones(monkeypatch)
    identity = escrita if escribe_clave else None
    with session.abrir_sitio("ejemplo.com", None, identity, puerto, comando="x", as_json=False):
        pass
    esperada = escrita if escribe_clave else guardada
    assert hechas == [("deploy@203.0.113.5", esperada, puerto or 2222)]
    assert _leidos()["ejemplo.com"]["identity"] == str(esperada)


def test_con_otra_clave_escrita_no_importa_que_la_guardada_ya_no_exista(monkeypatch, tmp_path):
    escrita = _clave(tmp_path)
    _escribir({"ejemplo.com": _entrada(identity="/no/existe")})
    hechas = _conexiones(monkeypatch)
    with _abrir(servidor="ejemplo.com", identity=escrita):
        pass
    assert hechas == [("deploy@203.0.113.5", escrita, None)]


_NO_VALIDAS = [
    {"servidor": "-oProxyCommand=x"},
    {"servidor": "-Fx"},
    {"servidor": "-v"},
    {"servidor": "u@vps; rm -rf /"},
    {"servidor": "u@vps\n"},
    {"servidor": 5},
    {},
    _entrada(identity="/no/existe"),
    _entrada(identity=5),
    _entrada(identity=""),
    _entrada(identity="clave\u0000"),
    _entrada(port=0),
    _entrada(port=65536),
    _entrada(port="22"),
    _entrada(port=True),
]


@pytest.mark.parametrize("entrada", _NO_VALIDAS)
def test_una_entrada_no_valida_se_ignora_y_se_dice(monkeypatch, capsys, entrada):
    _escribir({"ejemplo.com": entrada})
    hechas = _conexiones(monkeypatch)
    with _abrir(servidor="ejemplo.com"):
        pass
    assert hechas == [("ejemplo.com", None, None)]
    assert "no es válido" in capsys.readouterr().err


def test_una_entrada_no_valida_no_se_borra_al_guardar_otra(monkeypatch):
    otra = _entrada(identity="/disco/sin/montar")
    _escribir({"otro.com": otra})
    _conexiones(monkeypatch)
    with _abrir():
        pass
    assert _leidos()["otro.com"] == otra and set(_leidos()) == {"otro.com", "ejemplo.com"}


def test_lo_guardado_no_se_salta_las_comprobaciones(monkeypatch, capsys):
    antes = _escribir({"ejemplo.com": _entrada()})
    _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(_web("otro.com"), _web("mas.com"))))
    with pytest.raises(typer.Exit) as salida:
        with _abrir(servidor="ejemplo.com", sitio=None, as_json=True):
            pytest.fail("ha abierto un sitio que no está")
    assert salida.value.exit_code == 1
    assert "no está entre los WordPress" in json.loads(capsys.readouterr().out)["error"]
    assert _fichero().read_bytes() == antes

    _simular_ssh(monkeypatch, _reglas(multisitio=True))
    with pytest.raises(typer.Exit):
        with _abrir(servidor="ejemplo.com", escribe=True):
            pytest.fail("es multisitio")
    assert _fichero().read_bytes() == antes


@pytest.mark.parametrize("como_dueno", [True, False])
def test_ssh_no_toma_el_servidor_por_una_opcion(monkeypatch, como_dueno):
    """Falla si se quita el `--` de `_Remoto` o de `_conectar`."""
    ordenes = []

    def run(orden, **k):
        ordenes.append(orden)
        return subprocess.CompletedProcess(orden, 0, b"", b"")

    monkeypatch.setattr(im.subprocess, "run", run)
    im._conectar("-Fx", [], None, None)
    im._Remoto("-Fx", []).run("true", como_dueno=como_dueno)
    assert len(ordenes) == 2
    for orden in ordenes:
        assert orden[orden.index("-Fx") - 1] == "--"


# --- Guardar ---------------------------------------------------------------


@pytest.mark.parametrize("as_json, escrito", [(True, None), (False, "ejemlo.com")])
def test_al_abrir_un_sitio_se_guarda(monkeypatch, tmp_path, as_json, escrito):
    _clave(tmp_path)
    monkeypatch.chdir(tmp_path)
    _simular_ssh(monkeypatch, _reglas())
    monkeypatch.setattr(im, "_preguntar", lambda *a, **k: "s")  # confirma la errata
    # Se guarda el dominio del WordPress abierto, y la clave con su ruta entera.
    with session.abrir_sitio("u@vps", escrito, Path("clave"), 2200, comando="x", as_json=as_json):
        pass
    assert _leidos() == {"ejemplo.com": {
        "servidor": "u@vps", "identity": str(tmp_path / "clave"), "port": 2200,
        "visto": date.today().isoformat(),
    }}


def test_un_fallo_dentro_del_bloque_no_quita_que_se_abrio_bien(monkeypatch):
    _simular_ssh(monkeypatch, _reglas())
    with pytest.raises(typer.Exit):
        with _abrir():
            raise session.WieError("no va.")
    assert _leidos()["ejemplo.com"]["identity"] is None


@pytest.mark.parametrize("opciones, reglas", [
    ({"escribe": True}, {"multisitio": True}),
    ({}, {"info": ""}),
    ({"as_json": True}, {"candidatos": ""}),
])
def test_si_no_se_abre_no_se_guarda(monkeypatch, opciones, reglas):
    _simular_ssh(monkeypatch, _reglas(**reglas))
    with pytest.raises(typer.Exit):
        with _abrir(**opciones):
            pytest.fail("no debía abrirse")
    assert not _fichero().exists()


_DANADOS = [
    b"{", b"", b"\xff\xfe\x00", b"[1]", b'"texto"', b"null",
    b'{"ejemplo.com": 5}', b"[" * 100000,
]


@pytest.mark.parametrize("contenido", _DANADOS, ids=range(len(_DANADOS)))
@pytest.mark.parametrize("servidor", ["u@vps", "ejemplo.com"])
def test_sites_json_danado_avisa_sigue_y_no_se_toca(monkeypatch, capsys, contenido, servidor):
    _escribir(contenido)
    _conexiones(monkeypatch)
    with _abrir(servidor=servidor, as_json=True) as s:
        session.emitir("prueba", sitio=s.dominio)
    out, err = capsys.readouterr()
    assert json.loads(out) == {"command": "prueba", "sitio": "ejemplo.com"}
    assert err.count("sites.json") == 1
    assert _fichero().read_bytes() == contenido
    assert os.listdir(_fichero().parent) == ["sites.json"]


def test_sites_json_que_no_se_puede_leer_tambien_avisa(monkeypatch, capsys):
    _fichero().mkdir(parents=True)
    _conexiones(monkeypatch)
    with _abrir():
        pass
    assert "sites.json" in capsys.readouterr().err
    assert _fichero().is_dir()


def test_sites_json_con_bom_se_lee(monkeypatch):
    _escribir("﻿" + json.dumps({"ejemplo.com": _entrada()}))
    hechas = _conexiones(monkeypatch)
    with _abrir(servidor="ejemplo.com"):
        pass
    assert hechas[0][0] == "deploy@203.0.113.5"


@_POSIX
def test_los_ficheros_nacen_con_600_y_la_carpeta_con_700(monkeypatch):
    _simular_ssh(monkeypatch, _reglas())
    # Sin máscara y sin poder corregir después: el permiso es el de creación.
    monkeypatch.setattr(os, "chmod", lambda *a, **k: pytest.fail("corrige después"))
    monkeypatch.setattr(os, "fchmod", lambda *a, **k: pytest.fail("corrige después"))
    mascara = os.umask(0)
    try:
        with _abrir() as s:
            session.anotar(s, "prueba", "hecho")
    finally:
        os.umask(mascara)
    modos = [stat.S_IMODE(r.stat().st_mode) for r in (_fichero().parent, _fichero(), _historial())]
    assert modos == [0o700, 0o600, 0o600]


def test_si_no_se_puede_guardar_avisa_y_sigue(monkeypatch, capsys):
    antes = _escribir({"otro.com": _entrada()})
    _simular_ssh(monkeypatch, _reglas())

    def lleno(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "replace", lleno)
    with _abrir(as_json=True):
        session.emitir("prueba")
    out, err = capsys.readouterr()
    assert json.loads(out) == {"command": "prueba"}
    assert "no pude guardar" in err and "No space left" in err
    assert _fichero().read_bytes() == antes
    assert os.listdir(_fichero().parent) == ["sites.json"]  # sin temporales


def test_si_la_carpeta_es_un_fichero_avisa_y_sigue(monkeypatch, capsys):
    (Path.home() / ".wie").write_text("", encoding="utf-8")
    _simular_ssh(monkeypatch, _reglas())
    with _abrir() as s:
        session.anotar(s, "prueba", "hecho")
    assert "history.jsonl" in capsys.readouterr().err


_ANIDADO = '{"otro.com": {"x": ' + "[" * 5000 + "]" * 5000 + "}}"


def _demasiado_anidado(*a, **k):
    raise RecursionError("maximum recursion depth exceeded")


# Según la versión de Python, 5.000 niveles fallan al leer o al escribir.
@pytest.mark.parametrize("falla_al_escribir", [False, True])
def test_un_json_muy_anidado_avisa_y_sigue(monkeypatch, capsys, falla_al_escribir):
    antes = _escribir({"otro.com": _entrada()} if falla_al_escribir else _ANIDADO)
    if falla_al_escribir:
        monkeypatch.setattr(sites.json, "dump", _demasiado_anidado)
    _simular_ssh(monkeypatch, _reglas())
    with _abrir(as_json=True):
        sys.stdout.write("{}")
    out, err = capsys.readouterr()
    assert out == "{}" and "sites.json" in err
    assert _fichero().read_bytes() == antes
    assert os.listdir(_fichero().parent) == ["sites.json"]


@pytest.mark.parametrize("falla_al_escribir", [False, True])
def test_sites_forget_con_un_json_muy_anidado_es_un_error(monkeypatch, falla_al_escribir):
    # La anidada es la que se queda: es la que no se puede volver a escribir.
    contenido = _ANIDADO[:-1] + ', "ejemplo.com": {}}'
    antes = _escribir({"ejemplo.com": _entrada()} if falla_al_escribir else contenido)
    if falla_al_escribir:
        monkeypatch.setattr(sites.json, "dump", _demasiado_anidado)
    r = runner.invoke(app, ["sites", "forget", "ejemplo.com"], input="s\n")
    assert r.exit_code == 1 and isinstance(r.exception, SystemExit)
    assert "sites.json" in r.stderr
    assert _fichero().read_bytes() == antes


@pytest.mark.parametrize("con_clave", [False, True])
def test_una_entrada_no_valida_no_se_sustituye_hasta_olvidarla(monkeypatch, capsys, tmp_path, con_clave):
    antes = _escribir({"ejemplo.com": _entrada(identity="/disco/sin/montar", port=2222)})
    _conexiones(monkeypatch)
    # Por otra vía: con usuario@host, o con el dominio y otra clave.
    opciones = {"servidor": "ejemplo.com", "identity": _clave(tmp_path)} if con_clave else {}
    with _abrir(as_json=True, **opciones) as s:
        assert s.dominio == "ejemplo.com"
        session.emitir("prueba")
    out, err = capsys.readouterr()
    assert json.loads(out) == {"command": "prueba"}
    assert "conservo" in err and "`wie sites forget ejemplo.com`" in err
    assert _fichero().read_bytes() == antes

    r = runner.invoke(app, ["sites", "forget", "ejemplo.com"], input="s\n")
    assert r.exit_code == 0 and _leidos() == {}
    with _abrir():
        pass
    assert _leidos()["ejemplo.com"]["servidor"] == "u@vps"


# --- history.jsonl ---------------------------------------------------------


def test_anotar_apunta_una_linea_por_cambio():
    s = sitio_falso([])
    session.anotar(s, "cache flush", "cachés vaciadas")
    session.anotar(s, "update", "plugin x\ny otro\u2028más, año")
    lineas = _historial().read_text(encoding="utf-8").splitlines()
    assert len(lineas) == 2
    primera, segunda = map(json.loads, lineas)
    assert set(primera) == {"fecha", "sitio", "comando", "resumen"}
    assert (primera["sitio"], primera["comando"], primera["resumen"]) == (
        "ejemplo.com", "cache flush", "cachés vaciadas")
    assert segunda["resumen"] == "plugin x\ny otro\u2028más, año"
    assert datetime.fromisoformat(primera["fecha"]).date() == date.today()


def test_si_no_se_puede_apuntar_avisa_y_no_falla(capsys):
    _historial().mkdir(parents=True)
    session.anotar(sitio_falso([]), "update", "hecho")
    out, err = capsys.readouterr()
    assert out == "" and "history.jsonl" in err


# --- wie sites -------------------------------------------------------------


def test_sites_list_sin_nada():
    r = runner.invoke(app, ["sites", "list"])
    assert r.exit_code == 0 and "No hay sitios guardados" in r.stdout
    assert not _fichero().exists()
    r = runner.invoke(app, ["sites", "list", "--json"])
    assert json.loads(r.stdout) == {"command": "sites list", "sitios": []}


def test_sites_list_muestra_lo_guardado(tmp_path):
    clave = str(_clave(tmp_path))
    _escribir({"zeta.com": _entrada(), "alfa.com": _entrada("vps", clave, 2222)})
    r = runner.invoke(app, ["sites", "list"])
    assert r.exit_code == 0
    assert r.stdout.index("alfa.com") < r.stdout.index("zeta.com")
    assert all(texto in r.stdout for texto in ("vps", "2222", clave, "deploy@203.0.113.5"))
    r = runner.invoke(app, ["sites", "list", "--json"])
    assert json.loads(r.stdout)["sitios"][0] == {
        "dominio": "alfa.com", "servidor": "vps", "identity": clave, "port": 2222,
        "visto": "2026-12-01",
    }


def test_sites_list_ignora_lo_no_valido_y_no_escribe(tmp_path):
    antes = _escribir({
        "bien.com": {**_entrada(), "visto": "\x1b]0;x\x07ayer"},
        "mal.com": _entrada(port=0),
        "no es un dominio\x07": _entrada(),
    })
    r = runner.invoke(app, ["sites", "list", "--json"])
    assert r.exit_code == 0
    assert [s["dominio"] for s in json.loads(r.stdout)["sitios"]] == ["bien.com"]
    assert json.loads(r.stdout)["sitios"][0]["visto"] == "ayer"
    assert "mal.com" in r.stderr and "\x07" not in r.stderr
    assert _fichero().read_bytes() == antes


@pytest.mark.parametrize("args", [["sites", "list"], ["sites", "list", "--json"]])
def test_sites_list_con_el_fichero_danado(args):
    antes = _escribir("{")
    r = runner.invoke(app, args)
    assert r.exit_code == 0 and "sites.json" in r.stderr
    if "--json" in args:
        assert json.loads(r.stdout)["sitios"] == []
    assert _fichero().read_bytes() == antes


@pytest.mark.parametrize("respuesta", ["s\n", "n\n", "\n", ""])
def test_sites_forget_pregunta_antes(respuesta):
    antes = _escribir({"ejemplo.com": _entrada(), "otro.com": _entrada()})
    r = runner.invoke(app, ["sites", "forget", "Ejemplo.com"], input=respuesta)
    assert "ejemplo.com" in r.stdout and "[s/n]" in r.stdout
    if respuesta == "s\n":
        assert r.exit_code == 0 and set(_leidos()) == {"otro.com"}
    else:
        assert r.exit_code == 2 and _fichero().read_bytes() == antes


@pytest.mark.parametrize("contenido", [{"otro.com": _entrada()}, "{"])
def test_sites_forget_sin_nada_que_quitar_es_un_error(contenido):
    antes = _escribir(contenido)
    r = runner.invoke(app, ["sites", "forget", "ejemplo.com"], input="s\n")
    assert r.exit_code == 1 and "[s/n]" not in r.stdout
    assert _fichero().read_bytes() == antes


def test_sites_forget_quita_tambien_una_entrada_no_valida():
    _escribir({"mal.com": _entrada(port=0)})
    r = runner.invoke(app, ["sites", "forget", "mal.com"], input="s\n")
    assert r.exit_code == 0 and _leidos() == {}


def test_sites_forget_si_no_puede_escribir_es_un_error(monkeypatch):
    _escribir({"ejemplo.com": _entrada()})

    def denegado(*a, **k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(Path, "replace", denegado)
    r = runner.invoke(app, ["sites", "forget", "ejemplo.com"], input="s\n")
    assert r.exit_code == 1 and "Permission denied" in r.stderr


def test_la_ayuda_incluye_sites():
    r = runner.invoke(app, ["sites", "--help"])
    assert r.exit_code == 0 and "list" in r.output and "forget" in r.output
    assert "wie sites list" in [ejemplo for _, _, ejemplo in sys.modules["wie.cli"].COMMANDS]


@pytest.mark.parametrize("modulo", ["wie.sites", "wie.salva", "wie.finding", "wie.session", "wie.cli"])
def test_se_puede_importar_el_primero(modulo):
    r = subprocess.run(
        [sys.executable, "-c", f"import {modulo}"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr
