"""Copias y vuelta atrás.

Dos clases de test: con `RemotoFalso` (qué se le pide al servidor y en qué
orden) y ejecutando los scripts de verdad con `sh` dentro de `tmp_path`, con un
`wp` de mentira para las tablas. Nada se conecta a ningún sitio.
"""

import base64
import getpass
import gzip
import json
import os
import shlex
import shutil
import subprocess
import sys
from dataclasses import replace
from functools import partial
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falsos import sitio_falso  # antes que wie.undo
from test_session import _PERMISOS, _reglas as _reglas_de_abrir, _simular_ssh
import wie.importar as im
import wie.snapshot as snapshot
import wie.undo as undo
from wie.cli import app
from wie.session import Sitio, WieError

_FECHA = "20261223-210500"
_BASE = "/var/www/ejemplo.com/wie-backups"
_B = f"{_BASE}/{_FECHA}"

_ESQUEMA = "wp_options\t1048576\nwp_posts\t2097152\notro_options\t999\n"


@pytest.fixture(autouse=True)
def reloj_fijo(monkeypatch):
    monkeypatch.setattr(undo, "_ahora", lambda: _FECHA)


def _reglas(*antes, libre=10_000_000, necesita=100):
    """Un servidor que dice que sí a todo; lo de `antes` manda."""
    return [
        *antes,
        ("WIE\\talmacen", 0, "WIE\talmacen\tno\n"),
        ("information_schema", 0, _ESQUEMA),
        ("db tables", 0, "wp_options,wp_posts\n"),
        ('mkdir "$C"', 0, "WIE\tn\t1\n"),
        ("libre_kb", 0, f"WIE\tnecesita_kb\t{necesita}\nWIE\tlibre_kb\t{libre}\n"),
        ('cp -p "$F" "$B/', 0, "WIE\texistia\tsi\n"),
        ('cp -pP "./$NOMBRE" "$A/', 0, "WIE\texistia\tsi\nWIE\treal\t/etc/nginx/x.conf\n"),
        ("eval-file", 0, 'WIE_JSON {"fallos": []}\n'),
    ]


def _copia(*antes, **opciones):
    s = sitio_falso(_reglas(*antes, **opciones))
    copia = undo.Copia.crear(s, "update")
    return s, copia


def _scripts(s):
    return [script for script, _ in s.remoto.llamadas]


def _manifiestos(s):
    """Los escritos en la carpeta del sitio (los de root no llevan `estado`)."""
    todos = [json.loads(e) for script, e in s.remoto.llamadas if "manifiesto.json.tmp" in script]
    return [m for m in todos if "estado" in m]


def _indice(scripts, texto):
    return next(i for i, script in enumerate(scripts) if texto in script)


# --- Guardar (con RemotoFalso) ---------------------------------------------


def test_crear_no_pide_nada_al_servidor():
    s = sitio_falso(_reglas())
    copia = undo.Copia.crear(s, "update")
    assert _scripts(s) == [] and copia.ruta is None


@pytest.mark.parametrize("guardar, escritura", [
    (lambda c: c.carpeta("wp-content/plugins/x"), "tar -C"),
    (lambda c: c.tablas(["wp_options"]), "db export"),
    (lambda c: c.fichero("wp-config.php"), 'cp -p "$F"'),
    (lambda c: c.fichero("/etc/nginx/x.conf", root=True), "cp -pP"),
    (lambda c: c.mover("wp-content/uploads/x.php"), 'cp -pP "$F" "$B/'),
])
def test_sin_una_vez_y_media_de_espacio_no_se_escribe(guardar, escritura):
    # La tabla ocupa 1024 KB y el resto de cosas 100: con 1 KB menos de 1,5 veces no cabe.
    necesita = 1024 if escritura == "db export" else 100
    s, copia = _copia(libre=necesita * 3 // 2 - 1, necesita=necesita)
    with pytest.raises(WieError, match="espacio"):
        guardar(copia)
    for script in _scripts(s):
        assert escritura not in script and 'mkdir "$C"' not in script and "manifiesto" not in script
    assert copia.elementos == []


def test_con_una_vez_y_media_justa_si_cabe():
    s, copia = _copia(libre=150, necesita=100)
    copia.carpeta("wp-content/plugins/x")
    assert [e["tipo"] for e in copia.elementos] == ["carpeta"]


def test_medida_ilegible_no_escribe():
    s, copia = _copia(("libre_kb", 0, "WIE\tlibre_kb\t\n"))
    with pytest.raises(WieError, match="medir"):
        copia.carpeta("wp-content/plugins/x")
    assert not any("tar -C" in script for script in _scripts(s))


def test_volcado_incompleto_es_un_error_y_no_se_apunta():
    s, copia = _copia(("db export", 3, ""))
    with pytest.raises(WieError, match="copiar las tablas"):
        copia.tablas(["wp_options"])
    assert copia.elementos == [] and _manifiestos(s) == []
    script = next(x for x in _scripts(s) if "db export" in x)
    assert 'grep -q "^-- Dump completed"' in script and "exit 3" in script


def test_tablas_sin_lista_guarda_solo_las_del_prefijo():
    s, copia = _copia()
    elemento = copia.tablas(None)
    assert elemento["tablas"] == ["wp_options", "wp_posts"]
    scripts = _scripts(s)
    assert "--all-tables-with-prefix --format=csv" in scripts[_indice(scripts, "db tables")]
    volcado = scripts[_indice(scripts, "db export")]
    assert "--tables=wp_options,wp_posts " in volcado and "otro_options" not in volcado


@pytest.mark.parametrize("salida", ["", "Notice: algo raro\n", "wp_options,no vale;rm\n"])
def test_tablas_sin_una_lista_clara_no_copia(salida):
    s, copia = _copia(("db tables", 0, salida))
    with pytest.raises(WieError):
        copia.tablas(None)
    assert not any("db export" in script for script in _scripts(s))


def test_tabla_que_no_existe_no_se_copia():
    s, copia = _copia()
    with pytest.raises(WieError, match="wp_nada"):
        copia.tablas(["wp_nada"])
    assert not any("db export" in script for script in _scripts(s))


def test_manifiesto_tras_cada_elemento_y_al_terminar():
    s, copia = _copia()
    copia.carpeta("wp-content/plugins/x")
    copia.tablas(["wp_options"])
    copia.fichero("/var/www/ejemplo.com/conf/nginx/wie-limites.conf", root=True)
    copia.autoload("gorda", "on")
    copia.mover("wp-content/uploads/x.php")
    copia.terminar()
    escritos = _manifiestos(s)
    assert [len(m["elementos"]) for m in escritos] == [1, 2, 3, 4, 5, 5]
    assert [m["estado"] for m in escritos] == ["en curso"] * 5 + ["hecha"]
    assert escritos[-1] == {
        "version": 1, "comando": "update", "sitio": "ejemplo.com", "fecha": _FECHA, "estado": "hecha",
        "raiz": "/var/www/ejemplo.com/htdocs",
        "elementos": [
            {"tipo": "carpeta", "ruta": "wp-content/plugins/x", "copia": "1.tar.gz"},
            {"tipo": "tablas", "tablas": ["wp_options"], "copia": "2.sql.gz"},
            {"tipo": "fichero", "root": True, "id": 3},
            {"tipo": "autoload", "opcion": "gorda", "antes": "on"},
            {"tipo": "movido", "ruta": "wp-content/uploads/x.php", "copia": "4"},
        ],
    }
    assert copia.ruta == _B
    assert sum('mkdir "$C"' in script for script in _scripts(s)) == 1


def test_terminar_sin_elementos_no_escribe():
    s, copia = _copia()
    copia.terminar()
    assert s.remoto.llamadas == []


def test_un_numero_de_copia_no_se_repite_aunque_falle():
    respuestas = iter([(3, ""), (0, "")])
    s, copia = _copia()
    original = s.remoto.run

    def run(script, **kwargs):
        r = original(script, **kwargs)
        if "db export" in script:
            r.returncode = next(respuestas)[0]
        return r

    s.remoto.run = run
    with pytest.raises(WieError):
        copia.tablas(["wp_options"])
    assert copia.tablas(["wp_options"])["copia"] == "2.sql.gz"


def test_segunda_carpeta_en_el_mismo_segundo_lleva_sufijo():
    s, copia = _copia(('mkdir "$C"', 0, "WIE\tn\t2\n"))
    copia.carpeta("wp-content/plugins/x")
    assert copia.ruta == f"{_B}-2"


@pytest.mark.parametrize("ruta", ["/etc/passwd", "../fuera", "a/../../b", "", ".", "a//b", "a\nb"])
def test_rutas_que_se_salen_no_se_guardan(ruta):
    s, copia = _copia()
    for guardar in (copia.carpeta, copia.fichero, copia.mover):
        with pytest.raises(WieError, match="ruta"):
            guardar(ruta)
    assert s.remoto.llamadas == []


@pytest.mark.parametrize("ruta", ["relativa/x.conf", "/etc/nginx/../passwd", "/"])
def test_fichero_de_root_pide_ruta_absoluta_sin_puntos(ruta):
    s, copia = _copia()
    with pytest.raises(WieError, match="ruta"):
        copia.fichero(ruta, root=True)
    assert s.remoto.llamadas == []


def test_autoload_con_un_valor_desconocido_no_se_guarda():
    s, copia = _copia()
    with pytest.raises(WieError):
        copia.autoload("gorda", "quizá")
    assert s.remoto.llamadas == []


def test_fichero_de_root_va_al_almacen_de_root():
    s, copia = _copia()
    raiz = []
    original = s.remoto.como_root
    s.remoto.como_root = lambda script, **k: raiz.append((script, k.get("entrada"))) or original(script, **k)
    elemento = copia.fichero("/etc/nginx/con espacio.conf", root=True)
    assert elemento == {"tipo": "fichero", "root": True, "id": 1}
    almacen = f"/var/backups/wie/ejemplo.com/{_FECHA}"
    medir, crear, copiar, apuntar, confirmar = [script for script, _ in raiz]
    assert "F='/etc/nginx/con espacio.conf'\n" in medir and "F='/etc/nginx/con espacio.conf'\n" in copiar
    assert "umask 077" in crear and almacen in crear and f"A={almacen}\n" in copiar
    # root no escribe en la carpeta del sitio
    assert _B not in medir + crear + copiar + apuntar + confirmar
    assert json.loads(raiz[-2][1])["elementos"][0]["pendiente"] is True
    assert json.loads(raiz[-1][1]) == {
        "version": 1, "sitio": "ejemplo.com", "copia": _B, "raiz": "/var/www/ejemplo.com/htdocs",
        "elementos": [{"id": 1, "ruta": "/etc/nginx/con espacio.conf",
                       "real": "/etc/nginx/x.conf", "existia": True}],
    }


def test_entrando_como_root_la_copia_va_a_la_carpeta_del_dueno():
    s, copia = _copia()
    s.remoto.modo = "runuser"
    s.remoto.cfg = f"{s.remoto.root}/wp-config.php"  # dentro de la web
    s.info["home_dir"] = "/home/dueño"  # `_INFO_SCRIPT` corre como él, con su HOME
    copia.carpeta("wp-content/plugins/x")
    copia.tablas(None)
    copia.autoload("gorda", "on")
    copia.terminar()
    copia.restaurar()
    assert copia.ruta == f"/home/dueño/wie-backups/ejemplo.com/{_FECHA}"
    # El envoltorio de `runuser` lo pone `_Remoto`: aquí no se repite nada de eso.
    for script in _scripts(s):
        assert not any(x in script for x in ("runuser", "getent", "id -u", "chown")), script


def test_mover_apunta_antes_de_mover():
    s, copia = _copia()
    copia.mover("wp-content/uploads/x.php")
    scripts = _scripts(s)
    assert _indice(scripts, "manifiesto.json.tmp") < _indice(scripts, 'cp -pP "$F" "$B/1')


def test_si_no_se_puede_apuntar_no_se_mueve():
    s, copia = _copia(("manifiesto.json.tmp", 1, ""))
    with pytest.raises(WieError, match="apuntar"):
        copia.mover("wp-content/uploads/x.php")
    assert not any('cp -pP "$F"' in script or 'rm -f "$F"' in script for script in _scripts(s))
    assert copia.elementos == []


def test_si_falla_mover_el_error_dice_donde_puede_estar():
    s, copia = _copia(('cp -pP "$F" "$B/', 255, ""))
    with pytest.raises(WieError, match=f"{_B}/1"):
        copia.mover("wp-content/uploads/x.php")


# --- Volver atrás (con RemotoFalso) ----------------------------------------


def _hecha(*antes, **opciones):
    s, copia = _copia(*antes, **opciones)
    copia.carpeta("wp-content/plugins/x")
    copia.tablas(["wp_options"])
    copia.fichero("wp-config.php")
    copia.autoload("gorda", "on")
    copia.mover("wp-content/uploads/x.php")
    copia.terminar()
    s.remoto.llamadas.clear()
    return s, copia


def test_restaurar_va_del_ultimo_al_primero_y_marca_deshecha():
    s, copia = _hecha()
    vuelta = copia.restaurar()
    assert vuelta == f"{_B}/vuelta-{_FECHA}"
    scripts = _scripts(s)
    orden = [
        _indice(scripts, 'mv "$B/4" "$R/$P"'),
        _indice(scripts, "eval-file"),
        _indice(scripts, 'poner "$B/3"'),
        _indice(scripts, "db import"),
        _indice(scripts, "-xpzf"),
    ]
    assert orden == sorted(orden)
    assert copia.estado == "deshecha" and _manifiestos(s)[-1]["estado"] == "deshecha"
    assert "manifiesto" in scripts[-1]


def test_restaurar_autoload_manda_el_valor_anterior():
    s, copia = _hecha()
    copia.restaurar()
    script, entrada = next(x for x in s.remoto.llamadas if "eval-file" in x[0])
    enviado = json.loads(base64.b64decode(shlex.split(script)[3]))
    assert enviado == {"gorda": "on"} and b"update($wpdb->options" in entrada


def test_restaurar_carpeta_aparta_la_actual_sin_borrarla():
    s, copia = _copia()
    copia.carpeta("wp-content/plugins/x")
    s.remoto.llamadas.clear()
    copia.restaurar()
    script = next(x for x in _scripts(s) if "-xpzf" in x)
    assert '"$T/sustituido/$P"' in script and 'mv "$R/$P" "$S"' in script
    assert not any("rm " in x for x in _scripts(s))


def test_restaurar_tablas_sin_volcado_actual_no_importa():
    s, copia = _copia()
    copia.tablas(["wp_options"])
    s.remoto.reglas.insert(0, ("db export", 3, ""))
    s.remoto.llamadas.clear()
    with pytest.raises(WieError) as error:
        copia.restaurar()
    assert f"{_B}/vuelta-{_FECHA}" in str(error.value)
    assert not any("db import" in script for script in _scripts(s))
    assert copia.estado != "deshecha" and _manifiestos(s) == []


def test_restaurar_para_en_el_primer_fallo():
    s, copia = _hecha()
    s.remoto.reglas.insert(0, ('poner "$B/3"', 1, ""))
    with pytest.raises(WieError) as error:
        copia.restaurar()
    scripts = _scripts(s)
    assert not any("db import" in x or "-xpzf" in x for x in scripts)
    assert f"{_B}/vuelta-{_FECHA}" in str(error.value) and copia.estado == "hecha"


def test_restaurar_sin_espacio_no_toca_nada():
    s, copia = _hecha()
    s.remoto.reglas.insert(0, ("libre_kb", 0, "WIE\tnecesita_kb\t100\nWIE\tlibre_kb\t10\n"))
    with pytest.raises(WieError, match="espacio"):
        copia.restaurar()
    for script in _scripts(s):
        assert not any(t in script for t in ('mkdir "$C"', "db import", "db export", "-xpzf", 'mv "$'))


@pytest.mark.parametrize("cambio", [
    {"tipo": "carpeta", "ruta": "../../otro", "copia": "1.tar.gz"},
    {"tipo": "carpeta", "ruta": "/etc", "copia": "1.tar.gz"},
    {"tipo": "carpeta", "ruta": "wp-content", "copia": "../1.tar.gz"},
    {"tipo": "fichero", "ruta": "/etc/passwd", "copia": "3", "root": False, "existia": True},
    {"tipo": "fichero", "ruta": "/etc/passwd", "copia": "3", "root": "false", "existia": True},
    {"tipo": "fichero", "ruta": "/etc/../x", "copia": "3", "root": True, "existia": True},
    {"tipo": "fichero", "ruta": "a", "copia": "/etc/shadow", "root": False, "existia": True},
    {"tipo": "fichero", "root": True},
    {"tipo": "fichero", "root": True, "id": "1"},
    {"tipo": "fichero", "root": True, "id": 0},
    {"tipo": "fichero", "root": True, "id": True},
    {"tipo": "movido", "ruta": "/etc/passwd", "copia": "4"},
    {"tipo": "movido", "ruta": "a", "copia": "4; rm -rf /"},
    {"tipo": "tablas", "tablas": ["a b"], "copia": "2.sql.gz"},
    {"tipo": "tablas", "tablas": [], "copia": "2.sql.gz"},
    {"tipo": "autoload", "opcion": "x", "antes": "quizá"},
    {"tipo": "borrar_todo"},
    {"tipo": ["carpeta"]},
])
def test_restaurar_no_se_fia_del_manifiesto(cambio):
    s, copia = _hecha()
    copia.elementos.insert(0, cambio)
    with pytest.raises(WieError, match="manifiesto"):
        copia.restaurar()
    assert s.remoto.llamadas == []


def test_restaurar_sin_elementos_no_hace_nada():
    s, copia = _copia()
    assert copia.restaurar() is None and s.remoto.llamadas == []


def test_listar_y_borrar():
    def manifiesto(sitio="ejemplo.com", **mas):
        datos = {"version": 1, "comando": "update", "sitio": sitio, "fecha": _FECHA,
                 "raiz": "/var/www/ejemplo.com/htdocs",
                 "estado": "hecha", "elementos": [{"tipo": "autoload", "opcion": "a", "antes": "on"}]}
        return json.dumps({**datos, **mas})

    salida = "".join(f"WIE\t{nombre}\t12\t{texto}\n" for nombre, texto in [
        (_FECHA, manifiesto()),
        (f"{_FECHA}-2", manifiesto()),
        (f"{_FECHA}-10", manifiesto()),
        ("20270101-000000", manifiesto()),
        ("20270101-000001", manifiesto(sitio="otro.com")),
        ("20270101-000005", manifiesto(raiz="/var/www/ejemplo.com/htdocs/blog")),
        ("20270101-000002", "{roto"),
        ("20270101-000003", manifiesto(elementos="x")),
        ("20270101-000004", manifiesto(version=2)),
        ("../fuera", manifiesto()),
    ])
    s = sitio_falso([("manifiesto.json", 0, salida)])
    copias = undo.Copia.listar(s)
    assert [c.ruta.removeprefix(_BASE + "/") for c in copias] == [
        "20270101-000000", f"{_FECHA}-10", f"{_FECHA}-2", _FECHA,
    ]
    assert (copias[0].comando, copias[0].estado, copias[0].bytes) == ("update", "hecha", 12 * 1024)
    s.remoto.llamadas.clear()
    copias[0].borrar()
    de_root, del_sitio = _scripts(s)
    assert "A=/var/backups/wie/ejemplo.com/20270101-000000\n" in de_root
    assert f"B={_BASE}/20270101-000000\n" in del_sitio


def test_si_no_se_borra_la_parte_de_root_no_se_borra_la_otra():
    s, copia = _hecha()
    s.remoto.reglas.insert(0, ('rm -rf "$A"', 3, ""))
    with pytest.raises(WieError, match="borrar"):
        copia.borrar()
    assert not any('rm -rf "$B"' in script for script in _scripts(s))


@pytest.mark.parametrize("modulo", ["undo", "salva", "session", "sites", "snapshot"])
def test_se_puede_cargar_el_primero(modulo):
    subprocess.run([sys.executable, "-c", f"import wie.{modulo}"], check=True,
                   cwd=Path(__file__).parent.parent)


# --- Los scripts de verdad, con sh -----------------------------------------

con_sh = pytest.mark.skipif(sys.platform == "win32", reason="ejecuta los scripts con sh")

_WP_FALSO = r"""#!/bin/sh
# `wp` de mentira: la base de datos es un fichero por tabla en $BD.
BD=__BD__
shift  # --path=...
case "$1 $2" in
  "db query") for f in "$BD"/*; do printf '%s\t%s\n' "${f##*/}" 16384; done ;;
  "db tables") (cd "$BD" && ls | grep '^wp_' | tr '\n' ',' | sed 's/,$//'); echo ;;
  "db export")
    lista=${4#--tables=}
    for t in $(printf %s "$lista" | tr ',' ' '); do
      [ -f "$BD/$t" ] || { echo "Error: no existe $t" >&2; exit 1; }
      printf '%s=%s\n' "$t" "$(cat "$BD/$t")"
    done
    if [ -f "$BD/../truncado" ]; then
      printf "INSERT INTO t VALUES ('-- Dump completed'),('a"; exit 0
    fi
    if [ -f "$BD/../cortar" ]; then exit 1; fi
    echo '-- Dump completed on 2026-12-23'
    if [ -f "$BD/../codigo" ]; then exit 2; fi ;;
  "db import")
    while IFS='=' read -r t v; do
      case $t in --*) ;; *) printf %s "$v" > "$BD/$t" ;; esac
    done ;;
  *) echo "orden no prevista: $*" >&2; exit 9 ;;
esac
"""


class _Local(im._Remoto):
    """El `_Remoto` de siempre, pero con `sh` en este equipo en vez de `ssh`."""

    def _comando(self, script, como_dueno):
        if self.modo == "runuser":  # con el envoltorio de verdad
            return ["sh", "-c", super()._comando(script, como_dueno)[-1]]
        return ["sh", "-c", script]


class Sitios:
    """Un WordPress de juguete en `tmp_path`, con espacios y comillas en la ruta."""

    def __init__(self, tmp_path: Path):
        self.almacen = tmp_path / "var backups" / "wie"
        self.casa = tmp_path / "web de 'la' \"casa\" $(x)"
        self.raiz = self.casa / "htdocs"
        self.bd = tmp_path / "bd"
        self.binarios = tmp_path / "bin"
        for carpeta in (self.raiz / "wp-content/plugins/mi plugin's", self.bd, self.binarios):
            carpeta.mkdir(parents=True)
        self.plugin = self.raiz / "wp-content/plugins/mi plugin's"
        (self.plugin / "a.php").write_text("viejo")
        (self.raiz / "wp-content/uploads").mkdir()
        (self.bd / "wp_options").write_text("opciones viejas")
        self.wp = self.binario("wp", _WP_FALSO.replace("__BD__", shlex.quote(str(self.bd))))

        remoto = _Local("u@vps", [])
        remoto.root = str(self.raiz)
        remoto.cfg = str(self.casa / "wp-config.php")
        remoto.wpbin = str(self.wp)
        remoto.owner = getpass.getuser()
        remoto.me = "root"  # como_root ejecuta directo: aquí no hay sudo
        self.s = Sitio(remoto=remoto, servidor="u@vps", dominio="ejemplo.com", info={},
                       permisos={}, ip=None, wordops=True, root=True)
        self.base = self.casa / "wie-backups"

    def binario(self, nombre, texto):
        ruta = self.binarios / nombre
        ruta.write_text(texto)
        ruta.chmod(0o755)
        return ruta

    def leer_manifiesto(self, copia):
        return json.loads((Path(copia.ruta) / "manifiesto.json").read_text())


@pytest.fixture
def casa(tmp_path, monkeypatch):
    sitios = Sitios(tmp_path)
    monkeypatch.setattr(undo, "_ALMACEN", str(sitios.almacen))
    if hasattr(os, "getuid"):
        monkeypatch.setattr(undo, "_UID_ROOT", os.getuid())
    return sitios


@con_sh
def test_sh_carpeta_fichero_movido_y_tablas_ida_y_vuelta(casa):
    config = casa.casa / "nueva.conf"  # no existe: al deshacer se quita
    opciones = casa.raiz / "un fichero; $(id).txt"
    opciones.write_text("antes")
    malo = casa.raiz / "wp-content/uploads/x y'.php"
    malo.write_text("malo")

    copia = undo.Copia.crear(casa.s, "update")
    copia.carpeta("wp-content/plugins/mi plugin's")
    copia.tablas(None)
    copia.fichero(opciones.name)
    copia.fichero(str(config), root=True)
    copia.mover("wp-content/uploads/x y'.php")
    copia.terminar()

    ruta = Path(copia.ruta)
    assert ruta == casa.base / _FECHA and ruta.stat().st_mode & 0o777 == 0o700
    assert (ruta / "5").read_text() == "malo" and not malo.exists()
    assert (ruta / "5").stat().st_mode & 0o777 == 0o600 and not (ruta / "4").exists()
    assert (ruta / "2.sql.gz").stat().st_mode & 0o777 == 0o600
    assert casa.leer_manifiesto(copia)["estado"] == "hecha"

    # Lo que pasa después de la copia.
    (casa.plugin / "a.php").write_text("nuevo")
    (casa.plugin / "extra.php").write_text("extra")
    (casa.bd / "wp_options").write_text("opciones nuevas")
    opciones.write_text("después")
    config.write_text("recién puesto")

    [guardada] = undo.Copia.listar(casa.s)
    assert guardada.elementos == copia.elementos and guardada.bytes > 0
    vuelta = Path(guardada.restaurar())

    assert (casa.plugin / "a.php").read_text() == "viejo"
    assert not (casa.plugin / "extra.php").exists()
    apartado = vuelta / "sustituido/wp-content/plugins/mi plugin's"
    assert (apartado / "a.php").read_text() == "nuevo" and (apartado / "extra.php").exists()
    assert (casa.bd / "wp_options").read_text() == "opciones viejas"
    assert subprocess.run(["gzip", "-dc", str(vuelta / "2.sql.gz")], capture_output=True,
                          check=True).stdout.startswith(b"wp_options=opciones nuevas\n")
    assert opciones.read_text() == "antes" and (vuelta / "sustituido/3").read_text() == "después"
    apartado_root = casa.almacen / "ejemplo.com" / _FECHA / f"vuelta-{_FECHA}" / "sustituido/4"
    assert not config.exists() and apartado_root.read_text() == "recién puesto"
    assert not (vuelta / "sustituido/4").exists()
    assert malo.read_text() == "malo" and malo.stat().st_mode & 0o777 == 0o644
    assert casa.leer_manifiesto(guardada)["estado"] == "deshecha"

    guardada.borrar()
    assert not ruta.exists() and undo.Copia.listar(casa.s) == []
    assert list((casa.almacen / "ejemplo.com").iterdir()) == []


@con_sh
def test_sh_dos_copias_en_el_mismo_segundo_no_se_pisan(casa):
    (casa.raiz / "f").write_text("uno")
    primera = undo.Copia.crear(casa.s, "update")
    primera.fichero("f")
    (casa.raiz / "f").write_text("dos")
    segunda = undo.Copia.crear(casa.s, "update")
    segunda.fichero("f")
    assert Path(primera.ruta).name == _FECHA and Path(segunda.ruta).name == f"{_FECHA}-2"
    assert (Path(primera.ruta) / "1").read_text() == "uno"
    assert (Path(segunda.ruta) / "1").read_text() == "dos"
    # Y dos vueltas atrás en el mismo segundo, tampoco.
    (casa.raiz / "f").write_text("tres")
    uno = Path(primera.restaurar())
    dos = Path(primera.restaurar())
    assert uno != dos
    assert (uno / "sustituido/1").read_text() == "tres" and (dos / "sustituido/1").read_text() == "uno"


@con_sh
def test_sh_carpeta_apartada_dos_veces_no_se_mete_una_dentro_de_otra(casa):
    copia = undo.Copia.crear(casa.s, "update")
    copia.carpeta("wp-content/plugins/mi plugin's")
    (casa.plugin / "a.php").write_text("v2")
    copia.carpeta("wp-content/plugins/mi plugin's")
    (casa.plugin / "a.php").write_text("v3")
    vuelta = Path(copia.restaurar())
    assert (casa.plugin / "a.php").read_text() == "viejo"
    apartados = sorted(p.read_text() for p in (vuelta / "sustituido").rglob("a.php"))
    assert apartados == ["v2", "v3"]


@con_sh
def test_sh_volcado_cortado(casa):
    (casa.bd.parent / "cortar").touch()
    copia = undo.Copia.crear(casa.s, "update")
    with pytest.raises(WieError, match="incompleta"):
        copia.tablas(None)
    assert undo.Copia.listar(casa.s) == []


@con_sh
def test_sh_si_no_se_pueden_guardar_las_tablas_actuales_no_se_importa(casa):
    copia = undo.Copia.crear(casa.s, "update")
    copia.tablas(None)
    (casa.bd / "wp_options").write_text("nuevas")
    (casa.bd.parent / "cortar").touch()
    with pytest.raises(WieError, match="vuelta-"):
        copia.restaurar()
    assert (casa.bd / "wp_options").read_text() == "nuevas"


@con_sh
def test_sh_una_tabla_que_ya_no_existe_se_recupera(casa):
    (casa.bd / "wp_links").write_text("enlaces")
    copia = undo.Copia.crear(casa.s, "update")
    copia.tablas(None)
    (casa.bd / "wp_links").unlink()
    copia.restaurar()
    assert (casa.bd / "wp_links").read_text() == "enlaces"


@con_sh
def test_sh_fallo_a_medias_se_dice_donde_esta_y_se_puede_repetir(casa):
    malo = casa.raiz / "wp-content/uploads/x.php"
    malo.write_text("malo")
    copia = undo.Copia.crear(casa.s, "update")
    copia.carpeta("wp-content/plugins/mi plugin's")
    copia.mover("wp-content/uploads/x.php")
    (casa.plugin / "a.php").write_text("nuevo")
    tar = Path(copia.ruta) / "1.tar.gz"
    entero = tar.read_bytes()
    tar.write_bytes(entero[: len(entero) // 2])

    # Con la copia cortada no se toca nada: ni siquiera lo que iba antes.
    with pytest.raises(WieError, match="1.tar.gz"):
        copia.restaurar()
    assert (casa.plugin / "a.php").read_text() == "nuevo" and not malo.exists()
    assert not list(Path(copia.ruta).glob("vuelta-*"))

    # Falla a mitad: lo movido ya ha vuelto y la carpeta no.
    tar.write_bytes(entero)
    casa.binario("tar", "#!/bin/sh\nexit 2\n")
    camino = os.environ["PATH"]
    os.environ["PATH"] = f"{casa.binarios}{os.pathsep}{camino}"
    try:
        with pytest.raises(WieError, match="vuelta-") as error:
            copia.restaurar()
    finally:
        os.environ["PATH"] = camino
    assert str(Path(copia.ruta)) in str(error.value)
    assert malo.read_text() == "malo" and (casa.plugin / "a.php").read_text() == "nuevo"
    assert copia.estado == "en curso"

    # Repetir termina el trabajo sin perder nada.
    copia.restaurar()
    assert malo.read_text() == "malo" and (casa.plugin / "a.php").read_text() == "viejo"


@con_sh
def test_sh_copia_que_no_cabe_entera_no_se_apunta(casa, monkeypatch):
    casa.binario("tar", "#!/bin/sh\nexit 2\n")
    monkeypatch.setenv("PATH", f"{casa.binarios}{os.pathsep}{os.environ['PATH']}")
    copia = undo.Copia.crear(casa.s, "update")
    with pytest.raises(WieError, match=_FECHA):
        copia.carpeta("wp-content/plugins/mi plugin's")
    assert (casa.plugin / "a.php").read_text() == "viejo" and undo.Copia.listar(casa.s) == []


@con_sh
@pytest.mark.parametrize("crear, motivo", [
    (lambda casa: None, "no existe"),
    (lambda casa: (casa.raiz / "enlace").symlink_to(casa.plugin), "enlace simbólico"),
])
def test_sh_carpeta_que_no_se_puede_copiar(casa, crear, motivo):
    crear(casa)
    copia = undo.Copia.crear(casa.s, "update")
    with pytest.raises(WieError, match=motivo):
        copia.carpeta("enlace")
    assert undo.Copia.listar(casa.s) == [] and not casa.base.exists()


@con_sh
def test_sh_mover_no_cambia_los_permisos_de_lo_enlazado(casa):
    destino = casa.casa / "secreto"
    destino.write_text("s")
    destino.chmod(0o640)
    enlace = casa.raiz / "enlace.php"
    enlace.symlink_to(destino)
    copia = undo.Copia.crear(casa.s, "update")
    copia.mover("enlace.php")
    copia.restaurar()
    assert enlace.is_symlink() and destino.stat().st_mode & 0o777 == 0o640


@con_sh
def test_sh_mover_no_admite_carpetas(casa):
    copia = undo.Copia.crear(casa.s, "update")
    with pytest.raises(WieError, match="fichero"):
        copia.mover("wp-content/uploads")
    assert (casa.raiz / "wp-content/uploads").is_dir()


@con_sh
@pytest.mark.parametrize("nginx, queda", [(0, "antes"), (1, "después")])
def test_sh_nginx_rechaza_lo_restaurado_y_se_repone(casa, monkeypatch, nginx, queda):
    casa.binario("nginx", f"#!/bin/sh\nexit {nginx}\n")
    casa.binario("systemctl", f"#!/bin/sh\necho \"$*\" >> {shlex.quote(str(casa.bd.parent / 'recargas'))}\n")
    monkeypatch.setenv("PATH", f"{casa.binarios}{os.pathsep}{os.environ['PATH']}")
    conf = casa.casa / "conf/nginx/wie-limites.conf"
    conf.parent.mkdir(parents=True)
    conf.write_text("antes")
    copia = undo.Copia.crear(casa.s, "php")
    copia.fichero(str(conf), root=True)
    conf.write_text("después")
    if nginx:
        with pytest.raises(WieError, match="nginx"):
            copia.restaurar()
    else:
        copia.restaurar()
    assert conf.read_text() == queda
    assert (casa.bd.parent / "recargas").exists() is (nginx == 0)


# --- Reponer una sola carpeta (`wie update`) ---------------------------------


def _dos_carpetas(casa):
    """Una copia con dos plugins, los dos ya cambiados."""
    otro = casa.raiz / "wp-content/plugins/otro"
    otro.mkdir()
    (otro / "a.php").write_text("viejo")
    copia = undo.Copia.crear(casa.s, "update")
    primero = copia.carpeta("wp-content/plugins/mi plugin's")
    segundo = copia.carpeta("wp-content/plugins/otro")
    (casa.plugin / "a.php").write_text("nuevo")
    (casa.plugin / "extra.php").write_text("extra")
    (otro / "a.php").write_text("nuevo")
    return copia, primero, segundo, otro


@con_sh
def test_sh_reponer_una_carpeta_no_toca_las_demas(casa):
    copia, primero, _, otro = _dos_carpetas(casa)

    vuelta = Path(copia.restaurar_uno(primero))

    assert (casa.plugin / "a.php").read_text() == "viejo"
    assert not (casa.plugin / "extra.php").exists()
    assert (otro / "a.php").read_text() == "nuevo"
    apartado = vuelta / "sustituido/wp-content/plugins/mi plugin's"
    assert (apartado / "a.php").read_text() == "nuevo" and (apartado / "extra.php").exists()
    # La copia sigue viva: se puede volver atrás entera, también lo ya repuesto.
    assert copia.estado == "en curso" and casa.leer_manifiesto(copia)["estado"] == "en curso"
    copia.restaurar()
    assert (casa.plugin / "a.php").read_text() == "viejo" and (otro / "a.php").read_text() == "viejo"


@con_sh
def test_sh_reponer_una_carpeta_que_ya_no_esta(casa):
    copia, primero, _, _ = _dos_carpetas(casa)
    shutil.rmtree(casa.plugin)

    copia.restaurar_uno(primero)

    assert (casa.plugin / "a.php").read_text() == "viejo"


@con_sh
@pytest.mark.parametrize("fallo", ["copia dañada", "al extraer", "al ponerla", "sin espacio"])
def test_sh_si_no_se_puede_reponer_la_actual_se_queda(casa, monkeypatch, fallo):
    copia, primero, _, _ = _dos_carpetas(casa)
    monkeypatch.setenv("PATH", f"{casa.binarios}{os.pathsep}{os.environ['PATH']}")
    if fallo == "copia dañada":
        (Path(copia.ruta) / primero["copia"]).write_text("x")
    elif fallo == "al extraer":
        casa.binario("tar", "#!/bin/sh\nexit 2\n")
    elif fallo == "al ponerla":
        mv = shutil.which("mv")
        casa.binario("mv", f'#!/bin/sh\ncase "$1" in */nuevo/*) exit 1;; esac\nexec {mv} "$@"\n')
    else:
        casa.binario("df", "#!/bin/sh\necho x; echo 'd 1 1 0 0% /'\n")

    with pytest.raises(WieError):
        copia.restaurar_uno(primero)

    assert (casa.plugin / "a.php").read_text() == "nuevo" and (casa.plugin / "extra.php").exists()


@con_sh
@pytest.mark.parametrize("otro_disco", [False, True])
@pytest.mark.parametrize("cual", ["restaurar", "restaurar_uno"])
def test_sh_reponer_pide_lo_que_se_va_a_escribir(casa, monkeypatch, otro_disco, cual):
    (casa.plugin / "grande").write_bytes(b"x" * 1_000_000)
    copia = undo.Copia.crear(casa.s, "update")
    elemento = copia.carpeta("wp-content/plugins/mi plugin's")
    (casa.plugin / "a.php").write_text("nuevo")
    # 1700 KB libres: caben 1,5 veces lo que se extrae (1000), no eso más lo que hay.
    disco = 'case "$*" in *wie-backups*) m=/otro;; *) m=/;; esac' if otro_disco else "m=/"
    casa.binario("df", f'#!/bin/sh\n{disco}\necho x; echo "d 9 9 1700 0% $m"\n')
    monkeypatch.setenv("PATH", f"{casa.binarios}{os.pathsep}{os.environ['PATH']}")
    reponer = copia.restaurar if cual == "restaurar" else partial(copia.restaurar_uno, elemento)

    if otro_disco:  # apartar es copiar: ocupa de verdad
        with pytest.raises(WieError, match="espacio"):
            reponer()
        assert (casa.plugin / "a.php").read_text() == "nuevo"
    else:  # apartar es renombrar
        reponer()
        assert (casa.plugin / "a.php").read_text() == "viejo"


@con_sh
def test_sh_reponer_en_otro_disco_mira_que_quepa_en_el_de_la_web(casa, monkeypatch):
    (casa.plugin / "grande").write_bytes(b"x" * 1_000_000)
    copia = undo.Copia.crear(casa.s, "update")
    elemento = copia.carpeta("wp-content/plugins/mi plugin's")
    shutil.rmtree(casa.plugin)  # nada que apartar, nada que libere sitio
    casa.binario("df", '#!/bin/sh\ncase "$*" in *wie-backups*) m=/otro; l=99999;; *) m=/; l=100;; esac\n'
                 'echo x; echo "d 9 9 $l 0% $m"\n')
    monkeypatch.setenv("PATH", f"{casa.binarios}{os.pathsep}{os.environ['PATH']}")

    with pytest.raises(WieError, match="disco de la web"):
        copia.restaurar_uno(elemento)

    assert not casa.plugin.exists()


@pytest.mark.parametrize("elemento", [
    {"tipo": "carpeta", "ruta": "wp-content/plugins/otra", "copia": "9.tar.gz"},  # no es suya
    {"tipo": "tablas", "tablas": ["wp_options"], "copia": "1.sql.gz"},
])
def test_reponer_una_solo_vale_para_carpetas_de_la_copia(elemento):
    s, copia = _copia()
    copia.tablas(["wp_options"])
    copia.carpeta("wp-content/plugins/x")
    antes = len(s.remoto.llamadas)

    with pytest.raises(WieError):
        copia.restaurar_uno(elemento)

    assert len(s.remoto.llamadas) == antes


@con_sh
def test_sh_una_carpeta_con_la_copia_ilegible_no_se_apunta(casa, monkeypatch):
    casa.binario("tar", '#!/bin/sh\ncase "$*" in *-czf*) echo cortado > "$4"; exit 0;; esac\nexit 2\n')
    monkeypatch.setenv("PATH", f"{casa.binarios}{os.pathsep}{os.environ['PATH']}")
    copia = undo.Copia.crear(casa.s, "update")

    with pytest.raises(WieError, match="copiar"):
        copia.carpeta("wp-content/plugins/mi plugin's")

    assert copia.elementos == [] and undo.Copia.listar(casa.s) == []


# --- Ficheros de root: nada de lo que escribe el sitio decide qué hace root ---


def _de_root(casa, *, existe=True, s=None):
    """Una copia con un plugin y, después, un fichero de root; los dos ya cambiados."""
    conf = casa.casa / "conf" / "x.conf"
    conf.parent.mkdir(exist_ok=True)
    if existe:
        conf.write_text("antes")
    copia = undo.Copia.crear(s or casa.s, "php")
    copia.fichero(str(conf), root=True)
    copia.carpeta("wp-content/plugins/mi plugin's")
    copia.terminar()
    conf.write_text("después")
    (casa.plugin / "a.php").write_text("nuevo")
    return conf, copia, casa.almacen / "ejemplo.com" / _FECHA


def _nada_cambiado(casa, copia):
    assert (casa.plugin / "a.php").read_text() == "nuevo"
    assert not list(Path(copia.ruta).glob("vuelta-*"))
    assert not list(casa.almacen.glob("*/*/vuelta-*"))


@con_sh
def test_sh_el_almacen_de_root_es_solo_suyo(casa):
    conf, copia, almacen = _de_root(casa)
    for carpeta in (casa.almacen, almacen.parent, almacen):
        assert carpeta.stat().st_mode & 0o777 == 0o700
    assert (almacen / "manifiesto.json").stat().st_mode & 0o777 == 0o600
    assert (almacen / "1").read_text() == "antes" and not (Path(copia.ruta) / "1").exists()
    sitio = (Path(copia.ruta) / "manifiesto.json").read_text()
    assert str(conf) not in sitio and copia.elementos[0] == {"tipo": "fichero", "root": True, "id": 1}


@con_sh
def test_sh_manifiesto_del_sitio_manipulado_no_cambia_la_ruta_de_root(casa):
    conf, copia, _ = _de_root(casa)
    victima = casa.casa / "victima"
    victima.write_text("intacta")
    fichero = Path(copia.ruta) / "manifiesto.json"
    datos = json.loads(fichero.read_text())
    datos["elementos"][0].update(ruta=str(victima), copia="1", existia=False)
    fichero.write_text(json.dumps(datos))
    [leida] = undo.Copia.listar(casa.s)
    leida.restaurar()
    assert victima.read_text() == "intacta" and conf.read_text() == "antes"


@con_sh
@pytest.mark.parametrize("elementos", [
    [{"tipo": "fichero", "root": True, "id": 99}],
    [{"tipo": "fichero", "root": True, "id": 1}, {"tipo": "fichero", "root": True, "id": 1}],
])
def test_sh_un_id_de_root_que_no_cuadra_no_toca_nada(casa, elementos):
    conf, copia, _ = _de_root(casa)
    copia.elementos[0:1] = elementos
    with pytest.raises(WieError, match="root"):
        copia.restaurar()
    assert conf.read_text() == "después"
    _nada_cambiado(casa, copia)


def _falta_manifiesto(casa, almacen, monkeypatch):
    (almacen / "manifiesto.json").unlink()


def _no_es_de_root(casa, almacen, monkeypatch):
    monkeypatch.setattr(undo, "_UID_ROOT", os.getuid() + 1)


def _lo_escribe_otro(casa, almacen, monkeypatch):
    (almacen / "manifiesto.json").chmod(0o620)


def _carpeta_de_otro(casa, almacen, monkeypatch):
    almacen.parent.chmod(0o702)


def _es_un_enlace(casa, almacen, monkeypatch):
    otro = casa.casa / "falso"
    almacen.rename(otro)
    almacen.symlink_to(otro)


def _cambiar_manifiesto(almacen, **cambios):
    fichero = almacen / "manifiesto.json"
    fichero.write_text(json.dumps({**json.loads(fichero.read_text()), **cambios}))


def _de_otro_dominio(casa, almacen, monkeypatch):
    _cambiar_manifiesto(almacen, sitio="otro.com")


def _de_otra_copia(casa, almacen, monkeypatch):
    _cambiar_manifiesto(almacen, copia=str(casa.base / "20200101-000000"))


def _ruta_rara(casa, almacen, monkeypatch):
    _cambiar_manifiesto(almacen, elementos=[{"id": 1, "ruta": "x/../y", "real": "/x", "existia": True}])


def _falta_la_copia(casa, almacen, monkeypatch):
    (almacen / "1").unlink()


@con_sh
@pytest.mark.parametrize("estropear", [
    _falta_manifiesto, _no_es_de_root, _lo_escribe_otro, _carpeta_de_otro, _es_un_enlace,
    _de_otro_dominio, _de_otra_copia, _ruta_rara, _falta_la_copia,
])
def test_sh_almacen_de_root_ausente_o_ajeno_no_toca_nada(casa, monkeypatch, estropear):
    conf, copia, almacen = _de_root(casa)
    estropear(casa, almacen, monkeypatch)
    with pytest.raises(WieError):
        copia.restaurar()
    assert conf.read_text() == "después" and copia.estado == "hecha"
    _nada_cambiado(casa, copia)


@con_sh
def test_sh_carpeta_cambiada_por_un_enlace_no_desvia_a_root(casa):
    conf, copia, _ = _de_root(casa)
    ajena = casa.casa / "ajena"
    ajena.mkdir()
    (ajena / "x.conf").write_text("intacta")
    conf.parent.rename(casa.casa / "conf.real")
    conf.parent.symlink_to(ajena)
    with pytest.raises(WieError, match="ruta real"):
        copia.restaurar()
    assert (ajena / "x.conf").read_text() == "intacta"
    _nada_cambiado(casa, copia)


@con_sh
def test_sh_fichero_cambiado_por_un_enlace_no_desvia_a_root(casa):
    conf, copia, _ = _de_root(casa)
    ajeno = casa.casa / "ajeno"
    ajeno.write_text("intacto")
    conf.unlink()
    conf.symlink_to(ajeno)
    with pytest.raises(WieError, match="enlace"):
        copia.restaurar()
    assert ajeno.read_text() == "intacto"
    _nada_cambiado(casa, copia)


@con_sh
def test_sh_un_enlace_en_el_camino_que_ya_estaba_vale(casa):
    real = casa.casa / "otro disco"
    real.mkdir()
    (casa.casa / "conf").symlink_to(real)
    conf, copia, _ = _de_root(casa)
    copia.restaurar()
    assert conf.read_text() == "antes" and (casa.casa / "conf").is_symlink()


@con_sh
def test_sh_no_se_copia_como_root_un_enlace(casa):
    enlace = casa.casa / "enlace.conf"
    enlace.symlink_to(casa.bd / "wp_options")
    copia = undo.Copia.crear(casa.s, "php")
    with pytest.raises(WieError, match="enlace"):
        copia.fichero(str(enlace), root=True)
    assert copia.elementos == [] and not casa.almacen.exists()


@con_sh
def test_sh_borrar_no_quita_la_parte_de_root_de_otra_copia(casa):
    _, copia, almacen = _de_root(casa)
    _cambiar_manifiesto(almacen, copia=str(casa.base / "20200101-000000"))
    with pytest.raises(WieError, match="borrar"):
        copia.borrar()
    assert almacen.exists() and Path(copia.ruta).exists()


# --- Entrando como root: la carpeta del sitio, como su dueño ---------------


def _runuser_falso(casa, monkeypatch):
    registro = casa.bd.parent / "runuser.log"
    casa.binario(
        "runuser",
        f"#!/bin/sh\nprintf '%s %s %s\\n' \"$1\" \"$2\" \"$3\" >> {shlex.quote(str(registro))}\n"
        "shift 3\nexec \"$@\"\n",
    )
    monkeypatch.setenv("PATH", f"{casa.binarios}{os.pathsep}{os.environ['PATH']}")
    casa.s.remoto.modo, casa.s.remoto.home = "runuser", str(casa.casa)
    return registro


@con_sh
def test_sh_modo_root_usa_runuser(casa, monkeypatch):
    registro = _runuser_falso(casa, monkeypatch)
    duenos, de_root = [], []
    remoto = casa.s.remoto
    comando, como_root = remoto._comando, remoto.como_root
    remoto._comando = lambda script, dueno: duenos.append(dueno) or comando(script, dueno)
    remoto.como_root = lambda script, **k: de_root.append(script) or como_root(script, **k)

    conf, copia, _ = _de_root(casa)
    (casa.raiz / "f").write_text("antes")
    copia.fichero("f")
    copia.tablas(None)
    (casa.raiz / "f").write_text("después")
    (casa.bd / "wp_options").write_text("nuevas")
    copia.restaurar()

    assert conf.read_text() == "antes" and (casa.raiz / "f").read_text() == "antes"
    assert (casa.plugin / "a.php").read_text() == "viejo"
    assert (casa.bd / "wp_options").read_text() == "opciones viejas"
    # Solo lo de root va sin `runuser`: todo lo demás, como el dueño.
    assert duenos.count(False) == len(de_root) and True in duenos
    assert registro.read_text().splitlines() == [f"-u {getpass.getuser()} --"] * duenos.count(True)


# --- wp-config.php fuera de la raíz (WordOps) ------------------------------


def _config(casa):
    cfg = casa.casa / "wp-config.php"
    cfg.write_text("<?php // viejo")
    cfg.chmod(0o640)
    copia = undo.Copia.crear(casa.s, "cache")
    copia.fichero(str(cfg))
    copia.terminar()
    return cfg, copia


@con_sh
def test_sh_wp_config_fuera_de_la_raiz(casa):
    cfg, copia = _config(casa)
    assert (Path(copia.ruta) / "1").stat().st_mode & 0o777 == 0o600
    assert not casa.almacen.exists()  # se copia como el dueño
    cfg.write_text("<?php // nuevo")
    vuelta = Path(copia.restaurar())
    assert cfg.read_text() == "<?php // viejo" and cfg.stat().st_mode & 0o777 == 0o640
    apartado = vuelta / "sustituido/1"
    assert apartado.read_text() == "<?php // nuevo" and apartado.stat().st_mode & 0o777 == 0o600


@con_sh
def test_sh_wp_config_solo_si_es_el_de_ahora(casa):
    cfg, copia = _config(casa)
    cfg.write_text("<?php // nuevo")
    casa.s.remoto.cfg = str(casa.raiz / "wp-config.php")
    with pytest.raises(WieError, match="manifiesto"):
        copia.restaurar()
    assert cfg.read_text() == "<?php // nuevo"
    with pytest.raises(WieError, match="ruta"):
        undo.Copia.crear(casa.s, "cache").fichero(str(cfg))


@pytest.mark.parametrize("extra", [{"root": True}, {"root": True, "id": 7}])
def test_root_en_un_elemento_que_no_es_fichero_no_lleva_nada_a_root(extra):
    s, copia = _copia()
    copia.carpeta("wp-content/plugins/x")
    copia.elementos[0].update(extra)
    de_root, original = [], s.remoto.como_root
    s.remoto.como_root = lambda script, **k: de_root.append(script) or original(script, **k)
    copia.restaurar()
    assert copia.estado == "deshecha"
    # Solo mira si hay algo en el almacén, como en cualquier copia.
    [consulta] = de_root
    assert "WIE\\talmacen" in consulta and "cp " not in consulta


# --- 1. Un volcado cortado o fallido no se da por bueno --------------------

_VOLCADOS_MALOS = ["truncado", "codigo"]  # el texto dentro de un INSERT; `db export` falla


@con_sh
@pytest.mark.parametrize("fallo", _VOLCADOS_MALOS)
def test_sh_un_volcado_malo_no_se_apunta(casa, fallo):
    (casa.bd.parent / fallo).touch()
    copia = undo.Copia.crear(casa.s, "update")
    with pytest.raises(WieError, match="incompleta"):
        copia.tablas(None)
    assert copia.elementos == []


@con_sh
@pytest.mark.parametrize("fallo", _VOLCADOS_MALOS)
def test_sh_un_volcado_malo_de_las_actuales_no_importa(casa, fallo):
    copia = undo.Copia.crear(casa.s, "update")
    copia.tablas(None)
    (casa.bd / "wp_options").write_text("nuevas")
    (casa.bd.parent / fallo).touch()
    with pytest.raises(WieError, match="tablas actuales"):
        copia.restaurar()
    assert (casa.bd / "wp_options").read_text() == "nuevas"


@con_sh
def test_sh_una_copia_cortada_con_el_texto_dentro_no_se_importa(casa):
    copia = undo.Copia.crear(casa.s, "update")
    copia.tablas(None)
    (casa.bd / "wp_options").write_text("nuevas")
    cortada = b"wp_options=x\nINSERT INTO t VALUES ('-- Dump completed'),('a"
    (Path(copia.ruta) / "1.sql.gz").write_bytes(gzip.compress(cortada))
    with pytest.raises(WieError, match="incompleta"):
        copia.restaurar()
    assert (casa.bd / "wp_options").read_text() == "nuevas"


# --- 2. Dos webs del mismo dominio comparten la carpeta de copias ----------


def _dos_webs(casa):
    """La principal y otra en `blog/`: mismo dominio y misma carpeta de copias."""
    blog = casa.raiz / "blog"
    blog.mkdir()
    casa.s.remoto.cfg = str(casa.raiz / "wp-config.php")
    casa.s.info["home_dir"] = str(casa.casa)
    otra = _Local("u@vps", [])
    otra.__dict__.update(casa.s.remoto.__dict__)
    otra.root, otra.cfg = str(blog), str(blog / "wp-config.php")
    (casa.raiz / "f").write_text("principal")
    (blog / "f").write_text("blog")
    return casa.s, replace(casa.s, remoto=otra)


@con_sh
def test_sh_la_copia_de_una_web_no_vale_para_otra_del_mismo_dominio(casa):
    principal, blog = _dos_webs(casa)
    copia = undo.Copia.crear(principal, "update")
    copia.fichero("f")
    copia.terminar()
    assert [c.ruta for c in undo.Copia.listar(principal)] == [copia.ruta]
    assert undo.Copia.listar(blog) == []
    copia.s = blog
    with pytest.raises(WieError, match="otra web"):
        copia.restaurar()
    with pytest.raises(WieError, match="otra web"):
        copia.borrar()
    assert (casa.raiz / "blog/f").read_text() == "blog" and Path(copia.ruta).exists()


@con_sh
def test_sh_el_almacen_de_root_tambien_sabe_de_que_web_es(casa):
    principal, blog = _dos_webs(casa)
    conf, copia, almacen = _de_root(casa, s=principal)
    fichero = Path(copia.ruta) / "manifiesto.json"
    datos = json.loads(fichero.read_text())
    fichero.write_text(json.dumps({**datos, "raiz": blog.remoto.root}))  # manipulado
    [ajena] = undo.Copia.listar(blog)
    with pytest.raises(WieError, match="no cuadra"):
        ajena.restaurar()
    with pytest.raises(WieError, match="borrar"):
        ajena.borrar()
    assert conf.read_text() == "después" and almacen.exists() and fichero.exists()


# --- 3. Carreras en los ficheros de root -----------------------------------


def _cp_tramposo(casa, monkeypatch, trampa):
    """Un `cp` que hace antes `trampa`: lo que podría hacer un sitio hackeado entre
    la comprobación de root y la orden siguiente."""
    casa.binario("cp", f"#!/bin/sh\n{trampa}\nexec /bin/cp \"$@\"\n")
    monkeypatch.setenv("PATH", f"{casa.binarios}{os.pathsep}{os.environ['PATH']}")


def _desviar_carpeta(casa, conf):
    """(trampa que cambia la carpeta de `conf` por un enlace, el fichero de la víctima)."""
    ajena = casa.casa / "ajena"
    ajena.mkdir()
    (ajena / conf.name).write_text("intacta")
    c = shlex.quote(str(conf.parent))
    real = shlex.quote(f"{conf.parent}.real")
    enlazar = f"/bin/ln -s {shlex.quote(str(ajena))} {c}"
    return f"if [ ! -L {c} ]; then /bin/mv {c} {real} && {enlazar}; fi", ajena / conf.name


def _desviar_fichero(casa, conf, cuando):
    """(trampa que cambia `conf` por un enlace si el origen casa con `cuando`, la víctima)."""
    victima = casa.casa / "victima"
    victima.write_text("intacta")
    c = shlex.quote(str(conf))
    enlazar = f"/bin/rm -f {c}; /bin/ln -s {shlex.quote(str(victima))} {c}"
    return f'case "$2" in {cuando}) {enlazar} ;; esac', victima


def _restos(carpeta):
    return sorted(p.name for p in carpeta.iterdir())


@con_sh
def test_sh_carpeta_desviada_al_escribir_no_toca_la_otra(casa, monkeypatch):
    conf, copia, _ = _de_root(casa)
    trampa, victima = _desviar_carpeta(casa, conf)
    _cp_tramposo(casa, monkeypatch, trampa)
    copia.restaurar()
    assert victima.read_text() == "intacta"
    assert (Path(f"{conf.parent}.real") / conf.name).read_text() == "antes"


@con_sh
def test_sh_carpeta_desviada_al_borrar_no_toca_la_otra(casa, monkeypatch):
    conf, copia, almacen = _de_root(casa, existe=False)
    trampa, victima = _desviar_carpeta(casa, conf)
    _cp_tramposo(casa, monkeypatch, trampa)
    copia.restaurar()
    assert victima.read_text() == "intacta"
    assert not (Path(f"{conf.parent}.real") / conf.name).exists()
    assert (almacen / f"vuelta-{_FECHA}/sustituido/1").read_text() == "después"


@con_sh
def test_sh_carpeta_desviada_al_copiar_lee_la_de_verdad(casa, monkeypatch):
    conf = casa.casa / "conf" / "x.conf"
    conf.parent.mkdir()
    conf.write_text("antes")
    trampa, _ = _desviar_carpeta(casa, conf)
    _cp_tramposo(casa, monkeypatch, trampa)
    copia = undo.Copia.crear(casa.s, "php")
    copia.fichero(str(conf), root=True)
    assert (casa.almacen / "ejemplo.com" / _FECHA / "1").read_text() == "antes"


@con_sh
def test_sh_fichero_cambiado_al_copiar_no_se_copia(casa, monkeypatch):
    conf = casa.casa / "conf" / "x.conf"
    conf.parent.mkdir()
    conf.write_text("antes")
    trampa, _ = _desviar_fichero(casa, conf, "*x.conf")
    _cp_tramposo(casa, monkeypatch, trampa)
    copia = undo.Copia.crear(casa.s, "php")
    with pytest.raises(WieError, match="fichero normal"):
        copia.fichero(str(conf), root=True)
    assert copia.elementos == []
    assert not (casa.almacen / "ejemplo.com" / _FECHA / "1").exists()


@con_sh
def test_sh_fichero_cambiado_antes_de_apartarlo_no_se_escribe(casa, monkeypatch):
    conf, copia, _ = _de_root(casa)
    trampa, victima = _desviar_fichero(casa, conf, "*x.conf")
    _cp_tramposo(casa, monkeypatch, trampa)
    with pytest.raises(WieError, match="fichero normal"):
        copia.restaurar()
    assert victima.read_text() == "intacta" and conf.is_symlink()
    assert _restos(conf.parent) == ["x.conf"]


@con_sh
def test_sh_fichero_cambiado_antes_de_escribir_no_se_sigue(casa, monkeypatch):
    conf, copia, _ = _de_root(casa)
    trampa, victima = _desviar_fichero(casa, conf, "*/backups/wie/*/1|*var\\ backups/wie/*/1")
    _cp_tramposo(casa, monkeypatch, trampa)
    copia.restaurar()
    assert victima.read_text() == "intacta"
    assert not conf.is_symlink() and conf.read_text() == "antes"
    assert _restos(conf.parent) == ["x.conf"]


@con_sh
def test_sh_disco_lleno_no_deja_a_medias_el_fichero_activo(casa, monkeypatch):
    conf, copia, _ = _de_root(casa)
    # Todo lo que salga del almacén se escribe a medias y falla.
    _cp_tramposo(
        casa, monkeypatch,
        'case "$2" in *var\\ backups/wie/*/1) for d; do :; done; printf med > "$d"; exit 1 ;; esac',
    )
    with pytest.raises(WieError, match="vuelta-"):
        copia.restaurar()
    assert conf.read_text() == "después" and _restos(conf.parent) == ["x.conf"]


# --- 5. Observaciones ------------------------------------------------------


@con_sh
@pytest.mark.parametrize("quitar", [slice(0, 1), slice(None)])
def test_sh_un_id_de_root_que_el_sitio_calla_no_toca_nada(casa, quitar):
    conf, copia, _ = _de_root(casa)
    del copia.elementos[quitar]
    with pytest.raises(WieError, match="no cuadra"):
        copia.restaurar()
    assert conf.read_text() == "después"
    _nada_cambiado(casa, copia)


@con_sh
def test_sh_si_falla_la_copia_de_root_lo_anterior_se_puede_deshacer(casa, monkeypatch):
    copia = undo.Copia.crear(casa.s, "php")
    copia.carpeta("wp-content/plugins/mi plugin's")
    (casa.plugin / "a.php").write_text("nuevo")
    (casa.casa / "x.conf").write_text("antes")
    _cp_tramposo(casa, monkeypatch, 'for d; do :; done; case "$d" in *var\\ backups*) exit 1 ;; esac')
    with pytest.raises(WieError):
        copia.fichero(str(casa.casa / "x.conf"), root=True)
    copia.restaurar()
    assert (casa.plugin / "a.php").read_text() == "viejo"


@con_sh
def test_sh_si_no_se_puede_apuntar_en_el_sitio_queda_pendiente_en_el_almacen(casa):
    copia = undo.Copia.crear(casa.s, "php")
    copia.carpeta("wp-content/plugins/mi plugin's")
    (casa.plugin / "a.php").write_text("nuevo")
    (casa.casa / "x.conf").write_text("antes")
    estorbo = Path(copia.ruta) / "manifiesto.json.tmp"
    estorbo.mkdir()
    with pytest.raises(WieError, match="apuntar"):
        copia.fichero(str(casa.casa / "x.conf"), root=True)
    # Un error de SSH no dice que no se escribiera: la entrada no se quita.
    assert [e["pendiente"] for e in _almacenados(casa)] == [True]
    estorbo.rmdir()
    copia.restaurar()
    assert (casa.plugin / "a.php").read_text() == "viejo"


@con_sh
def test_sh_apunte_escrito_pero_con_error_deja_la_copia_util(casa, monkeypatch):
    conf = casa.casa / "x.conf"
    conf.write_text("antes")
    copia = undo.Copia.crear(casa.s, "php")
    escribir = copia._escribir_manifiesto

    def escrito_pero_con_error():
        escribir()
        raise WieError("se cortó la conexión.")

    monkeypatch.setattr(copia, "_escribir_manifiesto", escrito_pero_con_error)
    with pytest.raises(WieError, match="se cortó"):
        copia.fichero(str(conf), root=True)
    [leida] = undo.Copia.listar(casa.s)
    leida.restaurar()
    assert conf.read_text() == "antes"


@con_sh
def test_sh_mover_a_medias_no_deja_una_copia_cortada(casa, monkeypatch):
    malo = casa.raiz / "wp-content/uploads/x.php"
    malo.write_text("entero")
    _copiar_a_medias(casa, monkeypatch, "exit 1")
    copia = undo.Copia.crear(casa.s, "files")
    with pytest.raises(WieError, match="apartar"):
        copia.mover("wp-content/uploads/x.php")
    assert malo.read_text() == "entero" and not (Path(copia.ruta) / "1").exists()
    copia.restaurar()
    assert malo.read_text() == "entero"


@con_sh
def test_sh_un_fichero_vuelve_aunque_ya_no_exista_su_carpeta(casa):
    (casa.raiz / "a/b").mkdir(parents=True)
    (casa.raiz / "a/b/f").write_text("antes")
    copia = undo.Copia.crear(casa.s, "update")
    copia.fichero("a/b/f")
    shutil.rmtree(casa.raiz / "a")
    copia.restaurar()
    assert (casa.raiz / "a/b/f").read_text() == "antes"


@con_sh
def test_sh_un_wp_config_borrado_vuelve_con_sus_permisos(casa):
    cfg, copia = _config(casa)
    assert copia.elementos[0]["modo"] == "640"
    cfg.unlink()
    copia.restaurar()
    assert cfg.read_text() == "<?php // viejo" and cfg.stat().st_mode & 0o777 == 0o640


@pytest.mark.parametrize("modo", ["666", "642", "7", "88888", "rw-", 640, None, "640; id"])
def test_permisos_del_wp_config_que_no_valen(modo):
    s, copia = _copia()
    copia.ruta, cfg = _B, s.remoto.cfg
    copia.elementos = [{"tipo": "fichero", "ruta": cfg, "copia": "1", "root": False,
                        "existia": True, "modo": modo}]
    with pytest.raises(WieError, match="manifiesto"):
        copia.restaurar()
    assert s.remoto.llamadas == []


@pytest.mark.parametrize("respuesta", ["[]", '"x"', "{}", "null"])
def test_una_respuesta_rara_al_reponer_el_autoload_dice_donde_quedo_todo(respuesta):
    s, copia = _copia(("eval-file", 0, f"WIE_JSON {respuesta}\n"))
    copia.autoload("gorda", "on")
    with pytest.raises(WieError, match=f"vuelta-{_FECHA}"):
        copia.restaurar()


@con_sh
def test_sh_ampliar_una_copia_listada_no_reutiliza_numeros(casa):
    (casa.bd.parent / "cortar").touch()
    copia = undo.Copia.crear(casa.s, "update")
    with pytest.raises(WieError):
        copia.tablas(None)  # gasta el 1
    copia.carpeta("wp-content/plugins/mi plugin's")
    copia.terminar()
    primera = (Path(copia.ruta) / "2.tar.gz").read_bytes()
    with pytest.raises(WieError):
        copia.tablas(None)  # gasta el 3 y deja su fichero sin apuntar
    [leida] = undo.Copia.listar(casa.s)
    (casa.plugin / "a.php").write_text("v2")
    assert leida.carpeta("wp-content/plugins/mi plugin's")["copia"] == "4.tar.gz"
    assert (Path(copia.ruta) / "2.tar.gz").read_bytes() == primera


@con_sh
def test_sh_ampliar_una_copia_listada_con_ficheros_de_root(casa):
    conf, copia, almacen = _de_root(casa)
    [leida] = undo.Copia.listar(casa.s)
    otro = casa.casa / "conf" / "y.conf"
    otro.write_text("y antes")
    assert leida.fichero(str(otro), root=True) == {"tipo": "fichero", "root": True, "id": 3}
    otro.write_text("y después")
    leida.restaurar()
    assert (conf.read_text(), otro.read_text()) == ("antes", "y antes")


@con_sh
def test_sh_un_wp_config_escribible_por_cualquiera_no_vuelve_asi(casa):
    cfg = casa.casa / "wp-config.php"
    cfg.write_text("<?php")
    cfg.chmod(0o666)
    copia = undo.Copia.crear(casa.s, "cache")
    assert copia.fichero(str(cfg))["modo"] == "664"


# --- Cortes a mitad: la copia tiene que seguir sirviendo --------------------


def _corte(*args, **kwargs):
    raise KeyboardInterrupt


def _almacenados(casa):
    fichero = casa.almacen / "ejemplo.com" / _FECHA / "manifiesto.json"
    return json.loads(fichero.read_text())["elementos"]


@con_sh
def test_sh_un_corte_antes_de_apuntar_en_el_sitio_no_inutiliza_la_copia(casa, monkeypatch):
    conf = casa.casa / "x.conf"
    conf.write_text("antes")
    copia = undo.Copia.crear(casa.s, "php")
    copia.carpeta("wp-content/plugins/mi plugin's")
    (casa.plugin / "a.php").write_text("nuevo")
    monkeypatch.setattr(copia, "_escribir_manifiesto", _corte)
    with pytest.raises(KeyboardInterrupt):
        copia.fichero(str(conf), root=True)
    assert [e["pendiente"] for e in _almacenados(casa)] == [True]

    [leida] = undo.Copia.listar(casa.s)
    leida.restaurar()
    assert (casa.plugin / "a.php").read_text() == "viejo" and conf.read_text() == "antes"


@con_sh
def test_sh_un_corte_antes_de_confirmar_deja_la_copia_entera(casa, monkeypatch):
    conf = casa.casa / "x.conf"
    conf.write_text("antes")
    copia = undo.Copia.crear(casa.s, "php")
    escribir = copia._escribir_en_root
    veces = []
    monkeypatch.setattr(
        copia, "_escribir_en_root",
        lambda elementos: veces.append(1) or (_corte() if len(veces) == 2 else escribir(elementos)),
    )
    with pytest.raises(KeyboardInterrupt):
        copia.fichero(str(conf), root=True)
    assert [e["pendiente"] for e in _almacenados(casa)] == [True]

    conf.write_text("después")
    [leida] = undo.Copia.listar(casa.s)
    leida.restaurar()  # el sitio la menciona: vale
    assert conf.read_text() == "antes"


@con_sh
def test_sh_una_copia_de_root_terminada_queda_confirmada(casa):
    _de_root(casa)
    assert [e.get("pendiente", False) for e in _almacenados(casa)] == [False]


def _nginx_parado(casa, monkeypatch):
    casa.binario("nginx", "#!/bin/sh\nexit 0\n")
    casa.binario("systemctl", "#!/bin/sh\necho 'nginx.service is not active' >&2\nexit 1\n")
    monkeypatch.setenv("PATH", f"{casa.binarios}{os.pathsep}{os.environ['PATH']}")


@con_sh
def test_sh_con_nginx_parado_se_repone_se_avisa_y_se_sigue(casa, monkeypatch, capsys):
    _nginx_parado(casa, monkeypatch)
    conf = casa.casa / "conf/nginx/wie-limites.conf"
    conf.parent.mkdir(parents=True)
    conf.write_text("antes")
    copia = undo.Copia.crear(casa.s, "php")
    copia.carpeta("wp-content/plugins/mi plugin's")
    copia.fichero(str(conf), root=True)
    conf.write_text("después")
    (casa.plugin / "a.php").write_text("nuevo")
    copia.restaurar()
    assert conf.read_text() == "antes" and (casa.plugin / "a.php").read_text() == "viejo"
    assert copia.estado == "deshecha"
    [aviso] = copia.avisos
    assert "recargar nginx" in aviso and aviso in capsys.readouterr().err


@con_sh
@pytest.mark.parametrize("existia", [True, False])
def test_sh_un_enlace_roto_se_aparta_y_no_se_escribe_a_traves(casa, existia):
    fichero = casa.raiz / "f"
    if existia:
        fichero.write_text("antes")
    copia = undo.Copia.crear(casa.s, "files")
    copia.fichero("f")
    fichero.unlink(missing_ok=True)
    destino = casa.casa / "no existe"
    fichero.symlink_to(destino)
    vuelta = Path(copia.restaurar())
    assert not destino.exists() and not fichero.is_symlink()
    assert (fichero.read_text() == "antes") if existia else not fichero.exists()
    assert os.readlink(vuelta / "sustituido/1") == str(destino)


@con_sh
def test_sh_si_no_se_puede_escribir_el_enlace_roto_vuelve_a_su_sitio(casa, monkeypatch):
    fichero = casa.raiz / "f"
    fichero.write_text("antes")
    copia = undo.Copia.crear(casa.s, "files")
    copia.fichero("f")
    fichero.unlink()
    fichero.symlink_to(casa.casa / "no existe")
    _cp_tramposo(casa, monkeypatch, "exit 1")
    with pytest.raises(WieError, match="restaurar el fichero"):
        copia.restaurar()
    assert fichero.is_symlink()


def _copiar_a_medias(casa, monkeypatch, fin):
    """`cp` y `mv` que, al sacar x.php de la web, escriben a medias y hacen `fin`."""
    for nombre in ("cp", "mv"):
        casa.binario(
            nombre,
            '#!/bin/sh\nfor o; do case $o in -*) ;; *) break ;; esac; done\n'
            f'case "$o" in */x.php) for d; do :; done; printf en > "$d"; {fin} ;; esac\n'
            f'exec /bin/{nombre} "$@"\n',
        )
    monkeypatch.setenv("PATH", f"{casa.binarios}{os.pathsep}{os.environ['PATH']}")


@con_sh
def test_sh_mover_con_el_proceso_muerto_a_mitad_no_restaura_una_copia_cortada(casa, monkeypatch):
    malo = casa.raiz / "wp-content/uploads/x.php"
    malo.write_text("entero")
    camino = os.environ["PATH"]
    _copiar_a_medias(casa, monkeypatch, "kill -9 $PPID; exit 1")
    copia = undo.Copia.crear(casa.s, "files")
    with pytest.raises(WieError, match="apartar"):
        copia.mover("wp-content/uploads/x.php")
    monkeypatch.setenv("PATH", camino)
    assert not (Path(copia.ruta) / "1").exists()
    [leida] = undo.Copia.listar(casa.s)
    leida.restaurar()
    assert malo.read_text() == "entero"


# --- El comando `wie undo` --------------------------------------------------

_RAIZ = "/var/www/ejemplo.com/htdocs"
_ALMACEN_DE = f"/var/backups/wie/ejemplo.com/{_FECHA}"
_PLUGIN = {"tipo": "carpeta", "ruta": "wp-content/plugins/x", "copia": "1.tar.gz"}
_TABLAS = {"tipo": "tablas", "tablas": ["wp_options", "wp_posts"], "copia": "2.sql.gz"}
_DE_ROOT = {"tipo": "fichero", "root": True, "id": 3}
_ESCRITURAS = (
    "mkdir", "rm ", "mv ", "cp ", "cat ", "tar ", "chmod", "db export", "db import",
    "cache flush", "config set", "eval-file", "systemctl", "FOTO",
)


# Lo que contesta el sitio a las demás capas de `cache.vaciar`.
_PURGA = "SELECTIVE_FLUSH=1\nwpx eval-file"
_VACIADO = (
    (_PURGA, 0, 'WIE_JSON {"hecho": [], "fallos": {}}\n'),
    ("grep -alE", 0, "WIE\tnginx\tno\nWIE\tpaginas_redis\tno\n"),
    ("et-cache", 0, "WIE\tdivi\tno\n"),
)


def _manifiesto(*elementos, estado="hecha", comando="update"):
    return {"version": 1, "comando": comando, "sitio": "ejemplo.com", "fecha": _FECHA,
            "raiz": _RAIZ, "estado": estado, "elementos": list(elementos)}


def _almacen_con(*entradas):
    datos = {"version": 1, "sitio": "ejemplo.com", "copia": _B, "raiz": _RAIZ,
             "elementos": list(entradas)}
    return ("WIE\\talmacen", 0, f"WIE\talmacen\tsi\nWIE\tmanifiesto\t{json.dumps(datos)}\n")


_NGINX = {"id": 3, "ruta": "/etc/nginx/x.conf", "real": "/etc/nginx/x.conf", "existia": True}


def _foto(codigo="200", carga=""):
    pagina = snapshot.Pagina("https://ejemplo.com/", codigo, 5000, False, "", "local")
    return snapshot.Foto([pagina], carga, pagina.url if codigo == "200" else "")


def _web(monkeypatch, *manifiestos, reglas=(), permisos=_PERMISOS, antes=None, despues=None,
         ahora=None):
    """Un VPS falso con esas copias. La foto de la web se apunta como «FOTO».

    `ahora` es la que se toma de cero después de restaurar; si falta, `despues`.
    """
    salida = "".join(
        f"WIE\t{_FECHA if not i else f'20261201-00000{i}'}\t12\t{json.dumps(m)}\n"
        for i, m in enumerate(manifiestos)
    )
    remoto, _ = _simular_ssh(monkeypatch, [
        *reglas,
        *_reglas_de_abrir(permisos=permisos),
        ('m="$d/manifiesto.json"', 0, salida),
        *_VACIADO,
        *_reglas(("WIE\\tobjetos", 0, "WIE\tobjetos\tvaciada\n")),
    ])
    de_cero = []

    def tomar(s, urls=None):
        if urls is None:
            de_cero.append(True)
            foto = antes if len(de_cero) == 1 else despues if ahora is None else ahora
            s.remoto.run("echo FOTO antes" if len(de_cero) == 1 else "echo FOTO ahora")
        else:
            foto = despues
            s.remoto.run(f"echo FOTO despues {' '.join(urls)}")
        if isinstance(foto, BaseException):
            raise foto
        return foto or _foto()

    monkeypatch.setattr(snapshot, "tomar", tomar)
    return remoto


def _undo(*args, entrada=""):
    return CliRunner().invoke(app, ["undo", "u@vps", "ejemplo.com", *args], input=entrada)


def _tras_listar(remoto):
    scripts = [script for script, _ in remoto.llamadas]
    return scripts[_indice(scripts, 'm="$d/manifiesto.json"') + 1:]


def _no_escribe(remoto):
    for script in _tras_listar(remoto):
        assert not [orden for orden in _ESCRITURAS if orden in script], script


def _historial():
    ruta = Path.home() / ".wie" / "history.jsonl"
    return [json.loads(l) for l in ruta.read_text().splitlines()] if ruta.exists() else []


# Criterio 1


def test_undo_con_tablas_avisa_de_lo_que_se_perdera_antes_de_preguntar(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN, _TABLAS))
    r = _undo(entrada="1\nn\n")
    aviso = (
        "Se perderá lo que se haya escrito en esas tablas desde el 23-12 a las 21:05: pedidos, "
        f"comentarios y ajustes. Queda guardado en `{_B}/vuelta-…`, pero `wie` no lo repone solo."
    )
    assert aviso in r.output
    assert r.output.index(aviso) < r.output.index("[s/n]")
    resumen = r.output[r.output.index("Sitio: "):r.output.index("[s/n]")]
    for dato in ("ejemplo.com", _RAIZ, "23-12-2026 21:05", "wie update", "wp-content/plugins/x",
                 "wp_options, wp_posts", "WP_REDIS_PREFIX", "ejemplo.com:"):
        assert dato in resumen
    _no_escribe(remoto)


def test_undo_sin_tablas_no_habla_de_perder_datos_ni_de_redis(monkeypatch):
    _web(monkeypatch, _manifiesto(_PLUGIN))
    r = _undo(entrada="1\nn\n")
    assert "Se perderá" not in r.output and "WP_REDIS_PREFIX" not in r.output


# Criterio 2


def test_undo_si_se_contesta_n_no_se_escribe_nada(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN, _TABLAS))
    r = _undo(entrada="1\nn\n")
    assert r.exit_code == 2 and "no se ha cambiado nada" in r.output
    _no_escribe(remoto)
    assert _historial() == []


@pytest.mark.parametrize("entrada", ["\n", ""])
def test_undo_sin_elegir_ninguna_se_cancela(monkeypatch, entrada):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN))
    r = _undo(entrada=entrada)
    assert r.exit_code == 2 and "[s/n]" not in r.output
    _no_escribe(remoto)


def test_undo_un_numero_que_no_vale_vuelve_a_preguntar(monkeypatch):
    _web(monkeypatch, _manifiesto(_PLUGIN))
    r = _undo(entrada="0\n2\nx\n1\nn\n")
    assert r.exit_code == 2 and r.output.count("Número de la copia") == 4 and "[s/n]" in r.output


def test_undo_json_solo_lista(monkeypatch):
    remoto = _web(
        monkeypatch,
        _manifiesto(_PLUGIN, _DE_ROOT),
        _manifiesto(_TABLAS, estado="deshecha"),
        reglas=[_almacen_con(_NGINX)],
    )
    r = _undo("--json", entrada="1\ns\n")
    assert r.exit_code == 0, r.output
    datos = json.loads(r.stdout)
    assert (datos["command"], datos["sitio"]) == ("undo", "ejemplo.com")
    primera = datos["copias"][0]
    assert primera == {
        "numero": 1, "fecha": _FECHA, "comando": "update", "estado": "hecha", "carpeta": _B,
        "bytes": 12 * 1024, "error": None,
        "elementos": [
            {"tipo": "carpeta", "ruta": "wp-content/plugins/x"},
            {"tipo": "fichero", "ruta": "/etc/nginx/x.conf", "existia": True, "root": True},
        ],
    }
    assert "[s/n]" not in r.output and "Número" not in r.output
    _no_escribe(remoto)


def test_undo_json_con_delete_es_un_error_sin_conectar(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN))
    r = _undo("--delete", "--json")
    assert r.exit_code == 1 and remoto.llamadas == []
    datos = json.loads(r.stdout)
    assert datos["command"] == "undo" and "--delete" in datos["error"]


# Criterio 3


@pytest.mark.parametrize("argumentos", [(), ("--json",), ("--delete",)])
def test_undo_sin_copias_lo_dice_y_sale_con_2(monkeypatch, argumentos):
    remoto = _web(monkeypatch)
    r = _undo(*argumentos)
    assert r.exit_code == 2, r.output
    if "--json" in argumentos:
        assert json.loads(r.stdout) == {"command": "undo", "sitio": "ejemplo.com", "copias": []}
    else:
        assert "No hay copias" in r.output and "Número" not in r.output
    _no_escribe(remoto)


def test_undo_lista_las_copias(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    _web(monkeypatch, _manifiesto(_PLUGIN, _DE_ROOT), reglas=[_almacen_con(_NGINX)])
    r = _undo(entrada="\n")
    for dato in ("23-12-2026 21:05", "update", "«wp-content/plugins/x»", "«/etc/nginx/x.conf»",
                 "12.0 KB", "hecha"):
        assert dato in r.output


def test_undo_lo_que_viene_del_servidor_se_limpia(monkeypatch):
    sucio = {"tipo": "carpeta", "ruta": "wp-content/\x1b[31m[bold]x", "copia": "1.tar.gz"}
    _web(monkeypatch, _manifiesto(sucio, comando="\x1b]0;t\x07upd[/]"))
    r = _undo(entrada="1\nn\n")
    assert r.exit_code == 2 and "\x1b" not in r.output
    assert "wp-content/[bold]x" in r.output and "upd[/]" in r.output
    assert "\\u001b" not in _undo("--json").stdout


# Restaurar


def test_undo_restaura_toma_las_fotos_vacia_y_apunta(monkeypatch):
    remoto = _web(
        monkeypatch, _manifiesto(_PLUGIN, _TABLAS),
        reglas=[("WIE\\tobjetos", 0, "WIE\tobjetos\tprefijo_nuevo\n")],
    )
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 0, r.output
    scripts = _tras_listar(remoto)
    orden = [
        _indice(scripts, "FOTO antes"),
        _indice(scripts, "db import"),
        _indice(scripts, "-xpzf"),
        _indice(scripts, "WIE\\tobjetos"),
        _indice(scripts, "FOTO despues https://ejemplo.com/"),
    ]
    assert orden == sorted(orden)
    assert "PONER=yes\n" in scripts[orden[3]] and "D=ejemplo.com\n" in scripts[orden[3]]
    assert f"{_B}/vuelta-{_FECHA}" in r.output
    assert "Redis: añadido el prefijo ejemplo.com:" in r.output
    [apunte] = _historial()
    assert (apunte["sitio"], apunte["comando"]) == ("ejemplo.com", "undo")
    assert _FECHA in apunte["resumen"] and "plugins/x" not in apunte["resumen"]


def test_undo_sin_tablas_vacia_sin_poner_prefijo(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN))
    assert _undo(entrada="1\ns\n").exit_code == 0
    [vaciado] = [x for x in _tras_listar(remoto) if "WIE\\tobjetos" in x]
    assert "PONER=no\n" in vaciado


@pytest.mark.parametrize("estado, frase", [
    ("ajena", "desde ese plugin"),
    ("sin_prefijo", "Redis no tiene prefijo"),
    ("fallo", "No he podido vaciar la caché de objetos"),
])
def test_undo_si_la_cache_de_objetos_no_se_vacia_se_dice(monkeypatch, estado, frase):
    _web(monkeypatch, _manifiesto(_PLUGIN),
         reglas=[("WIE\\tobjetos", 0, f"WIE\tobjetos\t{estado}\n")])
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2 and frase in r.output


def test_undo_vacia_todas_las_capas_solo_de_este_sitio(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN), reglas=[
        ("grep -alE", 0, "WIE\tnginx\t4\nWIE\tpaginas_redis\tno\n"),
    ])
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 0, r.output
    hechas = _tras_listar(remoto)
    for parte in ("transient delete --all", "et-cache", "grep -alE"):
        assert any(parte in x for x in hechas), parte
    assert any(b"$probar" in (entrada or b"") for _, entrada in remoto.llamadas)
    assert not any("wo clean" in x or "flushall" in x for x in hechas)
    assert "nginx: 4 páginas" in r.output


def test_undo_con_tablas_purga_los_plugins_despues_de_poner_el_prefijo(monkeypatch):
    """Sin prefijo no se purgan; una vez puesto, ya no tocan otros sitios."""
    purgas = iter([
        'WIE_JSON {"redis_compartido": true}\n',
        'WIE_JSON {"hecho": ["wp-rocket"], "fallos": {}}\n',
    ])
    _web(monkeypatch, _manifiesto(_TABLAS), reglas=[
        ("WIE\\tobjetos", 0, "WIE\tobjetos\tprefijo_nuevo\n"),
        (_PURGA, 0, lambda: next(purgas)),
    ])
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 0, r.output
    assert "WP Rocket" in r.output and "No he vaciado las cachés de plugins" not in r.output


def test_undo_lo_que_empeora_se_dice_y_sale_con_2(monkeypatch):
    mal = snapshot.Foto(
        [snapshot.Pagina("https://ejemplo.com/", "500", 10, False, "", "local")], ""
    )
    _web(monkeypatch, _manifiesto(_PLUGIN), despues=mal)
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2 and "/ responde 500 (antes 200)" in r.output
    assert f"{_B}/vuelta-{_FECHA}" in r.output
    assert r.output.count("[s/n]") == 1  # no se ofrece deshacer el deshacer


@pytest.mark.parametrize("fallo", ["antes", "despues"])
def test_undo_una_foto_que_falla_no_impide_deshacer(monkeypatch, fallo):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN), **{fallo: WieError("se cortó.")})
    r = _undo(entrada="1\ns\n")
    assert any("-xpzf" in x for x in _tras_listar(remoto))
    assert "se cortó." in r.output and "Restaurada" in r.output
    assert len(_historial()) == 1
    assert r.exit_code == 2 and "La web no ha empeorado" not in r.output


def test_undo_con_la_portada_bien_sale_con_0(monkeypatch):
    _web(monkeypatch, _manifiesto(_PLUGIN))
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 0 and "La web no ha empeorado" in r.output


@pytest.mark.parametrize("foto, dicho", [
    (("500",), "/ responde 500"),
    ((), "no se han podido mirar"),  # sin curl
])
def test_undo_si_la_web_sigue_mal_no_lo_da_por_bueno(monkeypatch, foto, dicho):
    mal = _foto(*foto) if foto else snapshot.Foto([], "")
    _web(monkeypatch, _manifiesto(_PLUGIN), antes=mal, despues=mal)
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2 and dicho in r.output
    assert "La web no ha empeorado" not in r.output


@pytest.mark.parametrize("carga, codigo", [("", 0), ("código 255: Fatal error", 2)])
def test_undo_con_la_web_ya_caida_se_sigue(monkeypatch, carga, codigo):
    _web(monkeypatch, _manifiesto(_PLUGIN), antes=_foto("500", carga="código 255: Fatal error"),
         despues=_foto(carga=carga))
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == codigo, r.output
    assert "ya no cargaba antes" in r.output and "Restaurada" in r.output
    assert ("sigue sin cargar" in r.output) is bool(carga)


def test_undo_una_copia_sin_terminar_se_restaura_con_aviso(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN, estado="en curso"))
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 0, r.output
    assert "no terminó" in r.output and r.output.index("no terminó") < r.output.index("[s/n]")
    assert any("-xpzf" in x for x in _tras_listar(remoto))


def test_undo_una_copia_deshecha_no_se_restaura(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN, _DE_ROOT, estado="deshecha"),
                  reglas=[_almacen_con(_NGINX)])
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2 and "[s/n]" not in r.output
    assert "ya se restauró" in r.output
    assert f"{_B}/vuelta-" in r.output and f"{_ALMACEN_DE}/vuelta-" in r.output
    _no_escribe(remoto)


def test_undo_si_no_se_lee_la_parte_de_root_no_se_restaura(monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN, _DE_ROOT), reglas=[("WIE\\talmacen", 1, "")])
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 1 and "[s/n]" not in r.output
    assert "no se puede leer" in r.output and "copia de root" in r.output
    _no_escribe(remoto)
    datos = json.loads(_undo("--json").stdout)
    assert datos["copias"][0]["elementos"] == [] and "copia de root" in datos["copias"][0]["error"]


def test_undo_los_ficheros_de_root_salen_del_almacen(monkeypatch):
    _web(monkeypatch, _manifiesto(_DE_ROOT), reglas=[_almacen_con(_NGINX)])
    r = _undo(entrada="1\nn\n")
    resumen = r.output[r.output.index("Sitio: "):r.output.index("[s/n]")]
    assert "/etc/nginx/x.conf" in resumen and f"{_ALMACEN_DE}/vuelta-…" in resumen
    assert "recargará nginx" in resumen


def test_undo_si_nginx_no_se_recarga_sale_con_2(monkeypatch):
    _web(monkeypatch, _manifiesto(_DE_ROOT), reglas=[
        _almacen_con(_NGINX), ("systemctl reload nginx", 0, "WIE\trecargar\tsi\n"),
    ])
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2 and "Restaurada" in r.output and "recargar nginx" in r.output


@pytest.mark.parametrize("fallo", [1, KeyboardInterrupt])
def test_undo_a_medias_sale_con_1_y_dice_donde_esta_todo(monkeypatch, fallo):
    def cortar():
        raise KeyboardInterrupt

    regla = ("-xpzf", 1, "") if fallo == 1 else ("-xpzf", 0, cortar)
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN, _TABLAS), reglas=[regla])
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 1, r.output
    assert f"{_B}/vuelta-{_FECHA}" in r.output and f"la copia, en {_B}" in r.output
    assert _historial() == []
    if fallo is KeyboardInterrupt:
        assert "puede seguir en el servidor" in r.output and "espera" in r.output


@pytest.mark.parametrize("estado, dicho", [("vaciada", ""), ("fallo", "No he podido vaciar")])
def test_undo_a_medias_con_las_tablas_ya_importadas_vacia_la_cache(monkeypatch, estado, dicho):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN, _TABLAS), reglas=[
        ("-xpzf", 1, ""), ("WIE\\tobjetos", 0, f"WIE\tobjetos\t{estado}\n"),
    ])
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 1 and dicho in r.output
    [vaciado] = [x for x in _tras_listar(remoto) if "WIE\\tobjetos" in x]
    assert "PONER=yes\n" in vaciado


def test_undo_si_importar_las_tablas_falla_tambien_vacia_la_cache(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_TABLAS), reglas=[("db import", 1, "")])
    assert _undo(entrada="1\ns\n").exit_code == 1  # puede haber importado una parte
    assert any("WIE\\tobjetos" in x for x in _tras_listar(remoto))


def test_undo_a_medias_sin_haber_tocado_las_tablas_no_vacia_nada(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN, _TABLAS), reglas=[("db export", 3, "")])
    assert _undo(entrada="1\ns\n").exit_code == 1
    assert not any("WIE\\tobjetos" in x for x in _tras_listar(remoto))


def test_undo_ctrl_c_en_la_foto_de_antes_la_salta_y_restaura(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN), antes=KeyboardInterrupt())
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2, r.output  # restaurada, pero sin con qué comparar
    assert "la salto y sigo" in r.output and "Restaurada" in r.output
    assert any("-xpzf" in x for x in _tras_listar(remoto))


def test_undo_un_segundo_ctrl_c_antes_de_restaurar_cancela(monkeypatch):
    def cortar():
        raise KeyboardInterrupt

    remoto = _web(monkeypatch, _manifiesto(_PLUGIN), antes=KeyboardInterrupt(),
                  reglas=[('gzip -t "$B/$K"', 0, cortar)])
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2 and "no se ha restaurado nada" in r.output
    assert "la salto y sigo" in r.output
    hechas = _tras_listar(remoto)
    assert not any(o in x for x in hechas for o in ("-xpzf", "mkdir", "db import", "db export"))


def _ordenes_ssh(monkeypatch, remoto):
    """El `_Remoto` de siempre sobre las reglas del falso: (envoltorio, script) de cada orden."""
    ordenes, falso = [], remoto.run

    def ssh(comando, **kw):
        orden = shlex.split(comando[-1])
        r = falso(orden[-1], entrada=kw["input"])
        ordenes.append((orden[:-1], orden[-1]))
        return subprocess.CompletedProcess(comando, r.returncode, r.stdout.encode(), b"")

    monkeypatch.setattr(im.subprocess, "run", ssh)
    remoto.run = partial(im._Remoto.run, remoto)
    return ordenes


_COMO_ROOT = _PERMISOS.replace("WIE\tme\tdeploy", "WIE\tme\troot").replace(
    "WIE\tsudo_owner\tyes", "WIE\tsudo_owner\tno"
)


def test_undo_entrando_como_root_todo_lo_del_sitio_va_como_su_dueno(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN, _TABLAS), permisos=_COMO_ROOT)
    ordenes = _ordenes_ssh(monkeypatch, remoto)
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 0, r.output
    assert remoto.modo == "runuser"
    del_sitio = [(envoltorio, x) for envoltorio, x in ordenes if "WPBIN=" in x]
    for envoltorio, script in del_sitio:
        assert envoltorio == ["runuser", "-u", "www-data", "--", "sh", "-c"], script
        assert "cd /\n" in script and "--allow-root" not in script
    hechas = "".join(x for _, x in del_sitio)
    for parte in ("db import", "-xpzf", "FOTO antes", "FOTO despues", "WIE\\tobjetos",
                  "is-installed --network"):
        assert parte in hechas
    for envoltorio, script in ordenes:
        if "WPBIN=" not in script:
            assert envoltorio == ["sh", "-c"] and "wpx" not in script


def test_undo_con_un_sitio_de_root_no_lista_ni_toca_nada(monkeypatch):
    remoto = _web(
        monkeypatch, _manifiesto(_PLUGIN), permisos=_COMO_ROOT,
        reglas=[("id -u -- ", 0, "WIE\tuid\t0\nWIE\thome\t/root\nWIE\trunuser\tyes\n")],
    )
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 1 and "uid 0" in r.output
    assert not any('m="$d/manifiesto.json"' in x or "wpx " in x for x, _ in remoto.llamadas)


# Sin foto de antes, o con la portada sin verse


@pytest.mark.parametrize("antes", [WieError("se cortó."), KeyboardInterrupt()])
@pytest.mark.parametrize("codigo, dicho", [
    ("200", "no sé si algo ha empeorado"),
    ("500", "La web no se ve bien: / responde 500"),
])
def test_undo_sin_foto_de_antes_mira_igualmente_como_responde(monkeypatch, antes, codigo, dicho):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN), antes=antes, ahora=_foto(codigo))
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2, r.output
    assert dicho in r.output and "La web no ha empeorado" not in r.output
    # Avisa antes de empezar a mirar, que puede tardar.
    assert r.output.index("Restaurada") < r.output.index("Miro cómo responde") < r.output.index(dicho)
    scripts = _tras_listar(remoto)
    assert _indice(scripts, "-xpzf") < _indice(scripts, "FOTO ahora")
    # Solo la petición que calienta la portada al vaciar: no hay con qué comparar.
    assert len([x for x in scripts if "FOTO despues" in x]) == 1
    assert _indice(scripts, "FOTO despues") < _indice(scripts, "FOTO ahora")


@pytest.mark.parametrize("ahora, dicho", [
    (WieError("se cortó otra vez."), "se cortó otra vez."),
    (snapshot.Foto([], ""), "no se han podido mirar"),
    (_foto(carga="código 255: Fatal error"), "WordPress no carga: código 255"),
])
def test_undo_sin_foto_de_antes_dice_lo_que_no_va(monkeypatch, ahora, dicho):
    _web(monkeypatch, _manifiesto(_PLUGIN), antes=WieError("se cortó."), ahora=ahora)
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2 and dicho in r.output and "Restaurada" in r.output
    assert "La web responde" not in r.output


@pytest.mark.parametrize("antes", [WieError("se cortó."), _foto("500")])
def test_undo_no_da_por_buena_una_portada_que_solo_contesta_por_dns(monkeypatch, antes):
    pagina = snapshot.Pagina("https://ejemplo.com/", "200", 5000, False, "", "dns")
    _web(monkeypatch, _manifiesto(_PLUGIN), antes=antes,
         ahora=snapshot.Foto([pagina], "", pagina.url))
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2 and "/ solo contesta por DNS" in r.output
    assert "La web responde" not in r.output and "La web no ha empeorado" not in r.output


def test_undo_con_la_portada_sin_verse_antes_compara_y_vuelve_a_mirar(monkeypatch):
    mal = snapshot.Foto(
        [snapshot.Pagina("https://ejemplo.com/", "503", 10, False, "", "local")], ""
    )
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN), antes=_foto("301"), despues=mal, ahora=_foto())
    r = _undo(entrada="1\ns\n")
    # Las mismas páginas dicen qué ha empeorado; la foto nueva, si la portada se ve.
    assert r.exit_code == 2 and "/ responde 503 (antes 301)" in r.output
    scripts = _tras_listar(remoto)
    assert _indice(scripts, "FOTO despues") < _indice(scripts, "FOTO ahora")


def _foto_de_verdad(monkeypatch, *, via="local"):
    """`tomar` de verdad: la portada da 500; restaurada, redirige a /es/, que carga."""
    tomar = snapshot.tomar
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN))
    monkeypatch.setattr(snapshot, "tomar", tomar)

    def paginas():
        restaurada = any("-xpzf" in x for x, _ in remoto.llamadas)
        salida = ""
        for url in remoto.llamadas[-1][1].decode().splitlines():
            codigo, destino, por = "500", "", "local"
            if restaurada and "/es/" in url:
                codigo, por = "200", via
            elif restaurada and url.startswith("https://ejemplo.com/?"):
                codigo, destino = "301", "https://ejemplo.com/es/"
            salida += f"WIE\turl\t{codigo}\t5000\tno\t\t{por}\t{destino}\t{url}\n"
        return salida

    remoto.reglas[:0] = [
        ("command -v curl", 0, paginas),
        ("WIE_CARGA_OK", 0, "WIE_CARGA_OK"),
    ]
    return remoto


def test_undo_una_portada_que_vuelve_a_redirigir_a_una_pagina_que_carga_queda_arreglada(monkeypatch):
    _foto_de_verdad(monkeypatch)
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 0, r.output
    assert "La web no ha empeorado" in r.output and "responde 301" not in r.output
    assert "antes de cambiar nada" not in r.output


def test_undo_si_esa_pagina_solo_contesta_por_dns_no_queda_arreglada(monkeypatch):
    _foto_de_verdad(monkeypatch, via="dns")
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2 and "La web no se ve bien" in r.output


# Ctrl+C


def _cortar():
    raise KeyboardInterrupt


@pytest.mark.parametrize("cuando", ['m="$d/manifiesto.json"', "WIE\\talmacen"])
def test_undo_delete_interrumpido_al_listar_no_habla_de_borrar_a_medias(monkeypatch, cuando):
    _web(monkeypatch, _manifiesto(_PLUGIN, _DE_ROOT), reglas=[(cuando, 0, _cortar)])
    r = _undo("--delete", entrada="1\ns\n")
    assert r.exit_code == 2, r.output
    assert "Interrumpido: no se ha borrado nada." in r.output and "a medio borrar" not in r.output


def test_undo_delete_interrumpido_al_borrar_avisa_de_que_puede_quedar_a_medias(monkeypatch):
    _web(monkeypatch, _manifiesto(_PLUGIN), reglas=[('rm -rf "$B"', 0, _cortar)])
    r = _undo("--delete", entrada="1\ns\n")
    assert r.exit_code == 1 and "a medio borrar" in r.output and "puede seguir" in r.output
    assert _historial() == []


def test_undo_json_interrumpido_escribe_por_stderr(monkeypatch):
    _web(monkeypatch, _manifiesto(_PLUGIN), reglas=[('m="$d/manifiesto.json"', 0, _cortar)])
    r = _undo("--json")
    assert r.exit_code == 2 and r.stdout == ""
    assert "Interrumpido" in r.stderr


def test_undo_interrumpido_importando_pide_vaciar_la_cache_al_terminar(monkeypatch):
    _web(monkeypatch, _manifiesto(_TABLAS), reglas=[("db import", 0, _cortar)])
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 1, r.output
    assert "puede seguir en el servidor" in r.output
    assert "Cuando termine, vacía la caché del sitio" in r.output


@pytest.mark.parametrize("cuando", ["db export", "-xpzf"])
def test_undo_interrumpido_fuera_de_la_importacion_no_pide_vaciar(monkeypatch, cuando):
    _web(monkeypatch, _manifiesto(_PLUGIN, _TABLAS) if cuando == "db export"
         else _manifiesto(_TABLAS, _PLUGIN), reglas=[(cuando, 0, _cortar)])
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 1 and "vacía la caché" not in r.output


# Borrar


@pytest.mark.parametrize("estado", ["hecha", "deshecha"])
def test_undo_delete_avisa_y_con_n_no_borra(monkeypatch, estado):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN, estado=estado))
    r = _undo("--delete", entrada="1\nn\n")
    assert r.exit_code == 2, r.output
    antes = r.output[:r.output.index("[s/n]")]
    assert "no se puede deshacer" in antes and _B in antes
    _no_escribe(remoto)


def test_undo_delete_con_s_borra_y_apunta(monkeypatch):
    remoto = _web(monkeypatch, _manifiesto(_PLUGIN, _DE_ROOT), reglas=[_almacen_con(_NGINX)])
    r = _undo("--delete", entrada="1\ns\n")
    assert r.exit_code == 0, r.output
    assert _ALMACEN_DE in r.output[:r.output.index("[s/n]")]
    assert any('rm -rf "$B"' in x for x in _tras_listar(remoto))
    assert not any("FOTO" in x or "-xpzf" in x for x in _tras_listar(remoto))
    [apunte] = _historial()
    assert apunte["comando"] == "undo" and _FECHA in apunte["resumen"]


def test_undo_sale_en_la_ayuda():
    r = CliRunner().invoke(app, ["help"])
    assert "wie undo" in r.output


def test_undo_si_wordpress_deja_de_cargar_en_la_segunda_mirada_se_dice(monkeypatch):
    _web(monkeypatch, _manifiesto(_PLUGIN), antes=_foto("301"), despues=_foto(),
         ahora=_foto(carga="código 255: Fatal error"))
    r = _undo(entrada="1\ns\n")
    assert r.exit_code == 2 and "WordPress no carga: código 255" in r.output
