import io
import json
import os
import subprocess
from pathlib import Path

import pytest

from wie.cli import _close_control_master, _ssh_options  # antes que wie.importar
import wie.domain as dom
import wie.importar as im
import wie.plataforma as plataforma


def _como(monkeypatch, windows=False, macos=False):
    monkeypatch.setattr(plataforma, "ES_WINDOWS", windows)
    monkeypatch.setattr(plataforma, "ES_MACOS", macos)


def test_en_unix_se_multiplexa_la_conexion(monkeypatch):
    _como(monkeypatch)
    opciones = _ssh_options(None, 2222, Path("/tmp/x/control"))
    assert "ControlMaster=auto" in opciones and opciones[-2:] == ["-p", "2222"]


def test_en_windows_no_hay_multiplexado_ni_preguntas_ocultas(monkeypatch):
    _como(monkeypatch, windows=True)
    opciones = _ssh_options(None, 2222, Path("x/control"), for_scp=True)
    assert opciones == ["-o", "BatchMode=yes", "-P", "2222"]
    assert "ssh-agent" in plataforma.consejo_conexion()


def test_en_windows_no_se_llama_a_ssh_para_cerrar(monkeypatch, tmp_path):
    llamadas = []
    monkeypatch.setattr("wie.cli.ES_WINDOWS", True)
    monkeypatch.setattr("wie.cli.subprocess.run", lambda *a, **k: llamadas.append(a))
    carpeta = tmp_path / "c"
    carpeta.mkdir()
    _close_control_master(carpeta / "control", "u@h")
    assert not llamadas and not carpeta.exists()


def test_descargas_en_linux_respeta_la_carpeta_del_escritorio(monkeypatch, tmp_path):
    _como(monkeypatch)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    config = tmp_path / "user-dirs.dirs"
    assert plataforma.carpeta_descargas() == Path.home() / "Downloads"
    config.write_text('XDG_DOWNLOAD_DIR="$HOME/Descargas"\n', encoding="utf-8")
    assert plataforma.carpeta_descargas() == Path.home() / "Descargas"
    config.write_text('XDG_DOWNLOAD_DIR="$HOME/"\n', encoding="utf-8")
    assert plataforma.carpeta_descargas() == Path.home() / "Downloads"


def test_llavero_de_linux_recibe_el_secreto_por_stdin(monkeypatch):
    _como(monkeypatch)
    llamadas, guardado = [], {}

    def run(cmd, **kw):
        llamadas.append(cmd)
        if cmd[1] == "store":
            guardado["v"] = kw["input"]
        return subprocess.CompletedProcess(cmd, 0, guardado.get("v", b""), b"")

    monkeypatch.setattr(plataforma.shutil, "which", lambda n: "/usr/bin/secret-tool")
    monkeypatch.setattr(plataforma.subprocess, "run", run)
    assert plataforma.llavero_guardar("s", "u@vps", "secreto123")
    assert all("secreto123" not in " ".join(c) for c in llamadas)


def test_sin_llavero_no_falla(monkeypatch):
    _como(monkeypatch)
    monkeypatch.setattr(plataforma.shutil, "which", lambda n: None)
    assert plataforma.nombre_llavero() == ""
    assert not plataforma.llavero_guardar("s", "u", "x") and plataforma.llavero_leer("s", "u") == ""


@pytest.mark.skipif(not os.environ.get("WIE_PROBAR_LLAVERO"), reason="solo en CI: escribe en el llavero real")
def test_llavero_real_del_sistema():
    cuenta = "prueba@ci"
    assert plataforma.nombre_llavero(), "no hay llavero en esta máquina"
    assert plataforma.llavero_guardar("wie-prueba", cuenta, "ab" * 32)
    assert plataforma.llavero_leer("wie-prueba", cuenta) == "ab" * 32


def test_dns_por_https_cuando_no_hay_dig(monkeypatch):
    def sin_dig(*a, **k):
        raise FileNotFoundError

    pedidas = []

    def abrir(peticion, timeout):
        pedidas.append(peticion.full_url)
        respuesta = {"Answer": [{"type": 5, "data": "otro."}, {"type": 2, "data": "ns1.dns.com."}]}
        return io.BytesIO(json.dumps(respuesta).encode())

    monkeypatch.setattr(im.subprocess, "run", sin_dig)
    monkeypatch.setattr(dom.urllib.request, "urlopen", abrir)
    assert dom._resolver("dns.com", "NS") == ["ns1.dns.com"]
    assert "name=dns.com&type=NS" in pedidas[0]


def test_abrir_la_conexion_no_se_traga_las_respuestas(monkeypatch):
    """ssh lee la entrada aunque no la use: sin cerrarla, se come lo que se teclee o canalice."""
    vistos = []

    def run(cmd, **kw):
        vistos.append(kw.get("stdin"))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(im.subprocess, "run", run)
    im._conectar("u@h", [], None, None)
    assert vistos == [subprocess.DEVNULL]
