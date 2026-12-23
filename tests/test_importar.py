import gzip
import io
import json
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

import wie.cli as cli
import wie.importar as im
from wie.cli import app

runner = CliRunner()

CONFIG = (
    b"<?php\ndefine( 'DB_NAME', 'secreto_bd' );\ndefine( 'DB_PASSWORD', 'clave-secreta' );\n"
    b"$table_prefix = 'wp_';\nrequire_once ABSPATH . 'wp-settings.php';\n"
)
SQL = (
    b"-- MySQL dump\n"
    b"CREATE TABLE `wp_options` (`option_id` bigint);\n"
    b"INSERT INTO `wp_options` VALUES (1,'siteurl','https://origen.com','yes'),(2,'home','https://origen.com','yes');\n"
    b"CREATE TABLE `wp_posts` (`ID` bigint);\n"
    b"-- Dump completed on 2026-12-21\n"
)


def _tar_gz(miembros: dict[str, bytes], extra=None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        d = tarfile.TarInfo("wp-content")
        d.type = tarfile.DIRTYPE
        tar.addfile(d)
        for nombre, datos in miembros.items():
            ti = tarfile.TarInfo(nombre)
            ti.size = len(datos)
            tar.addfile(ti, io.BytesIO(datos))
        if extra:
            extra(tar)
    return buf.getvalue()


def _zip(tmp_path: Path, *, tar=None, sql=SQL, config=CONFIG, nombre="origen.com.zip") -> Path:
    destino = tmp_path / nombre
    with zipfile.ZipFile(destino, "w") as zf:
        zf.writestr("wp-content.tar.gz", tar if tar is not None else _tar_gz(
            {"wp-content/uploads/a.jpg": b"x" * 1000, "wp-content/themes/t/style.css": b"css"}
        ))
        zf.writestr("respaldo.sql.gz", gzip.compress(sql))
        zf.writestr("wp-config.php", config)
    return destino


# --- Fase A: el zip -------------------------------------------------------


def test_leer_prefijo_solo_mira_la_linea_del_prefijo():
    assert im._leer_prefijo(CONFIG) == "wp_"
    assert im._leer_prefijo(b'$table_prefix  = "cl7x_" ;\n') == "cl7x_"
    assert im._leer_prefijo(b"// $table_prefix = 'comentado_';\n") is None


def test_verificar_respaldo_correcto(tmp_path):
    r = im._verificar_respaldo(_zip(tmp_path))
    assert r.prefix == "wp_"
    assert r.tables == ["wp_options", "wp_posts"]
    assert r.site_url == "https://origen.com"
    assert r.wp_content_files == 2 and r.wp_content_bytes == 1003
    assert r.wp_content_member == "wp-content.tar.gz"
    assert r.sql_bytes == len(SQL)


def test_verificar_respaldo_no_expone_secretos(tmp_path):
    r = im._verificar_respaldo(_zip(tmp_path))
    assert "clave-secreta" not in repr(r) and "secreto_bd" not in repr(r)


def test_verificar_respaldo_tar_gz_cortado(tmp_path):
    datos = _tar_gz({"wp-content/a.txt": b"hola" * 5000})
    with pytest.raises(im._ImportarError, match="cortado|dañado"):
        im._verificar_respaldo(_zip(tmp_path, tar=datos[: len(datos) - 12]))


def test_verificar_respaldo_rechaza_rutas_fuera_de_wp_content(tmp_path):
    for nombre in ("../etc/passwd", "wp-content/../../x", "/abs/x", "._wp-content", "wp-config.php"):
        tar = _tar_gz({nombre: b"malo"})
        with pytest.raises(im._ImportarError, match="ruta peligrosa"):
            im._verificar_respaldo(_zip(tmp_path, tar=tar))


def test_verificar_respaldo_rechaza_enlace_que_sale_de_wp_content(tmp_path):
    def enlace(tar):
        ti = tarfile.TarInfo("wp-content/uploads/raiz")
        ti.type = tarfile.SYMTYPE
        ti.linkname = "../../../etc"
        tar.addfile(ti)

    with pytest.raises(im._ImportarError, match="apunta fuera"):
        im._verificar_respaldo(_zip(tmp_path, tar=_tar_gz({}, extra=enlace)))


def test_verificar_respaldo_sql_sin_marca_final(tmp_path):
    with pytest.raises(im._ImportarError, match="incompleta"):
        im._verificar_respaldo(_zip(tmp_path, sql=SQL.replace(b"-- Dump completed on 2026-12-21\n", b"")))


def test_verificar_respaldo_prefijo_que_no_casa_con_las_tablas(tmp_path):
    with pytest.raises(im._ImportarError, match="no coincide"):
        im._verificar_respaldo(_zip(tmp_path, config=CONFIG.replace(b"'wp_'", b"'otro_'")))


def test_verificar_respaldo_wp_content_suelto(tmp_path):
    destino = tmp_path / "suelto.zip"
    with zipfile.ZipFile(destino, "w") as zf:
        zf.writestr("wp-content/", b"")
        zf.writestr("wp-content/uploads/a.jpg", b"y" * 10)
        zf.writestr("respaldo.sql.gz", gzip.compress(SQL))
        zf.writestr("wp-config.php", CONFIG)
    r = im._verificar_respaldo(destino)
    assert r.wp_content_member is None and r.wp_content_files == 1 and r.upload_bytes == 10


def test_enviar_sueltos_genera_un_tar_valido(tmp_path):
    destino = tmp_path / "suelto.zip"
    with zipfile.ZipFile(destino, "w") as zf:
        zf.writestr("wp-content/", b"")
        zf.writestr("wp-content/uploads/a.jpg", b"y" * 10)
    salida = io.BytesIO()
    vistos = []
    with zipfile.ZipFile(destino) as zf:
        im._enviar_sueltos_como_tar(zf, vistos.append)(salida.write)
    with tarfile.open(fileobj=io.BytesIO(salida.getvalue())) as tar:
        assert tar.extractfile("wp-content/uploads/a.jpg").read() == b"y" * 10
    assert sum(vistos) == 10


# --- SQL y URL ------------------------------------------------------------


def test_sql_cambio_prefijo():
    sql = im._sql_cambio_prefijo(["wp_options", "wp_usermeta", "otra_app"], "wp_", "cl7x_")
    assert "RENAME TABLE `wp_options` TO `cl7x_options`, `wp_usermeta` TO `cl7x_usermeta`;" in sql
    assert "otra_app" not in sql
    assert "option_name = 'cl7x_user_roles' WHERE option_name = 'wp_user_roles'" in sql
    # «_» escapado en LIKE: «wpx...» no debe coincidir con «wp_».
    assert "LIKE 'wp\\_%'" in sql and "SUBSTRING(meta_key, 4)" in sql


def test_sql_borrar_todo_tablas_y_vistas():
    sql = im._sql_borrar_todo("wp_posts\tBASE TABLE\nvista\tVIEW\nraro`n\tBASE TABLE\n")
    assert "DROP VIEW IF EXISTS `vista`;" in sql
    assert "DROP TABLE IF EXISTS `wp_posts`, `raro``n`;" in sql
    assert im._sql_borrar_todo("") is None


def test_pares_url_incluye_json_escapado_y_www():
    pares = im._pares_url("origen.com", "destino.com")
    assert ("//origen.com", "//destino.com") in pares
    assert ("\\/\\/origen.com", "\\/\\/destino.com") in pares
    assert ("//www.origen.com", "//www.destino.com") in pares
    assert len(im._pares_url("www.origen.com", "destino.com")) == 2


def test_carpeta_respaldos_fuera_de_la_web():
    # WordOps: wp-config.php fuera de htdocs → junto a él.
    assert im._carpeta_respaldos(
        "/var/www/a.com/htdocs", "/var/www/a.com/wp-config.php", "/var/www", "a.com", "F"
    ) == "/var/www/a.com/wie-backups/F"
    # cPanel: wp-config.php en la raíz → en el home del dueño.
    assert im._carpeta_respaldos(
        "/home/u/public_html", "/home/u/public_html/wp-config.php", "/home/u", "a.com", "F"
    ) == "/home/u/wie-backups/a.com/F"
    with pytest.raises(im._ImportarError):
        im._carpeta_respaldos("/home/u", "/home/u/wp-config.php", "/home/u", "a.com", "F")


# --- Remoto falso: administrador, Redis y carga ---------------------------


class _RemotoFalso(im._Remoto):
    def __init__(self, reglas):
        super().__init__("u@vps", [])
        self.reglas = reglas
        self.llamadas = []

    def run(self, script, *, entrada=None, como_dueno=True, sitio=True, timeout=None):
        self.llamadas.append((script, entrada))
        for patron, codigo, salida in self.reglas:
            if patron in script:
                if callable(salida):
                    salida = salida()
                return subprocess.CompletedProcess([], codigo, salida, "")
        return subprocess.CompletedProcess([], 0, "", "")


def _plan(**kw):
    base = dict(
        domain="destino.com", root="/var/www/destino.com/htdocs", cfg="/var/www/destino.com/wp-config.php",
        owner="www-data", modo="sudo", wp_version="6.8", php="8.3", vps_prefix="wp_", vps_home="",
        posts=3, users=1, free_bytes=None, wo=True, sudo_root=True, redis=True, vps_object_cache=True,
        backups_dir="/var/www/destino.com/wie-backups/F", initial_name="wp-content-initial",
        new_prefix="wp_", ip="1.2.3.4", admin_login="nuevo", admin_email="n@destino.com",
        admin_password="ClaveSegura9",
    )
    base.update(kw)
    return im.Plan(**base)


def _respuestas(monkeypatch, *valores):
    cola = list(valores)
    monkeypatch.setattr(im, "_preguntar", lambda *a, **k: cola.pop(0))
    return cola


def test_admin_nuevo_con_la_clave_por_stdin(monkeypatch):
    remoto = _RemotoFalso([("user get nuevo", 1, ""), ("user get n@destino.com", 1, "")])
    assert im._crear_admin(remoto, _plan()) == "creado"
    script, entrada = remoto.llamadas[-1]
    assert "user create nuevo n@destino.com --role=administrator --prompt=user_pass" in script
    assert entrada == b"ClaveSegura9\n"
    assert all("ClaveSegura9" not in s for s, _ in remoto.llamadas)


def test_admin_existente_sobrescribe_clave_y_rol(monkeypatch):
    _respuestas(monkeypatch, "s", "s")
    remoto = _RemotoFalso([("user get nuevo", 0, "editor")])
    assert im._crear_admin(remoto, _plan()) == "clave actualizada y rol de administrador"
    scripts = [s for s, _ in remoto.llamadas]
    assert any("user update nuevo --prompt=user_pass" in s for s in scripts)
    assert any("user set-role nuevo administrator" in s for s in scripts)


def test_admin_existente_sin_sobrescribir(monkeypatch):
    _respuestas(monkeypatch, "n")
    remoto = _RemotoFalso([("user get nuevo", 0, "administrator")])
    assert im._crear_admin(remoto, _plan()) == "existente, sin cambios"
    assert not any("user update" in s for s, _ in remoto.llamadas)


def test_admin_email_de_otro_usuario_pide_otro(monkeypatch):
    _respuestas(monkeypatch, "otro@destino.com")
    estado = {"veces": 0}

    def email_ocupado():
        estado["veces"] += 1
        return "otrousuario"

    remoto = _RemotoFalso([
        ("user get nuevo", 1, ""),
        ("user get n@destino.com", 0, email_ocupado),
        ("user get otro@destino.com", 1, ""),
    ])
    plan = _plan()
    assert im._crear_admin(remoto, plan) == "creado"
    assert plan.admin_email == "otro@destino.com" and estado["veces"] == 1


def test_redis_persistente_entre_procesos():
    guardado = {}

    def escribe():
        return "EXT"

    remoto = _RemotoFalso([("wp_cache_set", 0, escribe)])
    original = remoto.run

    def run(script, **kw):
        if "wp_cache_set" in script:
            guardado["token"] = script.split('"wie_prueba", "')[1].split('"')[0]
        if "wp_cache_get" in script:
            return subprocess.CompletedProcess([], 0, guardado["token"], "")
        return original(script, **kw)

    remoto.run = run
    assert im._probar_redis(remoto)[0] == "persistente"


def test_redis_sin_cache_externa_y_sin_persistir():
    assert im._probar_redis(_RemotoFalso([("wp_cache_set", 0, "NO")]))[0] == "no_usa"
    remoto = _RemotoFalso([("wp_cache_set", 0, "EXT"), ("wp_cache_get", 0, "")])
    assert im._probar_redis(remoto)[0] == "sin_persistir"


def test_carga_rota_desactiva_dropins(monkeypatch):
    _respuestas(monkeypatch, "s")
    cargas = iter(["", "WIE_CARGA_OK"])
    remoto = _RemotoFalso([
        ("advanced-cache.php", 0, "WIE\tobject-cache.php\tlitespeed\n"),
        ("WIE_CARGA_OK", 0, lambda: next(cargas)),
    ])
    resultado = im._comprobar_carga(remoto)
    assert resultado["dropins_desactivados"] == ["object-cache.php"]
    assert any("object-cache.php.wie-off" in s for s, _ in remoto.llamadas)


def test_carga_rota_sin_desactivar_falla(monkeypatch):
    _respuestas(monkeypatch, "n")
    remoto = _RemotoFalso([
        ("advanced-cache.php", 0, "WIE\tobject-cache.php\tlitespeed\n"),
        ("WIE_CARGA_OK", 1, ""),
    ])
    with pytest.raises(im._ImportarError, match="no carga"):
        im._comprobar_carga(remoto)


def test_detalle_prefiere_el_error_real():
    r = subprocess.CompletedProcess([], 255, "", "PHP Fatal error:  Uncaught Error: X in y.php\n"
        "This error may have been caused by a theme or plugin.\nTo skip all plugins and themes, run again\n")
    assert "Fatal error" in im._detalle(r) and "theme or plugin" not in im._detalle(r)


# --- Validación y DNS -----------------------------------------------------


def test_probar_web_detecta_error_de_bd(monkeypatch):
    def curl(cmd, **kw):
        if cmd[-1].startswith("https"):
            return subprocess.CompletedProcess(cmd, 0, b"<h1>Error establishing a database connection</h1>\n500", b"")
        return subprocess.CompletedProcess(cmd, 0, b"\n301", b"")

    monkeypatch.setattr(im.subprocess, "run", curl)
    bien, notas = im._probar_web("destino.com", "1.2.3.4")
    assert bien and "Error establishing" in notas[0] and notas[1] == "http: 301"


def test_dns_apunta_y_cloudflare(monkeypatch):
    monkeypatch.setattr(im, "_resolver", lambda n, t="A": ["1.2.3.4"])
    assert all(v["apunta"] for v in im._evaluar_dns("d.com", "1.2.3.4").values())
    monkeypatch.setattr(im, "_resolver", lambda n, t="A": ["104.21.3.4"])
    assert im._evaluar_dns("d.com", "1.2.3.4")["d.com"]["cloudflare"]


def test_dns_no_apunta_explica_el_registro_a(monkeypatch, capsys):
    monkeypatch.setattr(im, "_resolver", lambda n, t="A": ["ns1.proveedor.com"] if t == "NS" else ["9.9.9.9"])
    _respuestas(monkeypatch, "1")
    im._explicar_dns("d.com", "1.2.3.4", im._evaluar_dns("d.com", "1.2.3.4"))
    salida = capsys.readouterr().out
    assert "apunta a 9.9.9.9" in salida and "registro A de «@»" in salida
    assert "Nameservers (el DNS" not in salida and "ns1.proveedor.com" in salida


# --- Comando --------------------------------------------------------------


def test_importar_aparece_en_la_ayuda():
    assert "importar" in runner.invoke(app, ["help"]).output


def test_importar_json_sin_zip_da_error_json():
    r = runner.invoke(app, ["importar", "--json"])
    assert r.exit_code == 1
    assert "falta el zip" in json.loads(r.output)["error"]


def test_importar_sin_zip_y_vacio_sale_sin_tocar_nada():
    r = runner.invoke(app, ["importar"], input="\n")
    assert r.exit_code == 2 and "no se ha importado nada" in r.output


def test_importar_zip_danado_no_conecta(tmp_path, monkeypatch):
    llamadas = []
    monkeypatch.setattr(im.subprocess, "run", lambda *a, **k: llamadas.append(a))
    malo = tmp_path / "malo.zip"
    malo.write_bytes(b"no es un zip")
    r = runner.invoke(app, ["importar", str(malo), "u@1.2.3.4"])
    assert r.exit_code == 1 and "no es un zip válido" in r.output and not llamadas


# --- Búsqueda de WordPress en el VPS --------------------------------------


def _sitio_wordops(base: Path) -> None:
    htdocs = base / "sitio.com" / "htdocs"
    (htdocs / "wp-content").mkdir(parents=True)
    (htdocs / "wp-includes").mkdir()
    (htdocs / "wp-includes" / "version.php").write_text("<?php\n$wp_version = '7.2';\n")
    (base / "sitio.com" / "wp-config.php").write_text("<?php\n")


def _ejecutar_sh(script: str, home: Path, path: str = "/usr/bin:/bin") -> str:
    return subprocess.run(
        ["sh", "-c", script], env={"HOME": str(home), "PATH": path},
        capture_output=True, text=True, check=True,
    ).stdout


@pytest.fixture
def var_www_enlazado(tmp_path):
    """Como en el VPS real: la carpeta web es un enlace simbólico a otro disco."""
    _sitio_wordops(tmp_path / "mnt_sites")
    (tmp_path / "www").symlink_to(tmp_path / "mnt_sites")
    (tmp_path / "home").mkdir()
    return tmp_path


@pytest.mark.skipif(sys.platform == "win32", reason="script de shell del servidor")
def test_descubrir_entra_en_var_www_enlazado(var_www_enlazado):
    www = var_www_enlazado / "www"
    script = im._DESCUBRIR_SCRIPT.replace("/var/www /home", str(www))
    salida = _ejecutar_sh(script, var_www_enlazado / "home")
    assert f"CANDIDATE\t{www}/sitio.com/htdocs\t{www}/sitio.com/wp-config.php\t7.2" in salida
    assert "WORDOPS" not in salida


def test_descubrir_avisa_si_hay_wordops(var_www_enlazado):
    wo = var_www_enlazado / "bin" / "wo"
    wo.parent.mkdir()
    wo.write_text("#!/bin/sh\n")
    wo.chmod(0o755)
    script = im._DESCUBRIR_SCRIPT.replace("/var/www /home", str(var_www_enlazado / "www"))
    salida = _ejecutar_sh(script, var_www_enlazado / "home", f"{wo.parent}:/usr/bin:/bin")
    assert salida.splitlines()[0] == "WORDOPS"


@pytest.mark.skipif(sys.platform == "win32", reason="script de shell del servidor")
def test_exportar_entra_en_un_home_enlazado(var_www_enlazado):
    salida = _ejecutar_sh(cli._EXPORTAR_REMOTE_SCRIPT, var_www_enlazado / "www")
    assert f"{var_www_enlazado}/www/sitio.com/htdocs" in salida


def test_sin_wordpress_con_wordops():
    remoto = _RemotoFalso([("command -v wo", 0, "WORDOPS\n")])
    with pytest.raises(im._ImportarError, match="WordOps está instalado"):
        im._preparar_plan(remoto, "u@vps", None, None, True)


def test_sin_wordpress_ni_wordops():
    with pytest.raises(im._ImportarError, match="no encontré WordOps ni"):
        im._preparar_plan(_RemotoFalso([]), "u@vps", None, None, True)


def test_url_del_sitio_en_volcados_con_una_fila_por_linea(tmp_path):
    """mariadb-dump 11 pone cada fila del INSERT en su propia línea."""
    sql = (
        b"-- MariaDB dump\n"
        b"CREATE TABLE `wp_options` (`option_id` bigint);\n"
        b"INSERT INTO `wp_options` VALUES\n"
        b"(1,'cron','a;b','yes'),\n"
        b"(2,'siteurl','https://origen.com','yes'),\n"
        b"(3,'home','https://origen.com','yes');\n"
        b"-- Dump completed on 2026-12-21\n"
    )
    assert im._verificar_respaldo(_zip(tmp_path, sql=sql)).site_url == "https://origen.com"


def test_url_del_sitio_no_se_toma_de_otra_tabla(tmp_path):
    sql = SQL.replace(
        b"INSERT INTO `wp_options` VALUES (1,'siteurl','https://origen.com','yes'),(2,'home','https://origen.com','yes');\n",
        b"INSERT INTO `wp_options` VALUES\n(1,'x','y','yes');\n"
        b"INSERT INTO `wp_posts` VALUES\n(9,'siteurl','https://otra.com','yes');\n",
    )
    assert im._verificar_respaldo(_zip(tmp_path, sql=sql)).site_url is None
