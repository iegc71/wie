import gzip
import io
import json
import re
import shlex
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

import wie.cli as cli
from wie import __version__
from wie.cli import (
    _download_pieces,
    _dump_db,
    _make_progress,
    _DbDumpProgress,
    _parse_table_sizes,
    _stream_wp_content_to_zip,
    _stream_wp_content_targz_to_zip,
    _parse_preflight,
    _remote_db_export_script,
    _is_subsequence,
    _parse_exportar_candidates,
    _suggest_candidate,
    app,
)


runner = CliRunner()


def test_version():
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_help_command_lists_commands():
    result = runner.invoke(app, ["help"])
    assert result.exit_code == 0
    assert "help" in result.output
    assert "migration-guide" in result.output
    assert "export" in result.output


# --- Comandos en inglés ----------------------------------------------------


NOMBRES_NUEVOS = ("export", "import", "migration-guide")
NOMBRES_VIEJOS = ("exportar", "importar", "como-migrar")


@pytest.mark.parametrize("args", [["--help"], ["help"]])
def test_la_ayuda_muestra_solo_los_nombres_en_ingles(args):
    result = runner.invoke(app, args)
    assert result.exit_code == 0
    salida = re.sub(r"\x1b\[[0-9;]*m", "", result.output)  # en CI la ayuda lleva color
    # Primera columna del listado; «importar» suelto en una descripción es el verbo.
    listados = set(re.findall(r"^[│|] ([a-z-]+)\s", salida, re.MULTILINE))
    assert set(NOMBRES_NUEVOS) <= listados
    assert not set(NOMBRES_VIEJOS) & listados
    for nombre in NOMBRES_VIEJOS:
        assert f"wie {nombre}" not in salida


@pytest.mark.parametrize(
    "viejo, nuevo, args",
    [
        ("como-migrar", "migration-guide", []),
        ("como-migrar", "migration-guide", ["--json"]),
        ("exportar", "export", ["--json"]),
        ("exportar", "export", ["user@host;id"]),
        ("importar", "import", ["--json"]),
    ],
)
def test_el_nombre_viejo_se_comporta_igual(viejo, nuevo, args):
    antes = runner.invoke(app, [viejo, *args])
    ahora = runner.invoke(app, [nuevo, *args])
    assert (ahora.exit_code, ahora.output) == (antes.exit_code, antes.output)


def test_el_error_de_import_nombra_el_comando_y_la_opcion_nuevos():
    result = runner.invoke(app, ["import", "--json"])
    data = json.loads(result.output)
    assert data["command"] == "importar"  # la clave de --json no cambia
    assert "wie import <zip> <usuario@IP> --domain <dominio> --json" in data["error"]


def _parametros(orden, args):
    """Lo que recibiría la función de `orden` con esos argumentos, sin ejecutarla."""
    comando = typer.main.get_command(app)
    for nombre in orden:
        comando = comando.commands[nombre]
    return comando.make_context(orden[-1], list(args)).params


@pytest.mark.parametrize("opcion", ["-d", "--domain", "--dominio"])
def test_import_acepta_domain_y_dominio(opcion):
    assert _parametros(["import"], [opcion, "ejemplo.com"])["dominio"] == "ejemplo.com"


@pytest.mark.parametrize("opcion", ["--dest", "--destino"])
def test_la_carpeta_de_las_salvas_acepta_dest_y_destino(opcion):
    params = _parametros(["salva", "programar"], [opcion, "/mnt/salvas"])
    assert params["destino"] == "/mnt/salvas"


@pytest.mark.parametrize("args", [[], ["--json"]])
def test_migration_guide_no_menciona_opciones_que_no_existen(args):
    result = runner.invoke(app, ["migration-guide", *args])
    assert result.exit_code == 0
    for texto in ("--into", "--apply", "pendiente de"):
        assert texto not in result.output


def test_migration_guide_termina_en_un_import_que_funciona():
    data = json.loads(runner.invoke(app, ["migration-guide", "--json"]).output)
    orden = data["next_command"]
    assert orden == 'wie import "/ruta/<sitio>.zip" usuario@IP -d <dominio>'
    params = _parametros(["import"], shlex.split(orden)[2:])
    assert (params["servidor"], params["dominio"]) == ("usuario@IP", "<dominio>")
    assert orden in data["steps"][-1]["detail"]


def test_la_ci_prueba_las_dos_versiones_de_wp_cli():
    raiz = Path(__file__).resolve().parent.parent
    ci = (raiz / ".github/workflows/tests.yml").read_text(encoding="utf-8")
    trabajo = ci.split("\n  linux-real:\n", 1)[1]
    assert 'wp-cli: ["2.12.0", "3.0.1"]' in trabajo
    assert "WPCLI_VERSION: ${{ matrix.wp-cli }}" in trabajo
    script = (raiz / "tests/e2e/linux.sh").read_text(encoding="utf-8")
    assert "\nWPCLI_VERSION=${WPCLI_VERSION:-3.0.1}\n" in script


def test_como_migrar_explica_el_respaldo():
    result = runner.invoke(app, ["como-migrar"])
    assert result.exit_code == 0
    # wp-config.php: raíz del sitio o inmediatamente fuera de su carpeta.
    assert "wp-config.php" in result.output
    assert "fuera de la carpeta" in result.output
    # wp-content comprimida y BD + wp-config.php agregados al zip del sitio.
    assert "wp-content" in result.output
    assert "base de datos" in result.output
    assert "zip completo del sitio" in result.output
    # La ubicación del zip se pasa al comando de importación.
    assert "wie import" in result.output


def test_como_migrar_json_es_estable():
    result = runner.invoke(app, ["como-migrar", "--json"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert data["command"] == "como-migrar"
    assert [step["number"] for step in data["steps"]] == [1, 2, 3, 4, 5]
    assert data["backup_contents"][0] == "wp-config.php"
    assert data["next_command"].startswith("wie import ")
    # Sin secretos: la guía no incluye credenciales ni valores de configuración.
    assert "DB_PASSWORD" not in result.output
    assert "salts" in result.output  # solo la advertencia de no abrirlo


FAKE_SSH_OUTPUT = (
    "CANDIDATE\t/home/user/domains/ejemplo.com/public_html"
    "\t/home/user/domains/ejemplo.com/public_html/wp-config.php\t6.8.1\t1.2G\n"
    "CANDIDATE\t/home/user/public_html\t/home/user/public_html/wp-config.php\t\t340M\n"
    # repetido: debe deduplicarse por raíz
    "CANDIDATE\t/home/user/public_html\t/home/user/public_html/wp-config.php\t\t340M\n"
    "linea que no es un candidato\n"
)


class _FakeProc:
    """Proceso falso para `wp db export`: stdout con una BD mínima."""

    def __init__(self):
        self.stdout = io.BytesIO(b"-- bd falsa\nCREATE TABLE t (id int);\n")

    def wait(self):
        return 0


def _fake_popen_db(cmd, **kwargs):
    assert cmd[0] == "ssh"
    assert "db export" in cmd[-1] or "mysqldump" in cmd[-1]
    return _FakeProc()


def _fake_tar_bytes() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        data = b"hola\n"
        info = tarfile.TarInfo("wp-content/uploads/hola.txt")
        info.size = len(data)
        info.mode = 0o644
        info.mtime = 1700000000
        tf.addfile(info, io.BytesIO(data))
        directory = tarfile.TarInfo("wp-content/uploads/")
        directory.type = tarfile.DIRTYPE
        directory.mode = 0o755
        directory.mtime = 1700000000
        tf.addfile(directory)
    return buf.getvalue()


class _FakeTarProc:
    """Proceso falso para `tar cf -` por SSH: emite un tar en memoria."""

    def __init__(self, cmd=None):
        raw = _fake_tar_bytes()
        if cmd and "gzip -1" in cmd[-1]:
            raw = gzip.compress(raw)
        self.stdout = io.BytesIO(raw)
        self.terminated = False

    def wait(self):
        return 0

    def terminate(self):
        self.terminated = True


def _fake_popen_dispatch(cmd, **kwargs):
    if "tar cf -" in cmd[-1]:
        return _FakeTarProc(cmd)
    return _fake_popen_db(cmd, **kwargs)


def _fake_run_downloads(
    discovery_output,
    preflight="WIE_PREFLIGHT\twp\tmysqldump\n",
    size_output="1048576\n",
    tar_ok=True,
):
    """run falso: ssh = descubrimiento/preflight/tamaño; scp = pieza en local."""

    def fake(cmd, **kwargs):
        if cmd[0] == "scp":
            dest = Path(cmd[-1])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("config falsa\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        assert cmd[0] == "ssh"
        if cmd[-1] == ":":  # conexión previa (passphrase) antes de escanear
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        if "WIE_TAR_OK" in cmd[-1]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="WIE_TAR_OK\n" if tar_ok else "", stderr=""
            )
        if "WIE_PREFLIGHT" in cmd[-1]:
            return subprocess.CompletedProcess(cmd, 0, stdout=preflight, stderr="")
        if "du -sb" in cmd[-1]:
            return subprocess.CompletedProcess(cmd, 0, stdout="5\n", stderr="")
        if "information_schema" in cmd[-1]:
            return subprocess.CompletedProcess(cmd, 0, stdout=size_output, stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout=discovery_output, stderr="")

    return fake


def _patch_download_tools(monkeypatch, discovery_output, preflight="WIE_PREFLIGHT\twp\tmysqldump\n", tar_ok=True):
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        _fake_run_downloads(discovery_output, preflight, tar_ok=tar_ok),
    )
    monkeypatch.setattr(cli.subprocess, "Popen", _fake_popen_dispatch)


def _fake_ok(cmd, **kwargs):
    return _fake_run_downloads(FAKE_SSH_OUTPUT)(cmd, **kwargs)


def test_parse_exportar_candidates_deduplica_y_deduce_dominio():
    candidates = _parse_exportar_candidates(FAKE_SSH_OUTPUT)
    assert [c["path"] for c in candidates] == [
        "/home/user/domains/ejemplo.com/public_html",
        "/home/user/public_html",
    ]
    assert candidates[0]["domain"] == "ejemplo.com"
    assert candidates[0]["wordpress_version"] == "6.8.1"
    assert candidates[1]["domain"] is None  # ~/public_html a secas no revela el dominio
    assert candidates[1]["wordpress_version"] is None


def test_exportar_lista_wordpres_sin_dominio(monkeypatch, tmp_path):
    _patch_download_tools(monkeypatch, FAKE_SSH_OUTPUT)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app,
        ["exportar", "user@example.com"],
        input="ejemplo.com\n\n",
        env={"HOME": str(tmp_path)},
    )
    assert result.exit_code == 0
    assert "ejemplo.com" in result.output
    assert "6.8.1" in result.output
    assert 'Sitio seleccionado: "ejemplo.com"' in result.output
    assert "Buscando sitios..." in result.output


def test_exportar_json(monkeypatch):
    seen = {}

    def fake(cmd, **kwargs):
        seen["cmd"] = cmd
        return subprocess.CompletedProcess(cmd, 0, stdout=FAKE_SSH_OUTPUT, stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake)
    result = runner.invoke(
        app,
        ["exportar", "user@example.com", "-i", "~/.ssh/hostarmada.key", "-p", "19199", "--json"],
        env={"HOME": "/home/test"},
    )
    # Con -i inexistente debe fallar antes de llamar a ssh.
    assert result.exit_code == 1
    assert "cmd" not in seen
    assert "no existe el fichero de clave" in result.output


def test_exportar_json_con_ssh_simulado(monkeypatch, tmp_path):
    key = tmp_path / "clave.key"
    key.touch()
    seen = {}
    clean_runner = CliRunner()  # .stdout/.stderr vienen separados en esta versión

    def fake(cmd, **kwargs):
        seen["cmd"] = cmd
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(cmd, 0, stdout=FAKE_SSH_OUTPUT, stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake)
    result = clean_runner.invoke(
        app,
        ["exportar", "user@example.com", "-i", str(key), "-p", "19199", "--json"],
    )
    assert result.exit_code == 0, result.output
    # El progreso va a stderr; stdout queda limpio para el JSON.
    assert "Buscando WordPress en user@example.com" in result.stderr
    data = json.loads(result.stdout)
    assert data["command"] == "exportar"
    assert data["mode"] == "discovery"
    assert [c["domain"] for c in data["candidates"]] == ["ejemplo.com", None]
    # ssh recibe clave y puerto, y el script remoto nunca lee wp-config.php.
    assert "-i" in seen["cmd"] and str(key) in seen["cmd"]
    assert "-p" in seen["cmd"] and "19199" in seen["cmd"]
    assert "cat" not in seen["cmd"][-1]
    assert "wp-config.php" in seen["cmd"][-1]
    # Sin `du` en el descubrimiento (esperas de minutos sin salida) y sin
    # capturar el stderr de ssh (ocultaría el prompt de confianza del host).
    assert "du -sh" not in seen["cmd"][-1]
    assert seen["kwargs"].get("stdout") == subprocess.PIPE
    assert seen["kwargs"].get("stderr") is None
    assert not seen["kwargs"].get("capture_output")


def test_exportar_sin_candidatos_sale_2(monkeypatch):
    def fake(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake)
    result = runner.invoke(app, ["exportar", "user@example.com"])
    assert result.exit_code == 2
    assert "Sin resultados" in result.output


def test_exportar_error_ssh_sale_1(monkeypatch):
    def fake(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 255, stdout="", stderr="Permission denied (publickey).\n")

    monkeypatch.setattr(cli.subprocess, "run", fake)
    monkeypatch.setattr(cli.time, "sleep", lambda *_a, **_k: None)
    result = runner.invoke(app, ["exportar", "user@example.com"])
    assert result.exit_code == 1
    assert "falló la conexión SSH" in result.output
    assert "Para probar la conexión a mano: ssh user@example.com :" in result.output


def test_exportar_reintenta_la_conexion_tras_un_corte(monkeypatch):
    intentos = {"auth": 0}

    def fake(cmd, **kwargs):
        if cmd[-1] == ":":
            intentos["auth"] += 1
            if intentos["auth"] == 1:
                return subprocess.CompletedProcess(
                    cmd, 255, stdout="", stderr="Connection closed by 1.2.3.4 port 22\n"
                )
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(cli.subprocess, "run", fake)
    monkeypatch.setattr(cli.time, "sleep", lambda *_a, **_k: None)
    result = runner.invoke(app, ["exportar", "user@example.com"])
    assert intentos["auth"] == 2
    assert result.exit_code == 2
    assert "Sin resultados" in result.output


def test_exportar_rechaza_destino_invalido():
    result = runner.invoke(app, ["exportar", "user@host;id"])
    assert result.exit_code == 1
    assert "destino SSH válido" in result.output


CODELISTO_SSH_OUTPUT = (
    "CANDIDATE\t/home/user/domains/codelisto.com/public_html"
    "\t/home/user/domains/codelisto.com/public_html/wp-config.php\t6.8.1\n"
)


def test_sugerencia_por_letras_en_el_mismo_orden():
    candidates = _parse_exportar_candidates(CODELISTO_SSH_OUTPUT)
    assert _is_subsequence("codelito.com", "codelisto.com")  # falta la «s»
    assert _is_subsequence("codelisto", "codelisto.com")  # solo una parte
    assert not _is_subsequence("codelisto.com", "codelito.com")
    # Letra omitida y nombre parcial sugieren el dominio completo.
    assert _suggest_candidate("codelito.com", candidates)["domain"] == "codelisto.com"
    assert _suggest_candidate("codelisto", candidates)["domain"] == "codelisto.com"
    assert _suggest_candidate("zzzz.com", candidates) is None


def _invoke_codelisto(monkeypatch, tmp_path, user_input, preflight="WIE_PREFLIGHT\twp\tmysqldump\n", tar_ok=True):
    _patch_download_tools(monkeypatch, CODELISTO_SSH_OUTPUT, preflight, tar_ok=tar_ok)
    monkeypatch.chdir(tmp_path)
    return runner.invoke(
        app,
        ["exportar", "user@example.com"],
        input=user_input,
        env={"HOME": str(tmp_path)},
    )


def test_exportar_sugiere_y_acepta_con_s(monkeypatch, tmp_path):
    result = _invoke_codelisto(monkeypatch, tmp_path, "codelito.com\ns\n\n")
    assert result.exit_code == 0
    assert 'tal vez quisiste decir "codelisto.com" [s/n]' in result.output
    assert 'Sitio seleccionado: "codelisto.com"' in result.output


def test_exportar_sugiere_ante_nombre_parcial(monkeypatch, tmp_path):
    result = _invoke_codelisto(monkeypatch, tmp_path, "codelisto\ns\n\n")
    assert result.exit_code == 0
    assert 'tal vez quisiste decir "codelisto.com" [s/n]' in result.output


def test_exportar_con_n_vuelve_a_preguntar_el_nombre(monkeypatch, tmp_path):
    result = _invoke_codelisto(
        monkeypatch, tmp_path, "codelito.com\nn\ncodelisto.com\n\n"
    )
    assert result.exit_code == 0
    assert 'tal vez quisiste decir "codelisto.com" [s/n]' in result.output
    # Tras decir «n» vuelve a preguntar el nombre del sitio.
    assert result.output.count("Escribe el nombre del sitio") == 2
    assert 'Sitio seleccionado: "codelisto.com"' in result.output


def test_exportar_sin_seleccion_sale_2(monkeypatch):
    monkeypatch.setattr(cli.subprocess, "run", _fake_run_downloads(CODELISTO_SSH_OUTPUT))
    result = runner.invoke(app, ["exportar", "user@example.com"], input="\n")
    assert result.exit_code == 2
    assert "Sin selección" in result.output


def test_exportar_descarga_piezas_en_descargas_por_defecto(monkeypatch, tmp_path):
    result = _invoke_codelisto(monkeypatch, tmp_path, "codelisto.com\n\n")
    assert result.exit_code == 0, result.output
    # Una línea por acción, y la pregunta de ubicación con Descargas por defecto.
    assert "Voy a preparar la descarga de las piezas" in result.output
    # Solo las partes pedidas, en este orden.
    lines = result.output.splitlines()
    i_config = next(i for i, l in enumerate(lines) if "Buscando fichero de configuración wp-config.php" in l)
    i_db = next(i for i, l in enumerate(lines) if "Exportando base de datos" in l)
    i_zip = next(i for i, l in enumerate(lines) if "Comprimiendo wp-content, suele demorar unos minutos..." in l)
    assert i_config < i_db < i_zip
    assert "Guardando el fichero" not in result.output
    assert "Descargando wp-content" not in result.output
    assert "Fichero de descarga listo." in result.output
    assert "Agrega la ubicación donde quieres descargarlo" in result.output
    assert "Downloads" in result.output

    # El zip completo lleva el nombre del sitio; dentro va wp-content comprimido
    # y, agregados sin recomprimir, la BD (.sql.gz) y wp-config.php.
    zip_path = tmp_path / "Downloads" / "codelisto.com.zip"
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
        # Streaming comprimido en el hosting: wp-content va como un único
        # .tar.gz guardado sin recomprimir en el zip del sitio.
        assert "wp-content.tar.gz" in names
        assert "respaldo.sql.gz" in names
        assert "wp-config.php" in names
        assert not any(name.startswith("wp-content/") for name in names)
        by_name = {info.filename: info for info in zf.infolist()}
        assert by_name["wp-content.tar.gz"].compress_type == zipfile.ZIP_STORED
        assert by_name["respaldo.sql.gz"].compress_type == zipfile.ZIP_STORED
        assert by_name["wp-config.php"].compress_type == zipfile.ZIP_STORED
        with tarfile.open(fileobj=io.BytesIO(zf.read("wp-content.tar.gz")), mode="r:gz") as inner:
            assert inner.extractfile("wp-content/uploads/hola.txt").read() == b"hola\n"
        db_sql = gzip.decompress(zf.read("respaldo.sql.gz")).decode()
        assert "CREATE TABLE" in db_sql


def test_exportar_zip_existente_pregunta_y_con_n_no_sobreescribe(monkeypatch, tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    existing = downloads / "codelisto.com.zip"
    existing.write_bytes(b"contenido anterior")
    result = _invoke_codelisto(monkeypatch, tmp_path, "codelisto.com\n\nn\n")
    assert result.exit_code == 2
    assert "ya existe" in result.output
    assert "¿quieres sobreescribirlo? [s/n]" in result.output
    assert existing.read_bytes() == b"contenido anterior"


def test_exportar_zip_existente_con_s_sobreescribe(monkeypatch, tmp_path):
    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    existing = downloads / "codelisto.com.zip"
    existing.write_bytes(b"contenido anterior")
    result = _invoke_codelisto(monkeypatch, tmp_path, "codelisto.com\n\ns\n")
    assert result.exit_code == 0, result.output
    assert "¿quieres sobreescribirlo? [s/n]" in result.output
    with zipfile.ZipFile(existing) as zf:
        assert "wp-config.php" in zf.namelist()


def test_exportar_destino_es_fichero_vuelve_a_preguntar(monkeypatch, tmp_path):
    ocupado = tmp_path / "ocupado"
    ocupado.write_text("x")
    result = _invoke_codelisto(
        monkeypatch, tmp_path, f"codelisto.com\n{ocupado}\n\n"
    )
    assert result.exit_code == 0, result.output
    assert "es un fichero, no una carpeta" in result.output
    assert result.output.count("Agrega la ubicación donde quieres descargarlo") == 2


def test_exportar_fallo_de_descarga_pregunta_y_reintenta(monkeypatch, tmp_path):
    _patch_download_tools(monkeypatch, CODELISTO_SSH_OUTPUT)
    calls = {"n": 0}

    def fake_download(selected, servidor, identity, port, final_dest, control_path):
        calls["n"] += 1
        if calls["n"] == 1:
            raise cli._ExportDownloadError("falló al guardar wp-config.php (código 1)")
        Path(final_dest).write_bytes(b"zip-ok")

    monkeypatch.setattr(cli, "_download_pieces", fake_download)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app, ["exportar", "user@example.com"], input="codelisto.com\n\ns\n",
        env={"HOME": str(tmp_path)},
    )
    assert result.exit_code == 0, result.output
    assert calls["n"] == 2
    assert "¿Intentar la descarga otra vez? [s/n]" in result.output
    assert (tmp_path / "Downloads" / "codelisto.com.zip").read_bytes() == b"zip-ok"


def test_exportar_fallo_de_descarga_con_n_sale_1(monkeypatch, tmp_path):
    _patch_download_tools(monkeypatch, CODELISTO_SSH_OUTPUT)
    calls = {"n": 0}

    def fake_download(selected, servidor, identity, port, final_dest, control_path):
        calls["n"] += 1
        raise cli._ExportDownloadError("falló al guardar wp-config.php (código 1)")

    monkeypatch.setattr(cli, "_download_pieces", fake_download)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app, ["exportar", "user@example.com"], input="codelisto.com\n\nn\n",
        env={"HOME": str(tmp_path)},
    )
    assert result.exit_code == 1
    assert calls["n"] == 1
    assert "¿Intentar la descarga otra vez? [s/n]" in result.output


def test_error_echo_en_rojo_solo_en_terminal(monkeypatch):
    class FakeStderr:
        def __init__(self):
            self.parts = []

        def write(self, s):
            if isinstance(s, bytes):
                s = s.decode("utf-8", "replace")
            self.parts.append(s)
            return len(s)

        def flush(self):
            pass

        def isatty(self):
            return True

    fake = FakeStderr()
    monkeypatch.setattr(cli.sys, "stderr", fake)
    cli._error_echo("Error: prueba")
    out = "".join(fake.parts)
    assert "Error: prueba" in out
    assert "\x1b[" in out

    fake.parts.clear()
    monkeypatch.setattr(fake, "isatty", lambda: False)
    cli._error_echo("Error: prueba")
    out = "".join(fake.parts)
    assert "Error: prueba" in out
    assert "\x1b[" not in out


def test_paleta_de_colores_es_la_pedida():
    assert cli.COLOR_PREGUNTA == "#56C8D8"
    assert cli.COLOR_TEXTO == "#E0E0E0"
    assert cli.COLOR_SECUNDARIO == "#9299A5"
    assert cli.COLOR_EXITO == "#50C878"
    assert cli.COLOR_ADVERTENCIA == "#E5A94D"
    assert cli.COLOR_ERROR == "#F16B6B"


def test_preguntar_en_color_solo_en_terminal(monkeypatch):
    seen = {}

    def fake_prompt(question, default=None, show_default=True):
        seen["question"] = question
        return "respuesta"

    monkeypatch.setattr(cli.typer, "prompt", fake_prompt)

    class FakeStdout:
        def isatty(self):
            return True

    monkeypatch.setattr(cli.sys, "stdout", FakeStdout())
    assert cli._preguntar("¿Pregunta?", default="n") == "respuesta"
    assert "¿Pregunta?" in seen["question"]
    assert "\x1b[" in seen["question"]

    monkeypatch.setattr(FakeStdout, "isatty", lambda self: False)
    assert cli._preguntar("¿Pregunta?", default="n") == "respuesta"
    assert "\x1b[" not in seen["question"]


def test_barra_de_progreso_usa_la_paleta():
    from rich.style import Style

    def truecolor(style):
        parsed = Style.parse(style) if isinstance(style, str) else style
        return parsed.color.get_truecolor()

    progress = cli._make_progress()
    bar = next(c for c in progress.columns if c.__class__.__name__ == "BarColumn")
    assert truecolor(bar.complete_style) == (0x56, 0xC8, 0xD8)
    assert truecolor(bar.finished_style) == (0x50, 0xC8, 0x78)
    assert truecolor(bar.style) == (0x92, 0x99, 0xA5)


def test_download_pieces_usa_P_mayuscula_en_scp(monkeypatch, tmp_path):
    # Regresión real: en scp el puerto es -P (la -p es «conservar tiempos»);
    # con -p, scp tomaba «19199» por un fichero y fallaba al guardar el config.
    seen_cmds = []

    def fake_run(cmd, **kwargs):
        seen_cmds.append(cmd)
        return _fake_run_downloads("")(cmd, **kwargs)

    def fake_popen(cmd, **kwargs):
        marker = "ssh-tar" if "tar cf -" in cmd[-1] else "ssh-db"
        seen_cmds.append([marker, cmd[-1]])
        return _fake_popen_dispatch(cmd, **kwargs)

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    monkeypatch.setattr(cli.subprocess, "Popen", fake_popen)
    dest_zip = tmp_path / "codelisto.com.zip"
    candidate = {
        "domain": "codelisto.com",
        "path": "/home/user/codelisto.com",
        "wp_config_path": "/home/user/codelisto.com/wp-config.php",
        "wordpress_version": "6.8",
        "wp_content_size": None,
    }
    _download_pieces(candidate, "user@host", None, 19199, dest_zip, tmp_path / "control")
    assert dest_zip.is_file()

    # Orden rápido primero: configuración (scp), luego BD, y al final el streaming.
    order = [cmd[0] for cmd in seen_cmds]
    assert order.index("scp") < order.index("ssh-db") < order.index("ssh-tar")

    # El script remoto exporta con WP-CLI si está y si no con mysqldump.
    db_script = next(cmd for cmd in seen_cmds if cmd[0] == "ssh-db")[1]
    assert "db export" in db_script and "mysqldump" not in db_script
    # Sin WP-CLI, el script usa la vía nativa (mysqldump) en el servidor.
    dump_script = _remote_db_export_script("/home/u/site", "/home/u/site/wp-config.php", "", "mysqldump")
    assert "mysqldump" in dump_script and "db export" not in dump_script
    assert _parse_preflight("WIE_PREFLIGHT\t\tmysqldump\n") == ("", "mysqldump")

    scp_cmd = next(cmd for cmd in seen_cmds if cmd[0] == "scp")
    assert "-P" in scp_cmd and scp_cmd[scp_cmd.index("-P") + 1] == "19199"
    assert "-p" not in scp_cmd
    # wp-content llega por streaming tar (sin comprimir en el servidor ni
    # descargar la carpeta entera): el zip destino se escribe al vuelo.
    tar_script = next(cmd for cmd in seen_cmds if cmd[0] == "ssh-tar")[1]
    assert "tar cf -" in tar_script and "gzip -1" in tar_script and "wp-content" in tar_script
    with zipfile.ZipFile(dest_zip) as zf:
        with tarfile.open(fileobj=io.BytesIO(zf.read("wp-content.tar.gz")), mode="r:gz") as inner:
            assert inner.extractfile("wp-content/uploads/hola.txt").read() == b"hola\n"


def test_exportar_bd_fallida_ensena_el_error_remoto(monkeypatch, tmp_path):
    # Regresión real (codelisto.com): sin `wp` en PATH, la exportación fallaba
    # en silencio y el .sql.gz quedaba vacío (20 bytes) con un error genérico.
    _patch_download_tools(monkeypatch, CODELISTO_SSH_OUTPUT)

    class BadProc:
        def __init__(self):
            self.stdout = io.BytesIO(b"")

        def wait(self):
            return 127

    def bad_popen(cmd, **kwargs):
        kwargs["stderr"].write(b"bash: wp: command not found\n")
        kwargs["stderr"].flush()
        return BadProc()

    monkeypatch.setattr(cli.subprocess, "Popen", bad_popen)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(
        app,
        ["exportar", "user@example.com"],
        input="codelisto.com\n\n",
        env={"HOME": str(tmp_path)},
    )
    assert result.exit_code == 1
    assert "Exportando base de datos" in result.output
    # Ningún método llegó a dar datos: no se anuncia ninguno.
    assert "Método:" not in result.output
    assert "command not found" in result.output


def _popen_por_metodo(wp, dump):
    """Popen falso: cada método devuelve (código, stdout, stderr)."""

    def fake(cmd, **kwargs):
        if "tar cf -" in cmd[-1]:
            return _FakeTarProc(cmd)
        code, out, err = wp if "db export" in cmd[-1] else dump
        kwargs["stderr"].write(err)

        class Proc:
            stdout = io.BytesIO(out)

            def wait(self):
                return code

        return Proc()

    return fake


def _exportar_con_metodos(monkeypatch, tmp_path, wp, dump):
    _patch_download_tools(monkeypatch, CODELISTO_SSH_OUTPUT)
    monkeypatch.setattr(cli.subprocess, "Popen", _popen_por_metodo(wp, dump))
    monkeypatch.chdir(tmp_path)
    return runner.invoke(
        app,
        ["exportar", "user@example.com"],
        input="codelisto.com\n\n",
        env={"HOME": str(tmp_path)},
    )


def test_exportar_wpcli_falla_y_sigue_con_mysqldump(monkeypatch, tmp_path):
    # Regresión real (codelisto.com): WP-CLI existía, pero salía con 255 y sin
    # ningún mensaje; antes se abandonaba sin probar la vía nativa.
    result = _exportar_con_metodos(
        monkeypatch,
        tmp_path,
        wp=(255, b"a medias", b""),
        dump=(0, b"-- volcado nativo\n", b"wie: sin permiso para rutinas\n"),
    )
    assert result.exit_code == 0, result.output
    assert "Método: mysqldump (vía nativa; WP-CLI está, pero no pudo exportar)" in result.output
    assert "Aviso: sin permiso para rutinas" in result.output
    with zipfile.ZipFile(tmp_path / "Downloads" / "codelisto.com.zip") as zf:
        assert gzip.decompress(zf.read("respaldo.sql.gz")) == b"-- volcado nativo\n"


def test_exportar_fallan_ambos_metodos_y_ensena_los_dos(monkeypatch, tmp_path):
    # Un volcado vacío con código 0 también es un fallo.
    result = _exportar_con_metodos(
        monkeypatch, tmp_path, wp=(255, b"", b""), dump=(0, b"", b"")
    )
    assert result.exit_code == 1
    assert "WP-CLI (código 255: el servidor no dio ningún mensaje)" in result.output
    assert "mysqldump (volcado vacío" in result.output
    assert not list(tmp_path.rglob("respaldo.sql.gz"))


def test_exportar_sin_wpcli_usa_mysqldump(monkeypatch, tmp_path):
    result = _invoke_codelisto(
        monkeypatch, tmp_path, "codelisto.com\n\n",
        preflight="WIE_PREFLIGHT\t\tmysqldump\n",
    )
    assert result.exit_code == 0, result.output
    assert "Método: mysqldump (vía nativa; no hay WP-CLI)" in result.output


def test_exportar_sin_wpcli_ni_mysqldump_falla_antes(monkeypatch, tmp_path):
    result = _invoke_codelisto(
        monkeypatch, tmp_path, "codelisto.com\n\n",
        preflight="WIE_PREFLIGHT\t\t\n",
    )
    assert result.exit_code == 1
    assert "no tiene WP-CLI ni mysqldump" in result.output


def test_parse_table_sizes():
    assert _parse_table_sizes("wp_a\t16384\nwp_b\t0\nruido\n") == {"wp_a": 16384, "wp_b": 0}


def _volcado(*tablas):
    return b"-- MySQL dump\n" + b"".join(
        b"\n--\n-- Table structure for table `%s`\n--\nINSERT %s\n" % (n, b"x" * size)
        for n, size in tablas
    ) + b"\n-- Dump completed\n"


def test_barra_bd_avanza_por_tablas_y_llega_al_final():
    # Regresión real (codelisto.com): el volcado estaba completo, pero la barra
    # se quedaba al 41 % porque el total era el tamaño en disco con índices.
    dump = _volcado((b"wp_a", 500), (b"wp_b", 10), (b"wp_c", 900))
    for step in (1, 7, 64, len(dump)):
        bar = _DbDumpProgress({"wp_a": 100_000, "wp_b": 16_384, "wp_c": 300})
        task = bar._progress.tasks[0]
        previous = 0
        for i in range(0, len(dump), step):
            bar.feed(dump[i : i + step])
            assert previous <= task.completed <= task.total
            previous = task.completed
        assert task.description == "Exportando BD 3/3"
        assert task.completed == task.total


def test_barra_bd_sin_lista_de_tablas_queda_indeterminada():
    bar = _DbDumpProgress({})
    bar.feed(_volcado((b"wp_a", 5)))
    bar.finish()
    assert bar._progress.tasks[0].total is None

def test_stream_tar_alimenta_la_barra_y_escribe_el_zip(monkeypatch, tmp_path):
    monkeypatch.setattr(
        cli.subprocess, "Popen", lambda cmd, **kw: _FakeTarProc(cmd)
    )
    dest_zip = tmp_path / "codelisto.com.zip"
    with _make_progress() as progress:
        task = progress.add_task("Descargando y comprimiendo wp-content", total=5)
        _stream_wp_content_to_zip("user@host", ["-o", "ControlPath=x"], "/site", dest_zip, progress, task)
        state = progress.tasks[task]
    assert state.completed == 5
    assert state.total == 5
    with zipfile.ZipFile(dest_zip) as zf:
        assert zf.read("wp-content/uploads/hola.txt") == b"hola\n"


def test_stream_targz_barra_con_total_real_sin_comprimir(monkeypatch, tmp_path):
    # Opción 1: el servidor comprime, pero la barra cuenta bytes SIN
    # comprimir reales (descomprimiendo el flujo solo para contar) contra
    # el total del servidor (`du -sb`), y llega al 100 % al terminar. El
    # zip guarda el flujo tal cual (ZIP_STORED), sin recomprimir.
    monkeypatch.setattr(
        cli.subprocess, "Popen", lambda cmd, **kw: _FakeTarProc(cmd)
    )
    dest_zip = tmp_path / "codelisto.com.zip"
    total = len(_fake_tar_bytes())
    with _make_progress() as progress:
        task = progress.add_task(
            "Descargando y comprimiendo wp-content", total=total
        )
        _stream_wp_content_targz_to_zip(
            "user@host", ["-o", "ControlPath=x"], "/site", dest_zip,
            progress, task, total,
        )
        state = progress.tasks[task]
    assert state.completed == state.total == total
    with zipfile.ZipFile(dest_zip) as zf:
        info = zf.getinfo("wp-content.tar.gz")
        assert info.compress_type == zipfile.ZIP_STORED
        assert gzip.decompress(zf.read("wp-content.tar.gz")) == _fake_tar_bytes()


def test_exportar_sin_tar_gzip_comprime_en_local(monkeypatch, tmp_path):
    # Sin tar/gzip en el servidor: se mantiene la vía actual (tar sin
    # comprimir en streaming y deflate aquí, con ficheros sueltos en el zip).
    result = _invoke_codelisto(
        monkeypatch, tmp_path, "codelisto.com\n\n", tar_ok=False
    )
    assert result.exit_code == 0, result.output
    zip_path = tmp_path / "Downloads" / "codelisto.com.zip"
    with zipfile.ZipFile(zip_path) as zf:
        assert "wp-content/uploads/hola.txt" in zf.namelist()
        assert "wp-content.tar.gz" not in zf.namelist()


def test_exportar_descarga_en_ubicacion_elegida(monkeypatch, tmp_path):
    destino = tmp_path / "mi-respaldo"
    result = _invoke_codelisto(
        monkeypatch, tmp_path, f"codelisto.com\n{destino}\n"
    )
    assert result.exit_code == 0, result.output
    assert (destino / "codelisto.com.zip").is_file()
    assert not (tmp_path / "Downloads" / "codelisto.com.zip").exists()


def test_exportar_sin_servidor_explica_la_estructura():
    result = runner.invoke(app, ["exportar"])
    assert result.exit_code == 1
    assert "Missing argument" not in result.output
    assert "wie export <usuario@host|alias> [-i clave] [-p puerto]" in result.output
    assert "wie export usuario@mi-servidor -i ~/.ssh/mi-clave.key -p 19199" in result.output
    assert "wie export mi-alias-ssh" in result.output


def test_exportar_sin_servidor_json():
    result = runner.invoke(app, ["exportar", "--json"])
    assert result.exit_code == 1
    data = json.loads(result.output)
    assert data["command"] == "exportar"
    assert "Falta el destino SSH" in data["error"]
    assert data["examples"][0].startswith("wie export usuario@mi-servidor")


def test_exportar_no_deja_temporal_local(monkeypatch, tmp_path):
    otra = tmp_path / "runs" / "otra-ejecucion"
    otra.mkdir(parents=True)
    result = _invoke_codelisto(monkeypatch, tmp_path, "codelisto.com\n\n")
    assert result.exit_code == 0, result.output
    assert (tmp_path / "Downloads" / "codelisto.com.zip").is_file()
    # Sin carpeta temporal propia: runs/ previo no se toca y no aparece otra.
    assert list((tmp_path / "runs").iterdir()) == [otra]
    assert not list(tmp_path.rglob("respaldo.sql.gz"))


def test_exportar_no_en_ubicacion_no_descarga_nada(monkeypatch, tmp_path):
    # La ubicación se pregunta primero: con "no" no se descarga nada ni
    # se crea una carpeta llamada "no".
    result = _invoke_codelisto(monkeypatch, tmp_path, "codelisto.com\nno\n")
    assert result.exit_code == 2
    assert "Sin descarga: no se ha descargado nada." in result.output
    assert not (tmp_path / "no").exists()
    assert not list(tmp_path.rglob("codelisto.com.zip"))


def test_exportar_abort_en_ubicacion_no_descarga_nada(monkeypatch, tmp_path):
    # EOF en la primera pregunta (Ctrl+D): no se ha descargado nada.
    result = _invoke_codelisto(monkeypatch, tmp_path, "codelisto.com\n")
    assert result.exit_code == 2
    assert "Sin descarga: no se ha descargado nada." in result.output
    assert not list(tmp_path.rglob("codelisto.com.zip"))


def test_exportar_ctrl_c_durante_descarga_borra_el_parcial(monkeypatch, tmp_path):
    seen = {}

    def descarga_interrumpida(selected, servidor, identity, port, dest_zip, control_path):
        dest_zip.write_text("parcial\n")
        seen["dest"] = dest_zip
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "_download_pieces", descarga_interrumpida)
    result = _invoke_codelisto(monkeypatch, tmp_path, "codelisto.com\n\n")
    assert result.exit_code == 130
    assert "Exportación cancelada. Fichero parcial borrado." in result.output
    assert not seen["dest"].exists()


def test_stream_interrumpido_termina_el_hijo(monkeypatch, tmp_path):
    class Proc:
        def __init__(self):
            class Out:
                def read(self, size=-1):
                    raise KeyboardInterrupt

                def read1(self, size=-1):
                    raise KeyboardInterrupt

                def close(self):
                    pass

            self.stdout = Out()
            self.terminated = False

        def terminate(self):
            self.terminated = True

    proc = Proc()
    monkeypatch.setattr(cli.subprocess, "Popen", lambda cmd, **kw: proc)
    with _make_progress() as progress:
        task = progress.add_task("Descargando y comprimiendo wp-content", total=None)
        try:
            _stream_wp_content_to_zip("user@host", [], "/site", tmp_path / "x.zip", progress, task)
            raise AssertionError("debió propagar KeyboardInterrupt")
        except KeyboardInterrupt:
            pass
    assert proc.terminated


@pytest.mark.skipif(sys.platform == "win32", reason="en Windows chmod no impide escribir")
def test_exportar_error_al_escribir_borra_el_parcial(monkeypatch, tmp_path):
    destino = tmp_path / "ro"
    destino.mkdir()
    destino.chmod(0o500)
    try:
        result = _invoke_codelisto(
            monkeypatch, tmp_path, f"codelisto.com\n{destino}\n"
        )
    finally:
        destino.chmod(0o700)
    assert result.exit_code == 1
    assert not (destino / "codelisto.com.zip").exists()
