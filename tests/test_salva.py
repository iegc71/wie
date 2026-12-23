import json
import re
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
