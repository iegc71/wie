import hashlib
import json
import re
import shlex
import shutil
import subprocess
import sys
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

import wie.plataforma as plataforma
import wie.salva as salva
import wie.servidor.wie_salva as srv
from wie.cli import app

runner = CliRunner()


def _dia(d: int, hora: int = 3) -> datetime:
    return datetime(2026, 12, 23, hora, tzinfo=timezone.utc) + timedelta(days=d)


def _rotar(salvas: dict, ahora: datetime, tag="salva") -> dict:
    lista = [{"id": i, "fecha": f, "tag": t} for i, (f, t) in salvas.items()]
    fuera = set(srv.sobran(lista, ahora))
    return {i: v for i, v in salvas.items() if i not in fuera}


def _niveles(salvas: dict) -> Counter:
    return Counter(srv.clasificar([(i, f) for i, (f, t) in salvas.items() if t == "salva"]).values())


def _simular(dias, salvas=None) -> dict:
    salvas = dict(salvas or {})
    for d in dias:
        salvas[f"d{d}"] = (_dia(d), "salva")
        salvas = _rotar(salvas, _dia(d))
    return salvas


# --- Retención -------------------------------------------------------------


def test_cascada_nunca_pasa_de_7_4_4_con_dias_fallidos():
    salvas: dict = {}
    for d in range(800):
        if d % 11 == 5:  # ese día la salva falló
            continue
        salvas = _simular([d], salvas)
        n = _niveles(salvas)
        assert n["diaria"] <= 7 and n["semanal"] <= 4 and n["mensual"] <= 4
    assert _niveles(salvas) == {"diaria": 7, "semanal": 4, "mensual": 4}


def test_cascada_primero_diarias_luego_semanales_y_mensuales():
    assert _niveles(_simular(range(7))) == {"diaria": 7}
    assert _niveles(_simular(range(8))) == {"diaria": 7, "semanal": 1}


def test_repetir_el_comando_no_reinicia_ni_suma_otras_7():
    salvas = _simular(range(300))
    assert _niveles(salvas) == {"diaria": 7, "semanal": 4, "mensual": 4}
    for hora in (10, 15, 18):
        salvas[f"extra{hora}"] = (_dia(299, hora), "salva")
    salvas = _rotar(salvas, _dia(299, 18))
    assert len(salvas) == 15 and "extra18" in salvas and "d299" not in salvas


def test_con_4_diarias_se_sigue_hasta_7():
    salvas = _simular(range(4))
    salvas["otra"] = (_dia(3, 10), "salva")
    salvas = _rotar(salvas, _dia(3, 10))
    assert _niveles(salvas) == {"diaria": 4}
    assert _niveles(_simular(range(4, 7), salvas)) == {"diaria": 7}


def test_pausa_larga_no_pierde_las_antiguas():
    salvas = _simular(range(300))
    salvas = _simular(range(330, 345), salvas)
    n = _niveles(salvas)
    assert n["diaria"] == 7 and n["semanal"] == 4 and n["mensual"] == 4


def test_la_puntual_caduca_a_los_4_meses_y_no_cuenta_en_la_cascada():
    salvas = _simular(range(7))
    salvas["p"] = (_dia(6, 12), "puntual")
    assert _niveles(salvas) == {"diaria": 7}
    cuatro_meses = srv.sumar_meses(_dia(6, 12), 4)
    assert "p" in _rotar(salvas, cuatro_meses - timedelta(days=1))
    assert "p" not in _rotar(salvas, cuatro_meses)


def test_sumar_meses_respeta_fin_de_mes():
    assert srv.sumar_meses(datetime(2026, 10, 31), 4).date() == date(2027, 2, 28)
    assert srv.sumar_meses(datetime(2027, 10, 31), 4).date() == date(2028, 2, 29)


def test_parsear_fecha_de_restic():
    assert srv.parsear_fecha("2026-12-23T03:00:05.123456789-06:00").utcoffset() is not None


# --- Volúmenes y destino ---------------------------------------------------

# Salidas reales del VPS (recortadas), 2026-12-23.
FINDMNT = json.dumps({"filesystems": [
    {"target": "/", "source": "/dev/sda1", "fstype": "ext4", "size": 48715948032, "avail": 2538758144,
     "uuid": "4dfb", "options": "rw,relatime,discard,errors=remount-ro"},
    {"target": "/snap/core18/3085", "source": "/dev/loop4", "fstype": "squashfs", "size": 51642368,
     "avail": 0, "uuid": None, "options": "ro,nodev,relatime"},
    {"target": "/mnt/data", "source": "/dev/sdc", "fstype": "ext4", "size": 52521566208, "avail": 42468564992,
     "uuid": "5b52", "options": "rw,relatime,stripe=256"},
    {"target": "/mnt/sites", "source": "/dev/sdb", "fstype": "ext4", "size": 52521566208, "avail": 47125938176,
     "uuid": "4e3a", "options": "rw,relatime,stripe=256"},
    {"target": "/boot/efi", "source": "/dev/sda15", "fstype": "vfat", "size": 102185984, "avail": 95597056,
     "uuid": "547D", "options": "rw,relatime"},
]})
LSBLK = json.dumps({"blockdevices": [
    {"name": "loop0", "type": "loop", "fstype": "squashfs", "size": "38.6M", "mountpoint": "/snap/snapd/1"},
    {"name": "sda", "type": "disk", "fstype": None, "size": "47G", "mountpoint": None, "children": [
        {"name": "sda1", "type": "part", "fstype": "ext4", "size": "46.9G", "mountpoint": "/"}]},
    {"name": "sdc", "type": "disk", "fstype": "ext4", "size": "50G", "mountpoint": "/mnt/data"},
    {"name": "sdd", "type": "disk", "fstype": None, "size": "100G", "mountpoint": None},
]})


def test_volumenes_descarta_snaps_boot_y_solo_lectura():
    assert [v["montaje"] for v in srv.volumenes_de(FINDMNT)] == ["/", "/mnt/data", "/mnt/sites"]


def test_disco_sin_montar_solo_se_menciona():
    assert [d["nombre"] for d in srv.sin_montar_de(LSBLK)] == ["sdd"]


def _volumenes():
    lista = srv.volumenes_de(FINDMNT)
    for v in lista:
        v["de_los_sitios"] = v["montaje"] == "/mnt/sites"
    return {"volumenes": lista, "predeterminado": "/var/www/wie-salvas", "libre_predeterminado": 47125938176}


def test_se_recomienda_el_volumen_aparte_y_luego_el_predeterminado():
    rutas = [r for r, _ in salva._opciones_destino(_volumenes(), None)]
    assert rutas == ["/mnt/data/wie-salvas", "/var/www/wie-salvas"]
    actual = [r for r, _ in salva._opciones_destino(_volumenes(), "/var/www/wie-salvas")]
    assert actual == ["/var/www/wie-salvas", "/mnt/data/wie-salvas"]


@pytest.mark.skipif(sys.platform == "win32", reason="programa del servidor, solo Unix")
def test_destino_dentro_de_un_sitio_se_rechaza(tmp_path):
    raiz = tmp_path / "a.com" / "htdocs"
    raiz.mkdir(parents=True)
    sitios = {"a.com": {"raiz": str(raiz)}}
    for malo in (raiz / "salvas", tmp_path / "a.com" / "salvas", tmp_path / "b" / "public_html" / "x"):
        with pytest.raises(srv.Fallo):
            srv.validar_destino(str(malo), sitios)
    for malo in ("relativa/ruta", "/"):
        with pytest.raises(srv.Fallo):
            srv.validar_destino(malo, sitios)
    assert srv.validar_destino(str(tmp_path / "salvas"), sitios).endswith("/salvas")


def test_volumen_desmontado_falla_en_vez_de_llenar_otro_disco(tmp_path):
    srv.comprobar_volumen({"montaje": "/"})
    with pytest.raises(srv.Fallo, match="no está montado"):
        srv.comprobar_volumen({"montaje": str(tmp_path), "uuid": "x"})


# --- Clave -----------------------------------------------------------------


@pytest.fixture
def etc(tmp_path, monkeypatch):
    monkeypatch.setattr(srv, "ETC", tmp_path / "etc")
    monkeypatch.setattr(srv, "CLAVE", tmp_path / "etc" / "salvas.key")
    return tmp_path


@pytest.mark.skipif(sys.platform == "win32", reason="programa del servidor, solo Unix")
def test_la_clave_se_crea_una_sola_vez(etc):
    assert srv.asegurar_clave("", [str(etc / "repos")]) is True
    primera = srv.CLAVE.read_text()
    assert srv.asegurar_clave("", []) is False and srv.CLAVE.read_text() == primera
    assert srv.CLAVE.stat().st_mode & 0o777 == 0o600


def test_con_salvas_y_sin_clave_no_se_genera_otra(etc):
    (etc / "repos" / "a.com").mkdir(parents=True)
    (etc / "repos" / "a.com" / "config").write_text("x")
    with pytest.raises(srv.Fallo, match="falta la clave"):
        srv.asegurar_clave("", [str(etc / "repos")])
    assert srv.asegurar_clave("ab" * 32, [str(etc / "repos")]) is False
    assert srv.CLAVE.read_text().strip() == "ab" * 32


def test_la_clave_va_al_llavero_de_macos_por_stdin(monkeypatch):
    clave, llamadas = "cd" * 32, []

    def run(cmd, **kw):
        llamadas.append((cmd, kw.get("input")))
        return subprocess.CompletedProcess(cmd, 0, clave.encode(), b"")

    monkeypatch.setattr(plataforma, "ES_MACOS", True)
    monkeypatch.setattr(plataforma, "ES_WINDOWS", False)
    monkeypatch.setattr(plataforma.shutil, "which", lambda n: "/usr/bin/security")
    monkeypatch.setattr(plataforma.subprocess, "run", run)
    assert salva._guardar_en_llavero("u@vps", clave) is True
    assert llamadas[0][0] == ["security", "-i"] and clave.encode() in llamadas[0][1]
    assert all(clave not in " ".join(cmd) for cmd, _ in llamadas)


# --- Comandos --------------------------------------------------------------


def test_parse_seleccion():
    assert salva._parse_seleccion("1,3", 3) == [0, 2]
    assert salva._parse_seleccion("2 1 2", 3) == [0, 1]
    assert salva._parse_seleccion("todos", 2) == [0, 1]
    assert salva._parse_seleccion("4", 3) is None and salva._parse_seleccion("a", 3) is None


def test_salva_aparece_en_la_ayuda():
    assert "backup" in runner.invoke(app, ["help"]).output
    salida = runner.invoke(app, ["salva", "--help"]).output
    for orden in ("schedule", "now", "list", "status", "test", "restore", "recover", "remove"):
        assert orden in salida


def test_json_sin_servidor_da_error_json():
    r = runner.invoke(app, ["salva", "lista", "--json"])
    assert r.exit_code == 1 and "usuario@IP" in json.loads(r.output)["error"]


class _SshFalso:
    """Responde a lo que `programar` pide al VPS y apunta cada orden."""

    def __init__(self):
        self.ordenes = []

    def __call__(self, vps, remoto, *, entrada=b"", ver_avisos=False):
        self.ordenes.append(remoto)
        salida = ""
        if "CANDIDATE" in remoto:
            salida = "CANDIDATE\t/var/www/a.com/htdocs\t/var/www/a.com/wp-config.php\t7.2\n"
        elif "ls -1" in remoto:
            salida = "22222\na.com\nhtml\nn8n.a.com\nwie-salvas\n"
        elif remoto.endswith("- info"):
            salida = json.dumps({"configurado": False, "sitios": {}})
        elif remoto.endswith("- volumenes"):
            salida = json.dumps({**_volumenes(), "sin_montar": [], "zona": "CST"})
        return subprocess.CompletedProcess([], 0, salida.encode(), b"")


@pytest.fixture
def vps_falso(monkeypatch):
    falso = _SshFalso()
    monkeypatch.setattr(salva._Vps, "ssh", lambda self, *a, **k: falso(self, *a, **k))
    monkeypatch.setattr(salva, "_conectar", lambda *a: None)
    monkeypatch.setattr(salva, "_close_control_master", lambda *a: None)
    return falso


def _solo_lectura(ordenes):
    return not any(p in o for o in ordenes for p in ("cat >", "configurar", "instalar-restic", " salvar"))


def test_programar_cancelado_no_cambia_nada(vps_falso):
    r = runner.invoke(app, ["salva", "programar", "u@vps"], input="1\n1\n\nn\n")
    assert r.exit_code == 2 and "no se ha cambiado nada" in r.output
    assert "n8n.a.com  no incluido" in r.output and "/mnt/data/wie-salvas" in r.output
    assert _solo_lectura(vps_falso.ordenes)


def test_programar_json_es_solo_el_plan(vps_falso):
    r = runner.invoke(app, ["salva", "programar", "u@vps", "--json"])
    plan = json.loads(r.stdout[r.stdout.index("{"):])
    assert plan["mode"] == "plan" and plan["no_wordpress"] == ["n8n.a.com"]
    assert [s["nombre"] for s in plan["sitios"]] == ["a.com"]
    assert plan["destinos"][0]["ruta"] == "/mnt/data/wie-salvas"
    assert _solo_lectura(vps_falso.ordenes)


# --- Comandos en inglés ----------------------------------------------------


ORDENES = {
    "programar": "schedule",
    "ahora": "now",
    "lista": "list",
    "estado": "status",
    "probar": "test",
    "restaurar": "restore",
    "recuperar": "recover",
    "quitar": "remove",
}


def _listados(args) -> set[str]:
    """Los nombres de la primera columna de una ayuda."""
    r = runner.invoke(app, args)
    assert r.exit_code == 0
    salida = re.sub(r"\x1b\[[0-9;]*m", "", r.output)  # en CI la ayuda lleva color
    return set(re.findall(r"^[│|] ([a-z][a-z-]*)\s", salida, re.MULTILINE))


@pytest.mark.parametrize("args", [["--help"], ["help"]])
def test_la_ayuda_muestra_backup_y_no_salva(args):
    listados = _listados(args)
    assert "backup" in listados and "salva" not in listados
    assert "wie salva" not in runner.invoke(app, args).output


def test_la_ayuda_de_backup_lista_solo_las_ordenes_en_ingles():
    assert _listados(["backup", "--help"]) == set(ORDENES.values())


@pytest.mark.parametrize("viejo, nuevo", ORDENES.items())
def test_la_orden_vieja_se_comporta_igual(vps_falso, viejo, nuevo):
    args = ["u@vps", "a.com"] if viejo in ("recuperar", "quitar") else ["u@vps"]
    antes = runner.invoke(app, ["salva", viejo, *args, "--json"])
    ordenes_antes, vps_falso.ordenes = vps_falso.ordenes, []
    ahora = runner.invoke(app, ["backup", nuevo, *args, "--json"])
    assert (ahora.exit_code, ahora.stdout) == (antes.exit_code, antes.stdout)
    assert vps_falso.ordenes == ordenes_antes
    # La clave «command» de --json no cambia con el nombre nuevo.
    assert json.loads(ahora.stdout[ahora.stdout.index("{"):])["command"] == f"salva {viejo}"


def test_salva_programar_pregunta_lo_mismo_que_backup_schedule(vps_falso):
    antes = runner.invoke(app, ["salva", "programar", "u@vps"], input="1\n1\n\nn\n")
    ordenes_antes, vps_falso.ordenes = vps_falso.ordenes, []
    ahora = runner.invoke(app, ["backup", "schedule", "u@vps"], input="1\n1\n\nn\n")
    assert (ahora.exit_code, ahora.output) == (antes.exit_code, antes.output)
    assert vps_falso.ordenes == ordenes_antes


@pytest.mark.parametrize("sitio, hora", [("--site", "--time"), ("--sitio", "--hora")])
def test_programar_acepta_las_opciones_nuevas_y_las_viejas(vps_falso, sitio, hora):
    args = ["backup", "schedule", "u@vps", sitio, "a.com", hora, "04:30"]
    r = runner.invoke(app, args, input="1\nn\n")
    assert r.exit_code == 2 and "no se ha cambiado nada" in r.output
    assert "Sitios programados: a.com" in r.output and "cada día a las 04:30" in r.output


def test_los_mensajes_nombran_el_comando_nuevo(vps_falso):
    r = runner.invoke(app, ["backup", "status", "u@vps"])
    assert r.exit_code == 1 and "`wie backup schedule`" in r.output


def test_sin_sudo_no_sigue(vps_falso, monkeypatch):
    monkeypatch.setattr(
        salva._Vps, "ssh", lambda self, *a, **k: subprocess.CompletedProcess([], 1, b"", b"")
    )
    r = runner.invoke(app, ["salva", "estado", "u@vps"])
    assert r.exit_code == 1 and "sudo" in r.output


def test_el_programa_del_servidor_no_usa_dependencias_ni_sintaxis_nueva():
    """El VPS tiene Python 3.10 y ningún paquete de wie."""
    import ast
    import sys

    texto = salva._PROGRAMA_LOCAL.read_text()
    arbol = ast.parse(texto, feature_version=(3, 10))
    modulos = {a.name.split(".")[0] for n in ast.walk(arbol) if isinstance(n, ast.Import) for a in n.names}
    modulos |= {n.module.split(".")[0] for n in ast.walk(arbol) if isinstance(n, ast.ImportFrom)}
    assert modulos <= set(sys.stdlib_module_names)


# --- Cachés al restaurar: solo las del sitio restaurado ----------------------


_PROPIAS = {"propia": "httpsGETa.com/", "www": "httpHEADwww.a.com/hola/?x=1"}
_AJENAS = {
    "mx": "httpsGETa.com.mx/",
    "otro": "httpsGETotro-a.com/",
    "sub": "httpsGETblog.a.com/",
    "comodin": "httpsGETaxcom/",
    "en_la_uri": "httpsGETb.com/?u=httpsGETa.com/",
}


class _Servidor:
    """WP-CLI y redis-cli de mentira para `vaciar_caches`."""

    def __init__(self, tmp_path, monkeypatch, *, prefijo="si", dropin="Redis Object Cache",
                 contenido="wp-content", carga=True):
        self.raiz = tmp_path / "htdocs"
        self.wp_content = self.raiz / contenido
        (self.wp_content).mkdir(parents=True)
        (self.raiz / "wp-content").mkdir(exist_ok=True)
        if dropin:
            (self.wp_content / "object-cache.php").write_text(f"<?php\n// {dropin}\n")
        self.zona = tmp_path / "nginx-cache"
        self.vhosts = tmp_path / "sites-available"
        self.vhosts.mkdir()
        self.prefijo, self.carga = prefijo, carga
        self.config = tmp_path / "wp-config.php"  # fuera de htdocs, como en WordOps
        self.config.write_text("<?php // original\n")
        self.config_falla = False
        self.ordenes, self.redis, self.borradas = [], [], []
        self.claves = []
        monkeypatch.setattr(srv, "NGINX_CACHE", self.zona)
        monkeypatch.setattr(srv, "NGINX_SITIOS", self.vhosts)
        monkeypatch.setattr(srv, "wp", self.wp)
        monkeypatch.setattr(srv, "ejecutar", self.ejecutar)

    def wp(self, sitio, *args, selectivo=False, **kw):
        salida = ""
        if args[0] == "eval":
            if not self.carga:
                return subprocess.CompletedProcess([], 255, "", "Fatal error")
            puesto = self.prefijo == "no" and "WP_REDIS_PREFIX" in self.config.read_text()
            salida = (f"\nWIE_C={self.wp_content}\n" if "WP_CONTENT_DIR" in args[1]
                      else f"WIE_P={'si' if puesto else self.prefijo}\n")
        else:
            self.ordenes.append((" ".join(args), selectivo))
            if args[:3] == ("config", "set", "WP_REDIS_PREFIX"):
                if self.config_falla:  # se queda a medias de escribir
                    self.config.write_text("<?php // a med")
                    return subprocess.CompletedProcess([], 1, "", "disco lleno")
                self.config.write_text(self.config.read_text() + f"define('{args[2]}', '{args[3]}');\n")
        return subprocess.CompletedProcess([], 0, salida, "")

    def ejecutar(self, cmd, **kw):
        assert cmd[0] == "redis-cli", cmd
        self.redis.append(cmd[1])
        salida = b""
        if cmd[1] == "ping":
            salida = b"PONG\n"
        elif cmd[1] == "--scan":
            salida = "".join(f"{c}\n" for c in self.claves).encode()
        elif cmd[1] == "unlink":
            self.borradas.append(cmd[2].decode())
            salida = b"1\n"
        return subprocess.CompletedProcess(cmd, 0, salida, b"")

    def pagina(self, nombre, clave, cuerpo="<html></html>"):
        fichero = self.zona / "a" / "bc" / nombre
        fichero.parent.mkdir(parents=True, exist_ok=True)
        # nginx antepone una cabecera binaria a la línea de la clave.
        fichero.write_bytes(
            b"\x05\x00\x00\xff\n" + f"KEY: {clave}\nHTTP/1.1 200 OK\n\n{cuerpo}\n".encode()
        )

    def vaciar(self, dominio="a.com"):
        srv.vaciar_caches({"raiz": str(self.raiz), "config": str(self.config)}, dominio)

    def vaciados(self):
        return [o for o, _ in self.ordenes if o.startswith(("cache flush", "config set"))]


def test_de_nginx_solo_se_borran_las_paginas_del_sitio(tmp_path, monkeypatch):
    s = _Servidor(tmp_path, monkeypatch)
    for nombre, clave in (_PROPIAS | _AJENAS).items():
        s.pagina(nombre, clave)
    # El contenido de otro sitio puede imitar la línea de la clave.
    s.pagina("imitada", "httpsGETb.com/", cuerpo="KEY: httpsGETa.com/")
    s.vaciar()
    assert {f.name for f in s.zona.rglob("*") if f.is_file()} == set(_AJENAS) | {"imitada"}
    assert s.redis == []


def test_de_redis_solo_se_borran_las_claves_del_sitio(tmp_path, monkeypatch):
    s = _Servidor(tmp_path, monkeypatch)
    (s.vhosts / "a.com").write_text("server {\n    include common/redis-php83.conf;\n}\n")
    s.claves = [f"nginx-cache:{c}" for c in (_PROPIAS | _AJENAS).values()]
    s.vaciar()
    assert s.borradas == [f"nginx-cache:{c}" for c in _PROPIAS.values()]
    assert "flushall" not in s.redis and "flushdb" not in s.redis


@pytest.mark.parametrize("vhost", [None, "server {\n    include common/php83.conf;\n}\n"])
def test_sin_redis_php_en_el_vhost_no_se_llama_a_redis(tmp_path, monkeypatch, vhost):
    s = _Servidor(tmp_path, monkeypatch)
    if vhost:
        (s.vhosts / "a.com").write_text(vhost)
    s.claves = ["nginx-cache:httpsGETa.com/"]
    s.vaciar()
    assert s.redis == []


@pytest.mark.parametrize("nombre", ["public_html", "a.com-2"])
def test_un_nombre_que_no_es_un_dominio_no_borra_paginas(tmp_path, monkeypatch, capsys, nombre):
    s = _Servidor(tmp_path, monkeypatch)
    s.pagina("p", f"httpsGET{nombre}/")
    s.vaciar(nombre)
    assert list(s.zona.rglob("p")) and s.redis == []
    assert "no es un dominio" in capsys.readouterr().err


@pytest.mark.parametrize("opciones, hace", [
    ({"dropin": None}, ["cache flush"]),
    ({"dropin": None, "contenido": "app"}, ["cache flush"]),
    ({"dropin": None, "carga": False}, []),
    ({"dropin": "LiteSpeed"}, []),
    ({"dropin": "LiteSpeed", "contenido": "app"}, []),
    ({"prefijo": "si"}, ["cache flush"]),
    ({"prefijo": "no"}, ["config set WP_REDIS_PREFIX a.com: --type=constant"]),
    ({"prefijo": "total"}, []),
    ({"carga": False}, []),
])
def test_la_cache_de_objetos_solo_se_vacia_si_es_seguro(tmp_path, monkeypatch, opciones, hace):
    s = _Servidor(tmp_path, monkeypatch, **opciones)
    s.vaciar()
    assert s.vaciados() == hace
    assert all(selectivo for o, selectivo in s.ordenes if o.startswith("cache flush"))
    assert ("transient delete --all", False) in s.ordenes


@pytest.mark.parametrize("opciones, motivo", [
    ({"dropin": "LiteSpeed"}, "otro plugin"),
    ({"dropin": None, "carga": False}, "wp-content"),
    ({"prefijo": "total"}, "caché de objetos"),
])
def test_si_no_se_vacia_se_dice_por_que(tmp_path, monkeypatch, capsys, opciones, motivo):
    _Servidor(tmp_path, monkeypatch, **opciones).vaciar()
    assert motivo in capsys.readouterr().err


def test_sin_redis_cli_no_se_corta_la_restauracion(tmp_path, monkeypatch, capsys):
    s = _Servidor(tmp_path, monkeypatch)
    (s.vhosts / "a.com").write_text("include common/redis-php83.conf;\n")

    def no_esta(cmd, **kw):
        raise srv.Fallo("no se encontró el programa 'redis-cli' en el servidor.")

    monkeypatch.setattr(srv, "ejecutar", no_esta)
    s.vaciar()
    assert "Redis" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "win32", reason="programa del servidor, solo Unix")
@pytest.mark.parametrize("euid, dueno, delante", [
    (0, "www-data", ["sudo", "-n", "-u", "www-data", "-H", "env", "WP_REDIS_SELECTIVE_FLUSH=1", "wp"]),
    (0, "root", ["env", "WP_REDIS_SELECTIVE_FLUSH=1", "wp"]),
    (1000, "www-data", ["env", "WP_REDIS_SELECTIVE_FLUSH=1", "wp"]),
])
def test_el_vaciado_selectivo_se_pone_despues_de_sudo(monkeypatch, euid, dueno, delante):
    ordenes = []
    monkeypatch.setenv("WIE_WP", "wp")
    monkeypatch.setattr(srv.os, "geteuid", lambda: euid)
    monkeypatch.setattr(srv, "dueno_de", lambda ruta: dueno)
    monkeypatch.setattr(srv, "ejecutar", lambda cmd, **kw: ordenes.append(cmd))
    srv.wp({"raiz": "/r"}, "cache", "flush", selectivo=True)
    srv.wp({"raiz": "/r"}, "cache", "flush")
    assert ordenes[0][: len(delante)] == delante
    assert "env" not in ordenes[1]


@pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("php") is None, reason="necesita sh y php"
)
@pytest.mark.parametrize("prefijo, hace", [
    ("  ", "config set WP_REDIS_PREFIX a.com: --type=constant"),  # el plugin lo recorta
    ("a.com:", "cache flush"),
])
def test_el_php_del_programa_recorta_el_prefijo(tmp_path, monkeypatch, prefijo, hace):
    """El PHP se ejecuta de verdad; el drop-in está fuera de wp-content."""
    carpeta = tmp_path / "app"
    carpeta.mkdir()
    (carpeta / "object-cache.php").write_text("<?php\n// Redis Object Cache\n")
    wordpress = tmp_path / "wordpress.php"
    wordpress.write_text(
        f"<?php\ndefine('WP_CONTENT_DIR', '{carpeta}');\n"
        f'define("WP_REDIS_PREFIX", "{prefijo}");\n'
        "if (getenv('WP_REDIS_SELECTIVE_FLUSH')) { define('WP_REDIS_SELECTIVE_FLUSH', true); }\n"
    )
    registro = tmp_path / "ordenes"
    wp = tmp_path / "wp"
    wp.write_text(
        "#!/bin/sh\nshift 3\n"
        f'if [ "$1" = eval ]; then exec {shlex.quote(shutil.which("php") or "php")} '
        f"-r \"require '{wordpress}';$2\"; fi\n"
        f'echo "$*" >> {shlex.quote(str(registro))}\n'
    )
    wp.chmod(0o755)
    monkeypatch.setenv("WIE_WP", str(wp))
    monkeypatch.setattr(srv, "NGINX_CACHE", tmp_path / "no")
    monkeypatch.setattr(srv, "NGINX_SITIOS", tmp_path / "no")
    config = tmp_path / "wp-config.php"
    config.write_text("<?php\n")
    srv.vaciar_caches({"raiz": str(tmp_path), "config": str(config)}, "a.com")
    assert registro.read_text().splitlines() == [hace, "transient delete --all"]


def test_recuperar_vacia_las_caches_con_el_nombre_del_sitio(tmp_path, monkeypatch):
    raiz = tmp_path / "a.com" / "htdocs"
    carpeta = raiz.parent / srv.TRABAJO
    carpeta.mkdir(parents=True)
    raiz.mkdir()
    (carpeta / "en-curso.json").write_text(json.dumps({"raiz": str(raiz)}))
    pedidos = []
    monkeypatch.setattr(
        srv, "vaciar_caches", lambda sitio, dominio, **kw: pedidos.append((dominio, kw))
    )
    srv.recuperar({"sitios": {"a.com": {"raiz": str(raiz)}}}, "a.com")
    # Al volver atrás no se escribe en wp-config.php.
    assert pedidos == [("a.com", {"poner_prefijo": False})]


def test_el_programa_del_servidor_cambia_de_version():
    assert srv.VERSION == "2"


def test_si_config_set_falla_wp_config_queda_como_estaba(tmp_path, monkeypatch, capsys):
    s = _Servidor(tmp_path, monkeypatch, prefijo="no")
    s.config_falla = True
    s.vaciar()
    assert s.config.read_text() == "<?php // original\n"
    assert "no se pudo añadir el prefijo" in capsys.readouterr().err


def _restauracion(tmp_path, monkeypatch) -> tuple["_Servidor", dict]:
    """Una salva preparada de a.com, sin prefijo de Redis, lista para `aplicar`."""
    s = _Servidor(tmp_path, monkeypatch, prefijo="no")
    carpeta = s.raiz.parent / srv.TRABAJO
    (carpeta / "htdocs" / "wp-content").mkdir(parents=True)
    (carpeta / "htdocs" / "wp-content" / "object-cache.php").write_text("Redis Object Cache")
    (carpeta / "preparada.json").write_text(
        json.dumps({"id": "abc123", "manifiesto": {"prefijo": "wp_"}})
    )
    salva_elegida = {"id": "abc123", "corto": "abc123", "fecha": _dia(0)}
    for nombre, falso in {
        "buscar_salva": lambda *a: salva_elegida,
        "salvar": lambda *a, **k: {"id": "f" * 40},
        "nombre_bd": lambda sitio: "bd",
        "config_get": lambda sitio, clave: "wp_",
        "volcar": lambda base, ruta: ruta.write_text("-- volcado"),
        "vaciar_bd": lambda base: None,
        "importar_bd": lambda base, ruta: None,
        "carga_wordpress": lambda sitio: "",
        "probar_web": lambda dominio: None,
    }.items():
        monkeypatch.setattr(srv, nombre, falso)
    config = {"destino": str(tmp_path / "salvas"),
              "sitios": {"a.com": {"raiz": str(s.raiz), "config": str(s.config)}}}
    return s, config


_CON_CHOWN = pytest.mark.skipif(sys.platform == "win32", reason="programa del servidor, solo Unix")


@_CON_CHOWN
def test_restaurar_que_falla_tras_poner_el_prefijo_deja_wp_config_como_estaba(
    tmp_path, monkeypatch, capsys
):
    s, config = _restauracion(tmp_path, monkeypatch)
    monkeypatch.setenv("WIE_FALLAR_EN", "comprobar")  # justo después de vaciar las cachés
    with pytest.raises(srv.Fallo, match="ha vuelto a como estaba"):
        srv.aplicar(config, "a.com", "abc123")
    assert s.vaciados() == ["config set WP_REDIS_PREFIX a.com: --type=constant"]  # solo al restaurar
    assert s.config.read_text() == "<?php // original\n"
    assert "Redis no tiene prefijo" in capsys.readouterr().err  # al volver atrás se dice


@_CON_CHOWN
def test_restaurar_bien_deja_el_prefijo_puesto(tmp_path, monkeypatch):
    s, config = _restauracion(tmp_path, monkeypatch)
    srv.aplicar(config, "a.com", "abc123")
    assert "define('WP_REDIS_PREFIX', 'a.com:');" in s.config.read_text()


def test_restaurar_avisa_del_prefijo_de_redis_antes_de_preguntar(vps_falso, monkeypatch):
    ordenes = []
    salvas = [{"id": "abc123", "fecha": "2026-12-23T03:00", "tipo": "diaria", "bytes": 1, "caduca": ""}]
    respuestas = {
        "lista": {"sitios": [{"sitio": "a.com", "ocupa": 1, "a_medias": False, "salvas": salvas}]},
        "preparar": {"fecha": "2026-12-23T03:00", "wordpress": "6.8", "wordpress_actual": "6.8",
                     "tablas": 12, "ficheros": 3, "prefijo": "wp_"},
        "descartar": {},
    }

    def programa(self, orden, *args, **kw):
        ordenes.append(orden)
        return respuestas[orden]

    monkeypatch.setattr(salva._Vps, "programa", programa)
    monkeypatch.setattr(salva._Vps, "exigir_instalado", lambda self, **kw: None)
    r = runner.invoke(app, ["backup", "restore", "u@vps"], input="1\nn\n")
    assert r.exit_code == 2, r.output
    aviso = ("Si el sitio usa Redis Object Cache sin prefijo propio, se añadirá "
             "WP_REDIS_PREFIX «a.com:» a wp-config.php.")
    assert r.output.index(aviso) < r.output.index("[s/n]")
    assert ordenes == ["lista", "preparar", "descartar"]


# --- Programa del VPS de otra versión ----------------------------------------


@pytest.fixture
def con_programa(monkeypatch):
    """Un VPS con esa huella instalada: devuelve lo que se le pide al programa."""

    def montar(huella: str) -> list[str]:
        ordenes = []

        def ssh(self, remoto, **kw):
            salida = f"{huella}  {salva._PROGRAMA}\n" if "sha256sum" in remoto else ""
            return subprocess.CompletedProcess([], 0, salida.encode(), b"")

        def programa(self, orden, *args, **kw):
            ordenes.append(orden)
            raise salva._SalvaError("hasta aquí")

        monkeypatch.setattr(salva._Vps, "ssh", ssh)
        monkeypatch.setattr(salva._Vps, "programa", programa)
        monkeypatch.setattr(salva, "_conectar", lambda *a: None)
        monkeypatch.setattr(salva, "_close_control_master", lambda *a: None)
        return ordenes

    return montar


# Las que acaban en `vaciar_caches` del programa remoto.
_VACIAN = [["restore", "u@vps"], ["restore", "u@vps", "a.com"], ["recover", "u@vps", "a.com"]]


@pytest.mark.parametrize("grupo", [["backup"], ["salva"]])
@pytest.mark.parametrize("args", _VACIAN)
def test_con_otra_version_no_se_restaura_ni_se_recupera(con_programa, grupo, args):
    ordenes = con_programa("0" * 64)
    args = [{"restore": "restaurar", "recover": "recuperar"}[args[0]], *args[1:]] \
        if grupo == ["salva"] else args
    r = runner.invoke(app, [*grupo, *args], input="s\n1\ns\n")
    assert r.exit_code == 1, r.output
    assert ordenes == []  # ni siquiera se mira la lista: nada se toca
    assert "otra versión" in r.output and "`wie backup schedule`" in r.output
    assert "[s/n]" not in r.output


@pytest.mark.parametrize("args", _VACIAN)
def test_con_otra_version_el_json_lo_dice(con_programa, args):
    ordenes = con_programa("0" * 64)
    r = runner.invoke(app, ["backup", *args, "--json"])
    assert r.exit_code == 1 and ordenes == []
    error = json.loads(r.stdout[r.stdout.index("{"):])["error"]
    # `schedule --json` no instala nada: hay que decirlo.
    assert "`wie backup schedule` sin `--json`" in error


@pytest.mark.parametrize("args, orden", [
    (["list", "u@vps"], "lista"),
    (["status", "u@vps"], "estado"),
    (["now", "u@vps"], "salvar"),
    (["test", "u@vps"], "lista"),
])
def test_con_otra_version_las_demas_solo_avisan(con_programa, args, orden):
    ordenes = con_programa("0" * 64)
    r = runner.invoke(app, ["backup", *args])
    assert ordenes == [orden]
    assert "otra versión" in r.output


@pytest.mark.parametrize("args, respuesta, orden", [
    (["restore", "u@vps"], "", "lista"),
    (["recover", "u@vps", "a.com"], "s\n", "recuperar"),
])
def test_con_la_misma_version_se_sigue(con_programa, args, respuesta, orden):
    ordenes = con_programa(hashlib.sha256(salva._programa_local()).hexdigest())
    r = runner.invoke(app, ["backup", *args], input=respuesta)
    assert ordenes == [orden]
    assert "otra versión" not in r.output


# --- Actualizar el programa sin el WordPress de los sitios -------------------


_CONFIGURADO = {
    "configurado": True, "destino": "/mnt/data/wie-salvas", "hora": "04:15",
    "sitios": {"a.com": {"raiz": "/var/www/a.com/htdocs", "config": "/var/www/a.com/wp-config.php",
                         "activo": True, "ultima": None, "salva_de_hoy": False}},
}


@pytest.fixture
def vps_sin_wordpress(monkeypatch):
    """Con a.com en una restauración a medias, su raíz se queda sin WordPress."""

    def montar(*encontrados: str, info: dict = _CONFIGURADO) -> list[tuple[str, bytes]]:
        ordenes = []

        def ssh(self, remoto, *, entrada=b"", ver_avisos=False):
            ordenes.append((remoto, entrada))
            salida = ""
            if "CANDIDATE" in remoto:
                salida = "".join(
                    f"CANDIDATE\t/var/www/{d}/htdocs\t/var/www/{d}/wp-config.php\t6.8\n"
                    for d in encontrados
                )
            elif remoto.endswith("- info"):
                salida = json.dumps(info)
            elif remoto.endswith("- volumenes"):
                salida = json.dumps({**_volumenes(), "sin_montar": [], "zona": "CST"})
            elif remoto.endswith(" configurar"):
                salida = json.dumps({"destino": "/mnt/data/wie-salvas", "hora": "04:15",
                                     "movidos": [], "anterior": None, "clave_nueva": False})
            elif remoto.endswith(" clave"):
                salida = json.dumps({"clave": "ab" * 32})
            elif remoto.endswith(" instalar-restic"):
                salida = "{}"
            return subprocess.CompletedProcess([], 0, salida.encode(), b"")

        monkeypatch.setattr(salva._Vps, "ssh", ssh)
        monkeypatch.setattr(salva, "_conectar", lambda *a: None)
        monkeypatch.setattr(salva, "_close_control_master", lambda *a: None)
        monkeypatch.setattr(salva, "_guardar_en_llavero", lambda *a: True)
        return ordenes

    return montar


def _programa(ordenes) -> list[str]:
    """Lo que se le pide al programa instalado, y si se ha instalado."""
    hechas = []
    for remoto, _ in ordenes:
        if "cat >" in remoto:
            hechas.append("instalar")
        elif salva._PROGRAMA in remoto and "sha256sum" not in remoto:
            hechas.append(remoto.split(salva._PROGRAMA)[1].split()[0])
    return hechas


@pytest.mark.parametrize("encontrados, args", [
    ((), []),
    ((), ["--site", "a.com"]),
    (("b.com",), ["--site", "a.com"]),
])
def test_sin_su_wordpress_se_puede_actualizar_el_programa(vps_sin_wordpress, encontrados, args):
    ordenes = vps_sin_wordpress(*encontrados)
    r = runner.invoke(app, ["backup", "schedule", "u@vps", *args], input="s\n")
    assert r.exit_code == 0, r.output
    assert _programa(ordenes) == ["instalar", "instalar-restic", "configurar", "clave"]
    [datos] = [json.loads(e) for o, e in ordenes if o.endswith(" configurar")]
    # Sin sitios: el programa conserva los que tenía, y cuáles estaban activos.
    assert datos == {"sitios": [], "destino": "/mnt/data/wie-salvas", "hora": "04:15", "mover": False}
    assert r.output.index("a.com") < r.output.index("[s/n]")
    assert "wie backup recover" in r.output


def test_actualizar_el_programa_pide_confirmacion(vps_sin_wordpress):
    ordenes = vps_sin_wordpress()
    r = runner.invoke(app, ["backup", "schedule", "u@vps"], input="\n")
    assert r.exit_code == 2 and "no se ha cambiado nada" in r.output
    assert "[s/n]" in r.output and _programa(ordenes) == []


@pytest.mark.parametrize("args, dicho", [
    (["--site", "otro.com"], "otro.com"),
    (["--dest", "/otra/carpeta"], "--dest"),
    (["--time", "25:00"], "HH:MM"),
])
def test_actualizar_el_programa_no_admite_otros_cambios(vps_sin_wordpress, args, dicho):
    ordenes = vps_sin_wordpress()
    r = runner.invoke(app, ["backup", "schedule", "u@vps", *args], input="s\n")
    assert r.exit_code == 1 and dicho in r.output
    assert _programa(ordenes) == []


def test_sin_wordpress_ni_salvas_configuradas_no_se_instala_nada(vps_sin_wordpress):
    ordenes = vps_sin_wordpress(info={"configurado": False, "sitios": {}})
    r = runner.invoke(app, ["backup", "schedule", "u@vps"], input="s\n")
    assert r.exit_code == 1 and "no encontré ningún WordPress" in r.output
    assert _programa(ordenes) == []


def test_sin_wordpress_el_json_es_solo_el_plan(vps_sin_wordpress):
    ordenes = vps_sin_wordpress()
    r = runner.invoke(app, ["backup", "schedule", "u@vps", "--json"])
    plan = json.loads(r.stdout[r.stdout.index("{"):])
    assert r.exit_code == 0 and plan["sitios"] == [] and plan["programados"] == ["a.com"]
    assert _programa(ordenes) == []


def test_con_otros_wordpress_se_dice_como_actualizar_solo_el_programa(vps_sin_wordpress):
    vps_sin_wordpress("b.com")
    r = runner.invoke(app, ["backup", "schedule", "u@vps"], input="\n")
    assert "--site a.com" in r.output


def test_un_sitio_quitado_no_se_da_por_programado(vps_sin_wordpress):
    quitado = {**_CONFIGURADO["sitios"]["a.com"], "activo": False}
    vps_sin_wordpress("b.com", info={**_CONFIGURADO, "sitios": {"a.com": quitado}})
    r = runner.invoke(app, ["backup", "schedule", "u@vps"], input="\n")
    assert "--site a.com" not in r.output


# --- Configurar con el volumen de las salvas sin montar ----------------------


def _ya_configurado(etc, monkeypatch, *, montado: bool):
    """Salvas configuradas en `disco/wie-salvas`. Devuelve el destino y lo que se toca."""
    disco = etc.resolve() / "disco"
    destino = disco / "wie-salvas"
    monkeypatch.setattr(srv, "CONFIG", etc / "etc" / "salvas.json")
    srv.escribir_json(srv.CONFIG, {
        "destino": str(destino), "montaje": str(disco) if not montado else "/", "uuid": "",
        "hora": "03:00", "sitios": {"a.com": {"raiz": str(etc / "a.com" / "htdocs"), "config": "x"}},
    })
    tocado: list[str] = []
    monkeypatch.setattr(srv, "asegurar_repo", tocado.append)
    monkeypatch.setattr(srv, "escribir_temporizador", tocado.append)
    return destino, tocado


@pytest.mark.skipif(sys.platform == "win32", reason="programa del servidor, solo Unix")
@pytest.mark.parametrize("datos", [
    {},  # actualizar solo el programa
    {"sitios": [{"nombre": "b.com", "raiz": "/var/www/b.com/htdocs", "config": "y"}]},
])
def test_configurar_sin_el_volumen_montado_no_escribe_en_otro_disco(etc, monkeypatch, datos):
    destino, tocado = _ya_configurado(etc, monkeypatch, montado=False)
    antes = srv.CONFIG.read_text()
    with pytest.raises(srv.Fallo, match="no está montado"):
        srv.configurar({**datos, "destino": str(destino)})
    assert not destino.exists() and tocado == []
    assert srv.CONFIG.read_text() == antes
    # Sin el volumen no se ven las salvas: tampoco se crea una clave nueva.
    assert not srv.CLAVE.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="programa del servidor, solo Unix")
def test_mover_sin_el_volumen_montado_no_crea_el_destino_nuevo(etc, monkeypatch):
    _, tocado = _ya_configurado(etc, monkeypatch, montado=False)
    nuevo = etc.resolve() / "nuevo"
    with pytest.raises(srv.Fallo, match="no está montado"):
        srv.configurar({"destino": str(nuevo), "mover": True})
    assert not nuevo.exists() and tocado == []


@pytest.mark.skipif(sys.platform == "win32", reason="programa del servidor, solo Unix")
def test_empezar_de_cero_en_otro_sitio_no_exige_el_volumen_viejo(etc, monkeypatch):
    _ya_configurado(etc, monkeypatch, montado=False)
    nuevo = etc.resolve() / "nuevo"
    assert srv.configurar({"destino": str(nuevo), "mover": False})["destino"] == str(nuevo)


@pytest.mark.skipif(sys.platform == "win32", reason="programa del servidor, solo Unix")
def test_configurar_en_el_mismo_destino_disponible_sigue_igual(etc, monkeypatch):
    destino, tocado = _ya_configurado(etc, monkeypatch, montado=True)
    assert srv.configurar({})["destino"] == str(destino)
    assert destino.is_dir() and str(destino / "a.com") in tocado
