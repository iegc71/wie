import gzip
import io
import json
import shlex
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

import wie.cli as cli
import wie.importar as im
from falsos import RemotoFalso, respuestas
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


def test_admin_nuevo_con_la_clave_por_stdin(monkeypatch):
    remoto = RemotoFalso([("user get nuevo", 1, ""), ("user get n@destino.com", 1, "")])
    assert im._crear_admin(remoto, _plan()) == "creado"
    script, entrada = remoto.llamadas[-1]
    assert "user create nuevo n@destino.com --role=administrator --prompt=user_pass" in script
    assert entrada == b"ClaveSegura9\n"
    assert all("ClaveSegura9" not in s for s, _ in remoto.llamadas)


def test_admin_existente_sobrescribe_clave_y_rol(monkeypatch):
    respuestas(monkeypatch, "s", "s")
    remoto = RemotoFalso([("user get nuevo", 0, "editor")])
    assert im._crear_admin(remoto, _plan()) == "clave actualizada y rol de administrador"
    scripts = [s for s, _ in remoto.llamadas]
    assert any("user update nuevo --prompt=user_pass" in s for s in scripts)
    assert any("user set-role nuevo administrator" in s for s in scripts)


def test_admin_existente_sin_sobrescribir(monkeypatch):
    respuestas(monkeypatch, "n")
    remoto = RemotoFalso([("user get nuevo", 0, "administrator")])
    assert im._crear_admin(remoto, _plan()) == "existente, sin cambios"
    assert not any("user update" in s for s, _ in remoto.llamadas)


def test_admin_email_de_otro_usuario_pide_otro(monkeypatch):
    respuestas(monkeypatch, "otro@destino.com")
    estado = {"veces": 0}

    def email_ocupado():
        estado["veces"] += 1
        return "otrousuario"

    remoto = RemotoFalso([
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

    remoto = RemotoFalso([("wp_cache_set", 0, escribe)])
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
    assert im._probar_redis(RemotoFalso([("wp_cache_set", 0, "NO")]))[0] == "no_usa"
    remoto = RemotoFalso([("wp_cache_set", 0, "EXT"), ("wp_cache_get", 0, "")])
    assert im._probar_redis(remoto)[0] == "sin_persistir"


def test_carga_rota_desactiva_dropins(monkeypatch):
    respuestas(monkeypatch, "s")
    cargas = iter(["", "WIE_CARGA_OK"])
    remoto = RemotoFalso([
        ("advanced-cache.php", 0, "WIE\tobject-cache.php\tlitespeed\n"),
        ("WIE_CARGA_OK", 0, lambda: next(cargas)),
    ])
    resultado = im._comprobar_carga(remoto)
    assert resultado["dropins_desactivados"] == ["object-cache.php"]
    assert any("object-cache.php.wie-off" in s for s, _ in remoto.llamadas)


def test_carga_rota_sin_desactivar_falla(monkeypatch):
    respuestas(monkeypatch, "n")
    remoto = RemotoFalso([
        ("advanced-cache.php", 0, "WIE\tobject-cache.php\tlitespeed\n"),
        ("WIE_CARGA_OK", 1, ""),
    ])
    with pytest.raises(im._ImportarError, match="no carga"):
        im._comprobar_carga(remoto)


def test_detalle_prefiere_el_error_real():
    r = subprocess.CompletedProcess([], 255, "", "PHP Fatal error:  Uncaught Error: X in y.php\n"
        "This error may have been caused by a theme or plugin.\nTo skip all plugins and themes, run again\n")
    assert "Fatal error" in im._detalle(r) and "theme or plugin" not in im._detalle(r)


# --- Validación -----------------------------------------------------


def test_probar_web_detecta_error_de_bd(monkeypatch):
    def curl(cmd, **kw):
        if cmd[-1].startswith("https"):
            return subprocess.CompletedProcess(cmd, 0, b"<h1>Error establishing a database connection</h1>\n500", b"")
        return subprocess.CompletedProcess(cmd, 0, b"\n301", b"")

    monkeypatch.setattr(im.subprocess, "run", curl)
    bien, notas = im._probar_web("destino.com", "1.2.3.4")
    assert bien and "Error establishing" in notas[0] and notas[1] == "http: 301"


# --- Comando --------------------------------------------------------------


def test_importar_aparece_en_la_ayuda():
    assert "import" in runner.invoke(app, ["help"]).output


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
    remoto = RemotoFalso([("command -v wo", 0, "WORDOPS\n")])
    with pytest.raises(im._ImportarError, match="WordOps está instalado"):
        im._preparar_plan(remoto, "u@vps", None, None, True)


def test_sin_wordpress_ni_wordops():
    with pytest.raises(im._ImportarError, match="no encontré WordOps ni"):
        im._preparar_plan(RemotoFalso([]), "u@vps", None, None, True)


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


# --- Piezas comunes -------------------------------------------------------


@pytest.mark.parametrize("modo, con_sudo", [("sudo", True), ("directo", True), ("root", False)])
def test_como_root_usa_sudo_salvo_como_root(monkeypatch, modo, con_sudo):
    llamadas = []

    def ssh(comando, **kw):
        llamadas.append((comando, kw["input"]))
        return subprocess.CompletedProcess(comando, 0, b"hecho", b"")

    monkeypatch.setattr(im.subprocess, "run", ssh)
    remoto = im._Remoto("u@vps", [])
    remoto.modo, remoto.owner = modo, "www-data"
    r = remoto.como_root("nginx -t", entrada=b"x")
    comando, entrada = llamadas[0]
    orden = shlex.split(comando[-1])
    assert r.stdout == "hecho" and entrada == b"x"
    assert orden[:2] == ["sh", "-c"]
    # Sin cabecera del sitio y sin pasar por el dueño.
    assert orden[2] == ("sudo -n sh -c 'nginx -t'" if con_sudo else "nginx -t")


@pytest.mark.parametrize("me, owner, con_sudo", [
    ("root", "root", False),  # queda en modo «directo»
    ("root", "www-data", False),  # queda en modo «sudo»
    ("deploy", "www-data", True),
])
def test_como_root_no_usa_sudo_si_se_entra_como_root(monkeypatch, me, owner, con_sudo):
    llamadas = []

    def ssh(comando, **kw):
        llamadas.append(comando[-1])
        salida = "WIE\twpbin\t/usr/bin/wp\n"
        if "sudo_owner=" in comando[-1]:
            salida = f"WIE\towner\t{owner}\nWIE\tme\t{me}\nWIE\tsudo_owner\tyes\n"
        return subprocess.CompletedProcess(comando, 0, salida.encode(), b"")

    monkeypatch.setattr(im.subprocess, "run", ssh)
    remoto = im._Remoto("u@vps", [])
    im._leer_sitio(remoto)
    remoto.como_root("nginx -t")
    orden = shlex.split(llamadas[-1])
    assert orden[2] == ("sudo -n sh -c 'nginx -t'" if con_sudo else "nginx -t")


def _remoto_con_sitio(info: str, *, me: str = "www-data") -> RemotoFalso:
    return RemotoFalso([
        ("CANDIDATE", 0, "CANDIDATE\t/var/www/destino.com/htdocs\t/var/www/destino.com/wp-config.php\t6.8\n"),
        ("sudo_owner=", 0, f"WIE\towner\twww-data\nWIE\tgroup\twww-data\nWIE\tme\t{me}\n"
                           "WIE\tsudo_owner\tyes\nWIE\two\tyes\n"),
        ("prefix_line", 0, info),
    ])


def test_localizar_sitio_sin_exigir_escritura():
    # Ni tar, ni permiso de escritura en la raíz o en wp-config.php.
    remoto = _remoto_con_sitio("WIE\twpbin\t/usr/bin/wp\nWIE\twp_version\t6.8\n", me="deploy")
    dominio, permisos, info = im._localizar_sitio(remoto, None, True, exigir_escritura=False)
    assert dominio == "destino.com"
    assert permisos["wo"] == "yes" and info["wp_version"] == "6.8"
    assert remoto.root == "/var/www/destino.com/htdocs"
    assert remoto.cfg == "/var/www/destino.com/wp-config.php"
    assert (remoto.modo, remoto.owner, remoto.wpbin) == ("sudo", "www-data", "/usr/bin/wp")


@pytest.mark.parametrize("info, motivo", [
    ("WIE\twpbin\t/usr/bin/wp\n", "tar o gzip"),
    ("WIE\twpbin\t/usr/bin/wp\nWIE\ttar_gzip\tyes\n", "no se puede escribir"),
    ("", "WP-CLI"),
])
def test_localizar_sitio_exige_por_defecto(info, motivo):
    with pytest.raises(im._ImportarError, match=motivo):
        im._localizar_sitio(_remoto_con_sitio(info), "destino.com", True)


@pytest.mark.parametrize("opciones, verbo", [({}, "Importar"), ({"verbo": "Trabajar"}, "Trabajar")])
def test_localizar_sitio_pregunta_con_el_verbo_y_admite_un_no(monkeypatch, opciones, verbo):
    preguntas = []
    monkeypatch.setattr(im, "_preguntar", lambda texto, **k: preguntas.append(texto) or "n")
    remoto = _remoto_con_sitio("")
    assert im._localizar_sitio(remoto, None, False, **opciones) is None
    assert f"¿{verbo} en «destino.com»?" in preguntas[0]
    assert len(remoto.llamadas) == 1


_DOS_SITIOS = (
    "CANDIDATE\t/var/www/uno.com/htdocs\t/var/www/uno.com/wp-config.php\t6.8\n"
    "CANDIDATE\t/var/www/dos.com/htdocs\t/var/www/dos.com/wp-config.php\t6.8\n"
)


@pytest.mark.parametrize("opciones, donde", [({}, "importar"), ({"verbo": "Trabajar"}, "trabajar")])
def test_localizar_sitio_la_lista_pregunta_con_el_verbo(monkeypatch, opciones, donde):
    remoto = RemotoFalso([("CANDIDATE", 0, _DOS_SITIOS)])
    preguntas = []
    monkeypatch.setattr(im, "_preguntar", lambda texto, **k: preguntas.append(texto) or "")
    assert im._localizar_sitio(remoto, None, False, **opciones) is None
    que = "el dominio o la ruta" if donde == "importar" else "el número o la ruta completa"
    assert preguntas == [f"Escribe {que} del sitio donde {donde} (vacío para salir)"]


_SIN_DOMINIO = "CANDIDATE\t/home/u/public_html\t/home/u/public_html/wp-config.php\t6.8\n"
_BUSQUE = "(busqué en el home, /var/www y /home)"
_REVISA_SERVIDOR = (
    "Comprueba que [servidor] es el correcto y que entras con un usuario que pueda leer sus sitios."
)


@pytest.mark.parametrize("encontrados, dominio, de_import, de_los_demas", [
    (
        _DOS_SITIOS, None,
        "indica --domain con el sitio del VPS donde importar.",
        "falta el argumento [sitio]: hay varios WordPress en el VPS: /var/www/dos.com/htdocs, "
        "/var/www/uno.com/htdocs. Indica el dominio de aquel donde trabajar.",
    ),
    (
        _DOS_SITIOS, "tres.com",
        "indica --domain con el sitio del VPS donde importar.",
        "'tres.com' no está entre los WordPress del VPS (encontrados: /var/www/dos.com/htdocs, "
        "/var/www/uno.com/htdocs): revisa [sitio] o ejecuta sin --json para elegirlo de la lista.",
    ),
    (
        _SIN_DOMINIO, None,
        "indica --domain: la ruta del sitio no revela el dominio.",
        "no se ha podido comprobar el dominio del WordPress de /home/u/public_html (su `home` está "
        "vacío o no es válido). Comprueba que su base de datos responde o ejecuta sin --json para "
        "confirmarlo.",
    ),
    (
        "WORDOPS\n", None,
        f"WordOps está instalado, pero no encontré ningún sitio WordPress en el VPS {_BUSQUE}. "
        "Crea uno limpio: `sudo wo site create <dominio> --wp`.",
        f"WordOps está instalado, pero no encontré ningún WordPress en el VPS {_BUSQUE}. "
        f"{_REVISA_SERVIDOR}",
    ),
    (
        "", None,
        f"no encontré WordOps ni ningún WordPress en el VPS {_BUSQUE}. "
        "Instala primero un WordPress limpio.",
        f"no encontré ningún WordPress en el VPS {_BUSQUE}. {_REVISA_SERVIDOR}",
    ),
], ids=["varios", "no_esta", "sin_dominio", "wordops_vacio", "vacio"])
def test_localizar_sitio_cada_comando_dice_que_hacer(encontrados, dominio, de_import, de_los_demas):
    for opciones, esperado in (({}, de_import), ({"verbo": "Trabajar"}, de_los_demas)):
        remoto = RemotoFalso([
            ("CANDIDATE", 0, encontrados),
            ("sudo_owner=", 0, "WIE\towner\tu\nWIE\tme\tu\n"),
            ("prefix_line", 0, "WIE\twpbin\t/usr/bin/wp\nWIE\ttar_gzip\tyes\n"
                               "WIE\troot_writable\tyes\nWIE\tconfig_writable\tyes\n"),
        ])
        with pytest.raises(im._ImportarError) as error:
            im._localizar_sitio(remoto, dominio, True, **opciones)
        assert str(error.value) == esperado


_CLONADOS = (
    "CANDIDATE\t/home/u/ejemplo.com\t/home/u/ejemplo.com/wp-config.php\t6.8\n"
    "CANDIDATE\t/var/www/ejemplo.com/htdocs\t/var/www/ejemplo.com/wp-config.php\t6.8\n"
)


@pytest.mark.parametrize("encontrados, dominio, respuestas_dadas, preguntas_hechas", [
    # Coincidencia parcial de la ruta: import la acepta sin preguntar.
    (_DOS_SITIOS, "no.com", [], 0),
    # Elegido otro sitio, import conserva el dominio escrito (es el que se migra).
    (_DOS_SITIOS, "nuevo.com", ["uno.com"], 1),
    (_SIN_DOMINIO, "nuevo.com", ["s"], 1),
    (_CLONADOS, "ejemplo.com", [], 0),
])
def test_import_conserva_el_dominio_escrito(monkeypatch, encontrados, dominio, respuestas_dadas,
                                            preguntas_hechas):
    remoto = RemotoFalso([
        ("CANDIDATE", 0, encontrados),
        ("sudo_owner=", 0, "WIE\towner\tu\nWIE\tme\tu\n"),
        ("prefix_line", 0, "WIE\twpbin\t/usr/bin/wp\nWIE\thome\thttps://origen.com\n"),
    ])
    preguntas = []
    monkeypatch.setattr(
        im, "_preguntar", lambda texto, **k: preguntas.append(texto) or respuestas_dadas.pop(0)
    )
    assert im._localizar_sitio(remoto, dominio, False, exigir_escritura=False)[0] == dominio
    assert len(preguntas) == preguntas_hechas
    if encontrados == _SIN_DOMINIO:
        assert "¿Importar en «/home/u/public_html»?" in preguntas[0]


# Fuera del CSI: `typer.echo` ya quita los colores cuando no hay terminal.
_SUCIO = "\x1b]0;malo\x07\u202e\x07"


def _sucios(*rutas):
    return "".join(
        f"CANDIDATE\t{r}{_SUCIO}\t{r}/wp-config.php\t6.8{_SUCIO}\n" for r in rutas
    )


def _sin_controles(texto):
    assert not any(c in texto for c in "\x1b\x07\u202e") and "malo" not in texto


@pytest.mark.parametrize("rutas, dominio", [
    (("/var/www/uno.com/htdocs", "/var/www/dos.com/htdocs"), None),
    (("/var/www/uno.com/htdocs", "/var/www/dos.com/htdocs"), "tres.com"),
    (("/home/a/uno.com", "/srv/uno.com"), "uno.com"),
    (("/home/a/public_html", "/home/b/public_html"), "tres.com"),  # por `home`
])
def test_localizar_sitio_con_json_limpia_las_rutas(rutas, dominio):
    remoto = RemotoFalso([("CANDIDATE", 0, _sucios(*rutas))])
    with pytest.raises(im._ImportarError) as error:
        im._localizar_sitio(remoto, dominio, True, exigir_escritura=False, verbo="Trabajar")
    _sin_controles(str(error.value))
    assert all(ruta in str(error.value) for ruta in rutas)


@pytest.mark.parametrize("rutas", [
    ("/home/a/public_html",),
    ("/var/www/uno.com/htdocs", "/var/www/dos.com/htdocs"),
])
def test_localizar_sitio_limpia_lo_que_pregunta_y_lista(monkeypatch, capsys, rutas):
    remoto = RemotoFalso([("CANDIDATE", 0, _sucios(*rutas))])
    preguntas = []
    monkeypatch.setattr(im, "_preguntar", lambda texto, **k: preguntas.append(texto) or "")
    assert im._localizar_sitio(remoto, None, False, exigir_escritura=False, verbo="Trabajar") is None
    visto = "".join(preguntas) + "".join(capsys.readouterr())
    _sin_controles(visto)
    assert all(ruta in visto for ruta in rutas)


@pytest.mark.parametrize("home, dominio", [("", "uno.com"), ("", None), ("https://otro.com", "uno.com")])
def test_localizar_sitio_limpia_la_ruta_al_comprobar_el_home(monkeypatch, capsys, home, dominio):
    remoto = RemotoFalso([
        ("CANDIDATE", 0, _sucios("/home/a/public_html")),
        ("sudo_owner=", 0, "WIE\towner\tu\nWIE\tme\tu\n"),
        ("prefix_line", 0, f"WIE\twpbin\t/usr/bin/wp\nWIE\thome\t{home}\n"),
    ])
    preguntas = []
    contestadas = ["s"]  # abrir el único sitio
    monkeypatch.setattr(
        im, "_preguntar",
        lambda texto, **k: preguntas.append(texto) or (contestadas.pop() if contestadas else ""),
    )
    im._localizar_sitio(remoto, dominio, False, exigir_escritura=False, verbo="Trabajar")
    visto = "".join(preguntas) + "".join(capsys.readouterr())
    _sin_controles(visto)
    assert "/home/a/public_html" in visto


def test_reemplazar_url_en_ensayo_no_cambia_nada():
    remoto = RemotoFalso([("search-replace", 0, "3\n")])
    pares = im._pares_url("origen.com", "destino.com")
    assert im._reemplazar_url(remoto, pares, ensayo=True) == 3 * len(pares)
    assert len(remoto.llamadas) == len(pares)
    assert all("--dry-run" in script for script, _ in remoto.llamadas)


def test_reemplazar_url_cambia_solo_los_pares_con_resultados():
    remoto = RemotoFalso([("www.origen.com", 0, "0\n"), ("search-replace", 0, "2\n")])
    assert im._reemplazar_url(remoto, im._pares_url("origen.com", "destino.com")) == 4
    hechas = [s for s, _ in remoto.llamadas if "--dry-run" not in s]
    assert len(hechas) == 2 and not any("www." in s for s in hechas)


class _RemotoLocal(im._Remoto):
    """Ejecuta el script en este equipo, con un `wp` de mentira."""

    def _comando(self, script, como_dueno):
        return ["sh", "-c", script]


@pytest.mark.skipif(sys.platform == "win32", reason="script de shell del servidor")
@pytest.mark.parametrize("dropin, wie_p, poner, estado, hace", [
    (None, "", False, "sin_persistente", "cache flush"),
    ("LiteSpeed", "si", True, "ajena", None),
    ("Redis Object Cache", "si", False, "vaciada", "cache flush"),
    ("Redis Object Cache", "no", False, "sin_prefijo", None),
    ("Redis Object Cache", "no", True, "prefijo_nuevo",
     "config set WP_REDIS_PREFIX destino.com: --type=constant"),
    ("Redis Object Cache", "total", True, "fallo", None),
])
def test_vaciar_objetos_solo_vacia_cuando_es_seguro(tmp_path, dropin, wie_p, poner, estado, hace):
    registro = tmp_path / "ordenes"
    wp = tmp_path / "wp"
    wp.write_text(
        "#!/bin/sh\nshift\n"
        f'if [ "$1" = eval ]; then echo "Aviso de un plugin"; echo "WIE_P={wie_p}"; '
        f'echo "WIE_C="{shlex.quote(str(tmp_path / "wp-content"))}; exit 0; fi\n'
        f'echo "$WP_REDIS_SELECTIVE_FLUSH $*" >> {shlex.quote(str(registro))}\n'
    )
    wp.chmod(0o755)
    (tmp_path / "wp-content").mkdir()
    if dropin:
        (tmp_path / "wp-content" / "object-cache.php").write_text(f"<?php\n// {dropin}\n")
    remoto = _RemotoLocal("u@vps", [])
    remoto.root, remoto.wpbin = str(tmp_path), str(wp)

    assert im._vaciar_objetos(remoto, "destino.com", poner_prefijo=poner) == estado
    ordenes = registro.read_text().splitlines() if registro.exists() else []
    if hace is None:
        assert ordenes == []
    else:
        assert len(ordenes) == 1 and ordenes[0].startswith(f"1 {hace}")


def _vaciar_con_php(tmp_path, constantes, *, contenido="wp-content", dropin="Redis Object Cache",
                    carga=True, poner=False):
    """Como el anterior, pero el PHP del script se ejecuta de verdad.

    `contenido` es el WP_CONTENT_DIR, relativo a la raíz; con `carga=False`
    WordPress no arranca.
    """
    carpeta = tmp_path / contenido
    carpeta.mkdir()
    if dropin:
        (carpeta / "object-cache.php").write_text(f"<?php\n// {dropin}\n")
    wordpress = tmp_path / "wordpress.php"
    wordpress.write_text(f"<?php\ndefine('WP_CONTENT_DIR', '{carpeta}');\n{constantes}\n")
    arranque = f"require '{wordpress}';" if carga else "exit(255);"
    registro = tmp_path / "ordenes"
    wp = tmp_path / "wp"
    wp.write_text(
        "#!/bin/sh\nshift\n"
        f'if [ "$1" = eval ]; then exec {shlex.quote(shutil.which("php"))} -r "{arranque}$2"; fi\n'
        f'echo "$*" >> {shlex.quote(str(registro))}\n'
    )
    wp.chmod(0o755)
    remoto = _RemotoLocal("u@vps", [])
    remoto.root, remoto.wpbin = str(tmp_path), str(wp)
    estado = im._vaciar_objetos(remoto, "destino.com", poner_prefijo=poner)
    return estado, registro.read_text().splitlines() if registro.exists() else []


_CON_PHP = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("php") is None, reason="necesita sh y php"
)
_SELECTIVO = "define('WP_REDIS_SELECTIVE_FLUSH', true);"


@_CON_PHP
@pytest.mark.parametrize("prefijo, poner, estado, hace", [
    ("", False, "sin_prefijo", None),
    ("  ", False, "sin_prefijo", None),  # el plugin lo recorta y vaciaría todo
    (" \t\n", False, "sin_prefijo", None),
    ("  ", True, "prefijo_nuevo", "config set WP_REDIS_PREFIX destino.com:"),
    ("destino.com:", False, "vaciada", "cache flush"),
])
def test_un_prefijo_en_blanco_no_cuenta(tmp_path, prefijo, poner, estado, hace):
    constantes = f'define("WP_REDIS_PREFIX", "{prefijo}");' + _SELECTIVO
    dado, ordenes = _vaciar_con_php(tmp_path, constantes, poner=poner)
    assert dado == estado
    assert ordenes == [] if hace is None else len(ordenes) == 1 and ordenes[0].startswith(hace)


@_CON_PHP
@pytest.mark.parametrize("dropin, estado", [
    ("Redis Object Cache", "sin_prefijo"), ("LiteSpeed", "ajena"),
])
def test_el_dropin_se_busca_en_wp_content_dir(tmp_path, dropin, estado):
    """Bedrock y otros mueven wp-content: en $R/wp-content no hay nada."""
    dado, ordenes = _vaciar_con_php(tmp_path, "", contenido="app", dropin=dropin)
    assert dado == estado and ordenes == []


@_CON_PHP
def test_sin_dropin_en_wp_content_dir_se_vacia(tmp_path):
    dado, ordenes = _vaciar_con_php(tmp_path, "", contenido="app", dropin=None)
    assert dado == "sin_persistente"
    assert len(ordenes) == 1 and ordenes[0].startswith("cache flush")


@_CON_PHP
def test_sin_saber_donde_esta_wp_content_no_se_vacia(tmp_path):
    dado, ordenes = _vaciar_con_php(tmp_path, "", contenido="app", carga=False)
    assert dado == "fallo" and ordenes == []


def test_vaciar_objetos_sin_respuesta_es_fallo():
    assert im._vaciar_objetos(RemotoFalso([]), "destino.com") == "fallo"


# --- Entrando como root: WordPress nunca se ejecuta como root ---------------


_DE_ROOT = "WIE\towner\twww-data\nWIE\tgroup\twww-data\nWIE\tme\troot\nWIE\tsudo_owner\tno\n"
_DUENO = "WIE\tuid\t33\nWIE\thome\t/var/www\nWIE\trunuser\tyes\n"


def _como_root(*antes, permisos=_DE_ROOT, dueno=_DUENO, candidatos=None):
    candidatos = candidatos or (
        "CANDIDATE\t/var/www/destino.com/htdocs\t/var/www/destino.com/wp-config.php\t6.8\n"
    )
    return RemotoFalso([
        *antes,
        ("CANDIDATE", 0, candidatos),
        ("sudo_owner=", 0, permisos),
        ("id -u -- ", 0, dueno),
        ("prefix_line", 0, "WIE\twpbin\t/usr/bin/wp\nWIE\thome\thttps://destino.com\n"),
    ])


def _con_wp(remoto):
    """Los scripts del sitio: los únicos que definen `wpx` y pueden llamar a WP-CLI."""
    return [script for script, _ in remoto.llamadas if "prefix_line" in script or "wpx " in script]


def _trabajar(remoto, dominio=None, as_json=True, **opciones):
    return im._localizar_sitio(
        remoto, dominio, as_json, exigir_escritura=False, verbo="Trabajar", **opciones
    )


def _ordenes_ssh(monkeypatch, remoto):
    """El `_Remoto` de siempre sobre las reglas del falso; devuelve las órdenes enviadas."""
    ordenes = []

    def ssh(comando, **kw):
        ordenes.append(comando[-1])
        dentro = shlex.split(comando[-1])[-1]
        r = RemotoFalso.run(remoto, dentro, entrada=kw["input"])
        return subprocess.CompletedProcess(comando, r.returncode, r.stdout.encode(), b"")

    monkeypatch.setattr(im.subprocess, "run", ssh)
    remoto.run = lambda script, **kw: im._Remoto.run(remoto, script, **kw)
    return ordenes


def test_entrando_como_root_el_sitio_va_con_runuser(monkeypatch):
    remoto = _como_root()
    ordenes = _ordenes_ssh(monkeypatch, remoto)
    _trabajar(remoto, sin_root=True)
    assert (remoto.modo, remoto.home) == ("runuser", "/var/www")
    [info] = [shlex.split(o) for o in ordenes if "prefix_line" in o]
    assert info[:-1] == ["runuser", "-u", "www-data", "--", "sh", "-c"]
    # `runuser -u` conserva el HOME y la carpeta de root.
    assert info[-1].startswith("export HOME=/var/www\ncd /\n")
    assert "ALLOWROOT=\n" in info[-1] and "--allow-root" not in info[-1]
    # Lo que no toca WordPress sigue como root.
    assert all(o.startswith("sh -c ") for o in ordenes if "prefix_line" not in o)

    del ordenes[:]
    remoto.como_root("nginx -t")
    assert ordenes == ["sh -c 'nginx -t'"]


def test_runuser_cita_el_dueno_y_su_carpeta():
    remoto = im._Remoto("u@vps", [])
    remoto.modo, remoto.owner, remoto.home = "runuser", "a b;id", "/home/a b'$(id)"
    orden = shlex.split(remoto._comando("echo hola", True)[-1])
    assert orden[:-1] == ["runuser", "-u", "a b;id", "--", "sh", "-c"]
    assert orden[-1] == f"export HOME={shlex.quote(remoto.home)}\ncd /\necho hola"
    assert shlex.split(remoto._comando("echo hola", False)[-1]) == ["sh", "-c", "echo hola"]


def test_runuser_conserva_el_limite(monkeypatch):
    limites = []

    def ssh(comando, **kw):
        limites.append(kw["timeout"])
        return subprocess.CompletedProcess(comando, 0, b"", b"")

    monkeypatch.setattr(im.subprocess, "run", ssh)
    remoto = im._Remoto("u@vps", [])
    remoto.modo, remoto.owner, remoto.home = "runuser", "www-data", "/var/www"
    remoto.run("echo hola", timeout=75)
    assert limites == [75]


@pytest.mark.parametrize("permisos, modo", [
    (_DE_ROOT.replace("sudo_owner\tno", "sudo_owner\tyes"), "sudo"),
    (_DE_ROOT.replace("me\troot", "me\twww-data"), "directo"),
])
def test_con_sin_root_los_demas_modos_no_cambian(permisos, modo):
    # Ni hace falta `runuser`.
    remoto = _como_root(permisos=permisos, dueno="WIE\tuid\t33\nWIE\thome\t\n")
    _trabajar(remoto, sin_root=True)
    assert remoto.modo == modo


@pytest.mark.parametrize("owner, uid, me, sudo", [
    ("root", "0", "root", "no"),  # sería «directo»
    ("toor", "0", "root", "no"),  # sería «runuser»
    ("toor", "0", "root", "yes"),
    ("toor", "0", "toor", "no"),
    ("root", "0", "deploy", "yes"),
    ("root", "", "root", "no"),
])
def test_un_dueno_de_uid_0_es_un_error_antes_de_wp(owner, uid, me, sudo):
    permisos = f"WIE\towner\t{owner}\nWIE\tme\t{me}\nWIE\tsudo_owner\t{sudo}\n"
    remoto = _como_root(
        permisos=permisos, dueno=f"WIE\tuid\t{uid}\nWIE\thome\t/root\nWIE\trunuser\tyes\n"
    )
    with pytest.raises(im._ImportarError, match="uid 0.*no debe ser de root"):
        _trabajar(remoto, sin_root=True)
    assert _con_wp(remoto) == []


@pytest.mark.parametrize("dueno, motivo", [
    ("WIE\tuid\t33\nWIE\thome\t/var/www\n", "falta runuser"),
    ("WIE\tuid\t\nWIE\thome\t/var/www\nWIE\trunuser\tyes\n", "uid"),
    ("", "uid"),
    ("WIE\tuid\t33\nWIE\thome\t\nWIE\trunuser\tyes\n", "carpeta personal"),
])
def test_sin_poder_actuar_como_el_dueno_no_se_llama_a_wp(dueno, motivo):
    remoto = _como_root(dueno=dueno)
    with pytest.raises(im._ImportarError, match=motivo):
        _trabajar(remoto, sin_root=True)
    assert _con_wp(remoto) == []


_DOS_SIN_DOMINIO = (
    "CANDIDATE\t/home/a/public_html\t/home/a/public_html/wp-config.php\t6.8\n"
    "CANDIDATE\t/home/b/public_html\t/home/b/public_html/wp-config.php\t6.8\n"
)


@pytest.mark.parametrize("dueno, motivo", [
    ("WIE\tuid\t33\nWIE\thome\t/var/www\n", "falta runuser"),
    ("WIE\tuid\t0\nWIE\thome\t/root\nWIE\trunuser\tyes\n", "uid 0"),
])
def test_al_buscar_entre_varios_sitios_tambien_se_niega(dueno, motivo):
    remoto = _como_root(dueno=dueno, candidatos=_DOS_SIN_DOMINIO)
    with pytest.raises(im._ImportarError, match=motivo):
        _trabajar(remoto, "destino.com", sin_root=True)
    assert _con_wp(remoto) == []


def test_al_buscar_entre_varios_sitios_uno_ilegible_se_sigue_saltando():
    remoto = _como_root(candidatos=_DOS_SIN_DOMINIO)
    ids = iter(["", _DUENO, _DUENO])
    remoto.reglas.insert(0, ("id -u -- ", 0, lambda: next(ids)))
    _trabajar(remoto, "destino.com", sin_root=True)
    assert remoto.root == "/home/b/public_html"


def test_al_buscar_entre_varios_sitios_como_root_wp_va_con_runuser(monkeypatch):
    remoto = _como_root(candidatos=_DOS_SIN_DOMINIO)
    homes = iter(["https://otro.com", "https://destino.com", "https://destino.com"])
    remoto.reglas.insert(
        0, ("prefix_line", 0, lambda: f"WIE\twpbin\t/usr/bin/wp\nWIE\thome\t{next(homes)}\n")
    )
    ordenes = _ordenes_ssh(monkeypatch, remoto)
    _trabajar(remoto, "destino.com", sin_root=True)
    con_wp = [o for o in ordenes if "prefix_line" in o]
    assert len(con_wp) == 3 and all(o.startswith("runuser -u www-data -- sh -c ") for o in con_wp)


def test_en_import_el_modo_root_sigue_igual(monkeypatch):
    # Ni se mira el dueño, ni hace falta `runuser`, ni cambia una orden.
    remoto = _como_root(dueno="")
    ordenes = _ordenes_ssh(monkeypatch, remoto)
    im._localizar_sitio(remoto, "destino.com", True, exigir_escritura=False)
    assert remoto.modo == "root"
    assert not any("id -u -- " in o or "runuser" in o for o in ordenes)
    [info] = [o for o in ordenes if "prefix_line" in o]
    remoto.wpbin = ""  # aún no se sabía al pedirla
    assert shlex.split(info) == ["sh", "-c", remoto.cabecera() + im._INFO_SCRIPT]
    assert "ALLOWROOT=--allow-root\n" in info


class _RunuserLocal(im._Remoto):
    """Las órdenes de siempre, con `sh` en este equipo en vez de `ssh`."""

    def _comando(self, script, como_dueno):
        return ["sh", "-c", super()._comando(script, como_dueno)[-1]]


@pytest.mark.skipif(sys.platform == "win32", reason="scripts de shell del servidor")
@pytest.mark.parametrize("hay_runuser", [True, False])
def test_sh_runuser_mira_el_dueno_y_actua_como_el(tmp_path, monkeypatch, hay_runuser):
    binarios = tmp_path / "bin"
    binarios.mkdir()
    casa = tmp_path / "casa de 'www' $(x)"
    falsos = {
        "id": "echo 33",
        "getent": f"printf 'www-data:x:33:33::%s:/usr/sbin/nologin\\n' {shlex.quote(str(casa))}",
    }
    if hay_runuser:
        falsos["runuser"] = 'printf "como %s\\n" "$2"\nshift 3\nexec "$@"'
    for nombre, texto in falsos.items():
        ruta = binarios / nombre
        ruta.write_text(f"#!/bin/sh\n{texto}\n")
        ruta.chmod(0o755)
    # Solo lo de mentira y lo que usan los scripts: aquí puede haber un `runuser` de verdad.
    for nombre in ("sh", "cut"):
        (binarios / nombre).symlink_to(shutil.which(nombre))
    monkeypatch.setenv("PATH", str(binarios))
    remoto = _RunuserLocal("u@vps", [])
    remoto.modo, remoto.owner = "runuser", "www-data"
    if not hay_runuser:
        with pytest.raises(im._ImportarError, match="falta runuser"):
            im._exigir_sin_root(remoto)
        return
    im._exigir_sin_root(remoto)
    assert remoto.home == str(casa)
    r = remoto.run('printf "%s|%s" "$HOME" "$PWD"', sitio=False)
    assert r.stdout == f"como www-data\n{casa}|/"


# --- Cachés al importar: solo las de este sitio -----------------------------


def _remoto_de_caches(*antes, objetos="vaciada", paginas="WIE\tnginx\t3\nWIE\tpaginas_redis\t2\n"):
    token = {}

    class _Con(RemotoFalso):
        def run(self, script, **kw):
            if "wp_cache_set" in script:
                token["v"] = script.split('"wie_prueba", "')[1].split('"')[0]
            return super().run(script, **kw)

    return _Con([
        *antes,
        ("WIE_P", 0, f"WIE\tobjetos\t{objetos}\n"),
        ("grep -alE", 0, paginas),
        ("wp_cache_set", 0, "EXT"),
        ("wp_cache_get", 0, lambda: token["v"]),
    ])


def _scripts(remoto):
    return [s for s, _ in remoto.llamadas]


@pytest.mark.parametrize("modo, wo", [("sudo", True), ("root", True), ("sudo", False)])
def test_al_importar_se_vacia_solo_este_sitio_y_se_prueba_redis(capsys, modo, wo):
    remoto = _remoto_de_caches()
    resultado = im._caches_y_redis(remoto, _plan(modo=modo, wo=wo))
    scripts = _scripts(remoto)
    [objetos] = [s for s in scripts if "WIE_P" in s]
    assert "D=destino.com\nPONER=yes\n" in objetos
    # Ningún vaciado fuera del script que mira antes si es seguro.
    assert not [s for s in scripts if "cache flush" in s and s != objetos]
    assert not any("flushall" in s or "flushdb" in s or "wo clean" in s for s in scripts)
    [paginas] = [s for s in scripts if "grep -alE" in s]
    assert "D=destino.com\n" in paginas and "redis-cli" in paginas and "wpx" not in paginas
    assert resultado["redis"] == "persistente" and resultado["avisos"] == []
    salida = capsys.readouterr().out
    assert "nginx: 3 páginas" in salida and "páginas en Redis: 2" in salida


def test_al_importar_sin_root_se_muestra_la_orden_de_las_paginas():
    remoto = _remoto_de_caches()
    resultado = im._caches_y_redis(remoto, _plan(sudo_root=False))
    assert not any("grep -alE" in s for s in _scripts(remoto))
    [aviso] = resultado["avisos"]
    assert "root" in aviso and "redis-cli --scan --pattern 'nginx-cache:http*destino.com/*'" in aviso


@pytest.mark.parametrize("estado, dicho", [
    ("ajena", "de otro plugin"), ("fallo", "No he podido vaciar la caché de objetos"),
    ("sin_prefijo", "no tiene prefijo"),
])
def test_al_importar_si_no_se_vacia_la_cache_de_objetos_queda_avisado(estado, dicho):
    resultado = im._caches_y_redis(_remoto_de_caches(objetos=estado), _plan())
    [aviso] = resultado["avisos"]
    assert dicho in aviso


def test_al_importar_si_las_paginas_no_contestan_se_avisa_y_no_se_corta():
    remoto = _remoto_de_caches(paginas="")
    [aviso] = im._caches_y_redis(remoto, _plan())["avisos"]
    assert "páginas" in aviso and "destino\\.com" in aviso


def test_los_avisos_de_las_caches_salen_al_terminar_la_importacion(monkeypatch, capsys):
    monkeypatch.setattr(
        im, "_aplicar", lambda *a: {"cache": {"avisos": ["la caché quedó sin vaciar"]}}
    )
    respuestas(monkeypatch, "n")
    im._ejecutar(RemotoFalso([]), _plan(ip=None, wo=False), None)
    salida = capsys.readouterr()
    todo = salida.out + salida.err
    assert todo.index("Listo:") < todo.index("la caché quedó sin vaciar")


def test_al_fallar_redis_no_se_muestra_el_error_de_wordpress(capsys):
    """Puede llevar el prefijo de Redis, que sale de una clave."""
    remoto = _remoto_de_caches()
    remoto.reglas.insert(0, ("wp_cache_set", 255, "PHP Fatal error: CLAVE-SECRETA:alloptions"))
    resultado = im._caches_y_redis(remoto, _plan())
    salida = capsys.readouterr()
    assert resultado["redis"] == "sin_persistir"
    assert "CLAVE-SECRETA" not in salida.out + salida.err


def test_al_importar_sin_dropin_se_recomienda_activarlo_con_wie(capsys):
    """`wp redis enable` vacía el Redis de todos los sitios del servidor."""
    remoto = _remoto_de_caches()
    remoto.reglas.insert(0, ("wp_cache_set", 0, "NO"))
    assert im._caches_y_redis(remoto, _plan())["redis"] == "no_usa"
    salida = capsys.readouterr()
    todo = salida.out + salida.err
    assert "wie cache redis-enable u@vps destino.com" in todo
    assert "redis enable`" not in todo.replace("redis-enable", "") and "plugin install" not in todo


@pytest.mark.parametrize("posts, limpio", [(3, True), (4, False)])
def test_el_json_del_plan_dice_si_el_vps_esta_limpio(posts, limpio):
    respaldo = im.Respaldo(
        zip_path=Path("copia.zip"), sql_member="db.sql", sql_gz=False, sql_bytes=1,
        tables=["wp_options"], prefix="wp_", site_url=None, wp_content_member=None,
        wp_content_files=1, wp_content_bytes=1, upload_bytes=1,
    )
    vps = im._plan_json(_plan(posts=posts), respaldo)["vps"]
    assert vps["vps_clean"] is limpio and "clean" not in vps
