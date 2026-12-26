"""`wie update`: nada se conecta; los scripts del listado se ejecutan en un `sh` local.

`wp` es un script falso que contesta como WP-CLI.
"""

import contextlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from falsos import sitio_falso  # antes que wie.update
from test_session import _reglas as _reglas_de_abrir, _simular_ssh
from test_undo import _Local
import wie.cache as cache
import wie.session as session
import wie.snapshot as snapshot
import wie.undo as undo
import wie.update as update
from wie.cli import app
from wie.inspectors import php, wordpress
from wie.session import Sitio, WieError

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="ejecuta los scripts con sh")

runner = CliRunner()


@pytest.fixture(autouse=True)
def sin_red(monkeypatch):
    def urlopen(peticion, timeout=None):
        raise urllib.error.URLError("sin red")

    monkeypatch.setattr(php.urllib.request, "urlopen", urlopen)


@pytest.fixture(autouse=True)
def sin_esperas(monkeypatch):
    monkeypatch.setattr(update, "time", SimpleNamespace(sleep=lambda segundos: None), raising=False)


_WP = r"""#!/bin/sh
printf '%s\n' "$*" >> "$D/llamadas"
case " $* " in *" --skip-plugins --skip-themes "*) ;; *) echo 'Error: sin --skip' >&2; exit 9;; esac
case "$*" in
  *"core check-update --format=json"*) k=nucleo;;
  *"plugin list --fields=name,title,status,version,update,update_version,requires_php --format=json"*) k=plugins;;
  *"theme list --fields=name,title,status,version,update,update_version,requires_php --format=json"*) k=temas;;
  *"plugin path"*) k=ruta_plugins;;
  *"theme path"*) k=ruta_temas;;
  *) echo "Error: orden inesperada: $*" >&2; exit 9;;
esac
cat "$D/$k.err" >&2
cat "$D/$k.out"
exit "$(cat "$D/$k.code")"
"""


def _item(nombre="akismet", **cambios):
    item = {
        "name": nombre, "title": str(nombre).title(), "status": "active", "version": "1.0",
        "update": "available", "update_version": "1.1", "requires_php": "7.4",
    }
    item.update(cambios)
    return item


def _lista(*items):
    return (json.dumps(list(items)) + "\n", "", 0)


class Falso:
    """Un sitio con sus carpetas en `tmp_path` y su `wp`."""

    def __init__(self, tmp_path):
        self.datos = tmp_path / "wp"
        self.bin = tmp_path / "bin"
        self.raiz = tmp_path / "htdocs"
        self.plugins = self.raiz / "wp-content" / "plugins"
        self.temas = self.raiz / "wp-content" / "themes"
        for carpeta in (self.datos, self.bin, self.plugins, self.temas):
            carpeta.mkdir(parents=True)
        (self.bin / "wp").write_text(_WP)
        (self.bin / "wp").chmod(0o755)
        self.scripts = []
        self.responde(
            nucleo=("", "", 0), plugins=("", "", 0), temas=("", "", 0),
            ruta_plugins=(f"{self.plugins}\n", "", 0), ruta_temas=(f"{self.temas}\n", "", 0),
        )

    def responde(self, **respuestas):
        """Cada respuesta es (salida, errores, código)."""
        for clave, (salida, errores, codigo) in respuestas.items():
            (self.datos / f"{clave}.out").write_text(salida)
            (self.datos / f"{clave}.err").write_text(errores)
            (self.datos / f"{clave}.code").write_text(str(codigo))

    def ejecutar(self, script, entrada=None):
        cabecera = f"R='{self.raiz}'\nWPBIN='{self.bin / 'wp'}'\nALLOWROOT=\n"
        r = subprocess.run(
            [shutil.which("sh"), "-c", cabecera + script],
            env={"PATH": f"{self.bin}:/usr/bin:/bin", "D": str(self.datos)},
            input=entrada or b"", capture_output=True, check=False,
        )
        return subprocess.CompletedProcess([], r.returncode, r.stdout.decode(), r.stderr.decode())

    def enchufar(self, remoto, *, cortar=None):
        """Lo que acaba en la marca de fin se ejecuta; lo demás va por las reglas."""
        por_reglas = remoto.run

        def run(script, *, entrada=None, como_dueno=True, sitio=True, timeout=None):
            self.scripts.append(script)
            if cortar is not None and (fallo := cortar(script)) is not None:
                if fallo == "tiempo":
                    raise WieError("el VPS tardó demasiado en responder.")
                return subprocess.CompletedProcess([], *fallo)
            if script.endswith(wordpress._FIN):
                assert como_dueno and sitio and timeout  # como el dueño y con límite
                return self.ejecutar(script, entrada)
            return por_reglas(
                script, entrada=entrada, como_dueno=como_dueno, sitio=sitio, timeout=timeout
            )

        remoto.run = run

    def llamadas(self):
        fichero = self.datos / "llamadas"
        return fichero.read_text().splitlines() if fichero.exists() else []


@pytest.fixture
def falso(tmp_path):
    return Falso(tmp_path)


def _reglas_php(version="83"):
    lineas = f"WIE\tvhost\t/etc/nginx/x\nWIE\tversion\t{version}\nWIE\tfin\tok\n"
    return [("BLOQUES=", 0, lineas), (".user.ini", 0, "WIE\tfin\tok\n")]


def _sitio(falso, *, php_="83", cortar=None):
    s = sitio_falso(_reglas_php(php_))
    falso.enchufar(s.remoto, cortar=cortar)
    return s


def _wie(monkeypatch, falso, *args, php_="83", cortar=None):
    remoto, _ = _simular_ssh(monkeypatch, [*_reglas_php(php_), *_reglas_de_abrir()])
    falso.enchufar(remoto, cortar=cortar)
    return runner.invoke(app, ["update", "u@vps", "ejemplo.com", *args])


def _por_slug(pendientes):
    return {p.slug: p for p in pendientes}


# Lo que se lista


def test_lista_plugins_temas_y_core(falso):
    falso.responde(
        plugins=_lista(_item("contact-form-7", title="Contact Form 7", version="6.1.0",
                             update_version="6.1.2"),
                       _item("akismet", update="none", update_version="")),
        temas=_lista(_item("astra", version="4.0", update_version="4.1")),
        nucleo=(json.dumps([
            {"version": "6.8.3", "update_type": "minor", "package_url": "https://x/a.zip"},
            {"version": "6.10", "update_type": "major", "package_url": "https://x/b.zip"},
            {"version": "6.9", "update_type": "major", "package_url": "https://x/c.zip"},
        ]) + "\n", "", 0),
    )

    lista = update.pendientes(_sitio(falso))

    assert [(p.tipo, p.slug, p.ahora, p.nueva, p.salta) for p in lista] == [
        ("plugin", "contact-form-7", "6.1.0", "6.1.2", ""),
        ("theme", "astra", "4.0", "4.1", ""),
        ("core", "core", "6.8", "6.10", ""),
    ]
    assert lista[0].titulo == "Contact Form 7" and lista[2].titulo == "WordPress"


def test_la_tabla_numera_tambien_lo_que_se_salta(monkeypatch, falso):
    falso.responde(
        plugins=_lista(_item("elementor"), _item("slider-pro", update="unavailable")),
        nucleo=(json.dumps([{"version": "7.2"}]), "", 0),
    )

    r = _wie(monkeypatch, falso)

    assert r.exit_code == 2, r.output
    lineas = r.stdout.splitlines()
    inicio = next(i for i, linea in enumerate(lineas) if linea.lstrip().startswith("#"))
    lineas = lineas[inicio:]  # antes va lo que se dice al abrir el sitio
    assert lineas[0].split() == ["#", "Qué", "Ahora", "Nueva"]
    assert lineas[1].split() == ["1", "elementor", "1.0", "1.1"]
    assert lineas[2].split()[:4] == ["2", "slider-pro", "1.0", "1.1"]
    assert lineas[2].endswith("se salta")
    assert lineas[3].split() == ["3", "WordPress", "6.8", "7.2"]


# Criterio 1: salida vacía es «todo al día»


@pytest.mark.parametrize("respuestas", [
    {},  # nada de nada
    {"plugins": ("[]\n", "", 0), "temas": ("[]\n", "", 0), "nucleo": ("[]\n", "", 0)},
    {"nucleo": ("Success: WordPress is at the latest version.\n", "", 0),
     "plugins": _lista(_item(update="none", update_version="")),
     "temas": _lista(_item("astra", update="none"))},
])
def test_sin_nada_pendiente_dice_todo_al_dia(monkeypatch, falso, respuestas):
    falso.responde(**respuestas)

    r = _wie(monkeypatch, falso)

    assert r.exit_code == 0, r.output
    assert "todo al día" in r.stdout.lower()
    assert len(falso.llamadas()) == 3  # sin pendientes no se mira nada más


@pytest.mark.parametrize("clave", ["plugins", "temas", "nucleo"])
@pytest.mark.parametrize("respuesta", [
    ("", "", 1),
    ("", "Error: Error establishing a database connection.\n", 1),
    ('[{"name":"a","version":"1', "", 0),  # cortada
    ("Fatal error: algo en el sitio\n", "", 0),
])
def test_una_orden_que_falla_no_es_todo_al_dia(monkeypatch, falso, clave, respuesta):
    falso.responde(**{clave: respuesta})

    r = _wie(monkeypatch, falso)

    assert r.exit_code == 1, r.output
    assert "todo al día" not in r.output.lower()
    assert "wie check" in r.stderr  # dice qué hacer


@pytest.mark.parametrize("orden", ["plugin list", "theme list", "core check-update"])
@pytest.mark.parametrize("fallo", ["tiempo", (255, "", ""), (0, "", ""), (0, "\nWIE\tfin\t0", "")])
def test_un_corte_no_es_todo_al_dia(monkeypatch, falso, orden, fallo):
    r = _wie(monkeypatch, falso, cortar=lambda script: fallo if orden in script else None)

    assert r.exit_code == 1, r.output
    assert "todo al día" not in r.output.lower()


# Criterio 2: exige un PHP mayor


def test_un_plugin_que_pide_un_php_mayor_se_marca(monkeypatch, falso):
    falso.responde(
        plugins=_lista(_item("nuevo", requires_php="8.2"), _item("igual", requires_php="8.1.0"),
                       _item("sin-dato", requires_php="")),
        temas=_lista(_item("astra", requires_php="8.3")),
    )

    lista = _por_slug(update.pendientes(_sitio(falso, php_="81")))

    assert lista["nuevo"].salta == "exige PHP 8.2 y el sitio usa 8.1"
    assert lista["astra"].salta == "exige PHP 8.3 y el sitio usa 8.1"
    assert lista["igual"].salta == lista["sin-dato"].salta == ""

    r = _wie(monkeypatch, falso, php_="81")
    assert r.exit_code == 2, r.output
    assert "exige PHP 8.2 y el sitio usa 8.1: se salta" in r.stdout


@pytest.mark.parametrize("fallo", ["tiempo", (255, "", ""), (0, "WIE\tfin\tok\n", "")])
def test_sin_saber_el_php_se_avisa(monkeypatch, falso, fallo):
    falso.responde(plugins=_lista(_item(requires_php="8.9")))

    r = _wie(monkeypatch, falso, cortar=lambda script: fallo if "BLOQUES=" in script else None)

    assert r.exit_code == 2, r.output
    assert "akismet" in r.stdout and "se salta" not in r.stdout
    assert "PHP" in r.stderr


def test_un_requisito_ilegible_no_rompe(falso):
    falso.responde(plugins=_lista(
        _item("a", requires_php="9" * 5000), _item("b", requires_php=["8.9"]),
        _item("c", requires_php="la última"),
    ))

    assert [p.salta for p in update.pendientes(_sitio(falso))] == ["", "", ""]


# Lo demás que se salta


@pytest.mark.parametrize("marca", [".git", ".svn", ".hg"])
def test_con_control_de_versiones_en_su_carpeta_se_salta(falso, marca):
    (falso.plugins / "propio" / marca).mkdir(parents=True)
    (falso.temas / "mi-tema" / marca).mkdir(parents=True)
    (falso.plugins / "limpio").mkdir()
    falso.responde(plugins=_lista(_item("propio"), _item("limpio")),
                   temas=_lista(_item("mi-tema")))

    lista = _por_slug(update.pendientes(_sitio(falso)))

    assert marca in lista["propio"].salta and marca in lista["mi-tema"].salta
    assert lista["limpio"].salta == ""
    assert not any(p.en_git for p in lista.values())


def test_un_git_de_fichero_o_tras_un_enlace_tambien_cuenta(falso, tmp_path):
    (falso.plugins / "submodulo").mkdir()
    (falso.plugins / "submodulo" / ".git").write_text("gitdir: ../x\n")
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    (tmp_path / "repo" / "dentro").mkdir()
    (falso.plugins / "enlazado").symlink_to(tmp_path / "repo" / "dentro")
    falso.responde(plugins=_lista(_item("submodulo"), _item("enlazado")))

    lista = _por_slug(update.pendientes(_sitio(falso)))

    assert lista["submodulo"].salta
    assert lista["enlazado"].salta == "" and lista["enlazado"].en_git


def test_un_git_en_una_carpeta_superior_solo_avisa(monkeypatch, falso):
    (falso.raiz / ".git").mkdir()
    falso.responde(plugins=_lista(_item("akismet")), temas=_lista(_item("astra")))

    lista = update.pendientes(_sitio(falso))
    assert [(p.salta, p.en_git) for p in lista] == [("", True), ("", True)]

    r = _wie(monkeypatch, falso)
    assert r.exit_code == 2, r.output
    assert "sin guardar en git" in r.stderr


@pytest.mark.parametrize("respuesta", [("", "", 1), ("", "", 0), ("no/absoluta\n", "", 0)])
def test_sin_poder_mirar_las_carpetas_no_se_actualiza(falso, respuesta):
    falso.responde(plugins=_lista(_item("akismet")), ruta_plugins=respuesta)

    (p,) = update.pendientes(_sitio(falso))

    assert "control de versiones" in p.salta


def test_un_corte_al_mirar_las_carpetas_no_se_actualiza(falso):
    falso.responde(plugins=_lista(_item("akismet")))
    s = _sitio(falso, cortar=lambda script: (255, "", "") if "plugin path" in script else None)

    (p,) = update.pendientes(s)

    assert "control de versiones" in p.salta


def test_no_disponible_se_salta(falso):
    falso.responde(plugins=_lista(_item("x", update="unavailable", update_version="")))

    (p,) = update.pendientes(_sitio(falso))

    assert "no disponible" in p.salta and "PHP" in p.salta and "de pago" in p.salta


# Datos hostiles


def test_un_nombre_que_pareceria_una_opcion_se_salta(falso, tmp_path):
    malos = ["--all", "a b", "$(touch x)", "a'; touch y; '", "../..", "a,b", "a\nb"]
    falso.responde(plugins=_lista(*(_item(nombre) for nombre in malos)))

    lista = update.pendientes(_sitio(falso))

    assert [p.slug for p in lista] == malos
    assert all("nombre" in p.salta for p in lista)
    assert not list(tmp_path.rglob("x")) and not list(tmp_path.rglob("y"))


def test_tipos_raros_no_rompen(monkeypatch, falso):
    falso.responde(
        plugins=_lista(_item(2024, title=None, version=3, update_version=["1"]),
                       _item("lista", update=["available"])),
        nucleo=(json.dumps([{"version": {"a": 1}}]), "", 0),
    )

    r = _wie(monkeypatch, falso, "--json")

    assert r.exit_code == 0, r.output
    plugin, core = json.loads(r.stdout)["pendientes"]
    assert (plugin["slug"], plugin["titulo"], plugin["ahora"]) == ("2024", "", "3")
    assert core["tipo"] == "core" and "versión" in core["salta"]


@pytest.mark.parametrize("args", [[], ["--json"]])
def test_la_salida_va_limpia(monkeypatch, falso, args):
    falso.responde(plugins=_lista(_item("akismet", title="\x1b[2Jmalo", version="1\x1b]0;x\x07")))

    r = _wie(monkeypatch, falso, *args)

    assert r.exit_code == (0 if args else 2), r.output
    assert "\x1b" not in r.stdout and "\\u001b" not in r.stdout


# Criterio 3: --json solo mira


def test_json_lista_y_no_actualiza_nada(monkeypatch, falso):
    falso.responde(
        plugins=_lista(_item("akismet")), temas=_lista(_item("astra")),
        nucleo=(json.dumps([{"version": "7.2"}]), "", 0),
    )

    r = _wie(monkeypatch, falso, "--json")

    assert r.exit_code == 0, r.output
    datos = json.loads(r.stdout)
    assert datos["command"] == "update" and datos["sitio"] == "ejemplo.com"
    assert datos["pendientes"][0] == {
        "tipo": "plugin", "slug": "akismet", "titulo": "Akismet", "ahora": "1.0",
        "nueva": "1.1", "salta": "", "en_git": False,
    }
    assert [p["tipo"] for p in datos["pendientes"]] == ["plugin", "theme", "core"]
    assert falso.llamadas()
    for orden in [*falso.llamadas(), *falso.scripts]:
        for linea in orden.splitlines():
            assert "update" not in linea.split() or "--dry-run" in linea, linea


def test_json_sin_nada_pendiente(monkeypatch, falso):
    r = _wie(monkeypatch, falso, "--json")

    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["pendientes"] == []


def test_json_con_un_fallo(monkeypatch, falso):
    falso.responde(plugins=("", "", 1))

    r = _wie(monkeypatch, falso, "--json")

    assert r.exit_code == 1
    datos = json.loads(r.stdout)
    assert datos["error"] and "pendientes" not in datos


def test_la_ayuda_lista_update():
    assert "update" in runner.invoke(app, ["--help"]).output


def test_se_puede_importar_el_primero():
    r = subprocess.run(
        [sys.executable, "-c", "import wie.update"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr


# --- Actualizar uno (E4-T2) --------------------------------------------------
#
# Aquí todo se ejecuta de verdad: la copia, la orden, la foto y la vuelta atrás,
# sobre un WordPress de juguete con un `wp` y un `curl` de mentira.

_WP_WEB = r"""#!/bin/sh
# Lo que hace «update» lo dice cada test en `actualizar`; $X es la carpeta afectada.
D=__D__; WEB=__WEB__
shift  # --path=...
printf '%s\n' "$*" >> "$D/llamadas"
case "$1 $2" in
  "cli version") cat "$D/version" ;;
  "plugin path") cat "$D/ruta_plugins" ;;
  "theme path") cat "$D/ruta_temas" ;;
  "plugin list")  # «apagado» en una carpeta: ese código desactiva akismet
    if grep -qs apagado "$WEB"/wp-content/plugins/*/a.php; then cat "$D/apagados"
    else cat "$D/plugins"; fi ;;
  "theme list") cat "$D/temas" ;;
  "core check-update") cat "$D/nucleo" ;;
  "db tables") echo 'wp_options,wp_posts' ;;
  "db query") printf 'wp_options\t1048576\nwp_posts\t2097152\n' ;;
  "db export") echo 'INSERT 1;'; echo '-- Dump completed on hoy' ;;
  "db import") [ ! -e "$D/import_mal" ] || exit 1; cat > "$D/importado" ;;
  "plugin update"|"theme update") X="$WEB/wp-content/${1}s/$3"; . "$D/actualizar" ;;
  "plugin install"|"theme install") X="$WEB/wp-content/${1}s/$3"; V=${4#--version=}; . "$D/instalar" ;;
  "plugin get"|"theme get") cat "$D/version_de_$3" ;;
  "post list") ;;
  "eval-file -") cat >/dev/null; echo 'WIE_JSON []' ;;
  "core version") cat "$D/core_version" ;;
  "core update") V=${3#--version=}; . "$D/core_actualizar" ;;
  "core update-db") . "$D/core_bd" ;;
  "core verify-checksums") . "$D/sumas" ;;
  "elementor update"|"wc update") . "$D/bd_plugin" ;;
  "option get") cat "$D/cerrojo" 2>/dev/null || exit 1 ;;  # core_updater.lock
  "option delete") rm -f "$D/cerrojo" ;;
  "eval "*) if grep -rqs fatal "$WEB/wp-content"; then echo 'PHP Fatal error: x' >&2; exit 255; fi
    echo WIE_CARGA_OK ;;
  *) echo "Error: orden inesperada: $*" >&2; exit 9 ;;
esac
"""

# La web responde según lo que haya en sus ficheros.
_CURL = r"""#!/bin/sh
WEB=__WEB__
C=200
grep -rqs rompe "$WEB/wp-content" && C=500
[ -n "$(find "$WEB/.maintenance" -prune -mmin -10 2>/dev/null)" ] && C=503
printf '<html><body>%2000s</body></html>\n\n%s' x "$C"
"""


def _hace(contenido="nueva", estado="Updated", codigo=0, antes=""):
    return (
        antes + f'echo {contenido} > "$X/a.php"\n'
        'printf \'[{"name":"%s","old_version":"1.0","new_version":"1.1","status":"%s"}]\\n\' '
        f'"$3" {estado}\nexit {codigo}\n'
    )


# Lo que hace «install --version=$V»; `contenido` es lo que deja en la carpeta.
def _instala(contenido="pedida", version='"$V"', codigo=0):
    return (
        f'echo {contenido} > "$X/a.php"; echo {version} > "$D/version_de_$3"\n'
        f'echo "Success: Installed 1 of 1 plugins."\nexit {codigo}\n'
    )


# Lo que hace WordPress al instalar la versión $V.
_CORE = (
    'echo "$V" > "$D/core_version"; echo "$V" > "$WEB/wp-content/nucleo.php"\n'
    'echo "Success: WordPress updated successfully."\n'
)


class Web:
    def __init__(self, tmp_path, monkeypatch):
        self.datos = tmp_path / "wp"
        self.bin = tmp_path / "bin"
        self.casa = tmp_path / "web de 'la' $(x)"
        self.raiz = self.casa / "htdocs"
        self.plugins = self.raiz / "wp-content" / "plugins"
        self.temas = self.raiz / "wp-content" / "themes"
        for carpeta in (self.datos, self.bin, self.plugins, self.temas):
            carpeta.mkdir(parents=True)
        for carpeta in (self.plugins / "akismet", self.plugins / "otro", self.temas / "astra"):
            carpeta.mkdir()
            (carpeta / "a.php").write_text("vieja\n")
        wp = self.binario("wp", self._rellenar(_WP_WEB))
        self.binario("curl", self._rellenar(_CURL))
        self.dato("version", "WP-CLI 3.0.1\n")
        self.dato("ruta_plugins", f"{self.plugins}\n")
        self.dato("ruta_temas", f"{self.temas}\n")
        self.hace(_hace())
        self.dato("instalar", _instala())
        self.pendientes()
        self.dato("core_version", "6.8\n")
        self.dato("core_actualizar", _CORE)
        self.dato("core_bd", 'echo "Success: WordPress database upgraded."\n')
        self.dato("sumas", 'echo "Success: WordPress installation verifies against checksums."\n')
        self.dato("bd_plugin", 'echo "Success: ok"\n')
        monkeypatch.setenv("PATH", f"{self.bin}{os.pathsep}{os.environ['PATH']}")

        remoto = _Local("u@vps", [])
        remoto.root = str(self.raiz)
        remoto.cfg = str(self.casa / "wp-config.php")
        remoto.wpbin = str(wp)
        self.s = Sitio(remoto=remoto, servidor="u@vps", dominio="ejemplo.com",
                       info={"home": "https://ejemplo.com", "wp_version": "6.8"},
                       permisos={}, ip=None, wordops=True, root=False)  # sin almacén de root: no hay sudo
        self.copia = undo.Copia.crear(self.s, "update")

    def _rellenar(self, texto):
        return texto.replace("__D__", shlex.quote(str(self.datos))).replace(
            "__WEB__", shlex.quote(str(self.raiz))
        )

    def binario(self, nombre, texto):
        ruta = self.bin / nombre
        ruta.write_text(texto)
        ruta.chmod(0o755)
        return ruta

    def dato(self, nombre, texto):
        (self.datos / nombre).write_text(texto)

    def hace(self, texto):
        self.dato("actualizar", texto)

    def pendientes(self, plugins=("akismet", "otro"), temas=("astra",), nucleo=(), inactivos=()):
        """Lo que WP-CLI dice que hay pendiente; todos activos salvo `inactivos`."""
        def items(nombres, apagado=()):
            return json.dumps([
                _item(n, requires_php="", status="inactive" if n in (*inactivos, *apagado)
                      else "active")
                for n in nombres
            ]) + "\n"

        self.dato("plugins", items(plugins))
        self.dato("apagados", items(plugins, apagado=("akismet",)))
        self.dato("temas", items(temas))
        self.dato("nucleo", json.dumps([{"version": v} for v in nucleo]) + "\n")

    def llamadas(self):
        fichero = self.datos / "llamadas"
        return fichero.read_text().splitlines() if fichero.exists() else []

    def updates(self):
        return [linea for linea in self.llamadas() if linea.split()[1:2] == ["update"]]

    def leer(self, slug="akismet", carpeta=None):
        return ((carpeta or self.plugins) / slug / "a.php").read_text().strip()

    def en_la_orden(self, hacer):
        """Sustituye lo que pasa al lanzar la actualización desde aquí."""
        ejecutar = self.s.remoto.run

        def run(script, **kwargs):
            if " update akismet" in script:
                return hacer(lambda: ejecutar(script, **kwargs))
            return ejecutar(script, **kwargs)

        self.s.remoto.run = run

    def actualizar(self, tipo="plugin", slug="akismet", antes=None, **cambios):
        pendiente = update.Pendiente(tipo, slug, slug.title(), "1.0", "1.1", **cambios)
        antes = antes or snapshot.tomar(self.s)
        return update.actualizar_uno(self.s, self.copia, pendiente, antes)


@pytest.fixture
def web(tmp_path, monkeypatch):
    return Web(tmp_path, monkeypatch)


def test_uno_que_va_bien_queda_hecho(web):
    r = web.actualizar()

    assert (r.estado, r.motivo) == ("hecho", "")
    assert web.leer() == "nueva"
    assert [p.codigo for p in r.foto.paginas] == ["200"] * 3
    assert web.updates() == ["plugin update akismet --format=json"]
    assert web.copia.elementos == [
        {"tipo": "carpeta", "ruta": "wp-content/plugins/akismet", "copia": "1.tar.gz"}
    ]


@pytest.mark.parametrize("tipo, slug", [("plugin", "akismet"), ("theme", "astra")])
def test_si_la_foto_empeora_repone_solo_esa_carpeta(web, tipo, slug):
    web.copia.carpeta("wp-content/plugins/otro")
    (web.plugins / "otro" / "a.php").write_text("ya actualizado\n")
    web.hace(_hace("rompe"))

    r = web.actualizar(tipo, slug)

    assert r.estado == "repuesto"
    carpeta = web.plugins if tipo == "plugin" else web.temas
    assert web.leer(slug, carpeta) == "vieja"
    assert web.leer("otro") == "ya actualizado"
    (apartada,) = Path(web.copia.ruta).glob("vuelta-*/sustituido/wp-content/*/*/a.php")
    assert apartada.read_text() == "rompe\n"
    assert [p.codigo for p in r.foto.paginas] == ["200"] * 3


def test_updated_pero_con_la_portada_a_500_es_un_fallo(web):
    web.hace(_hace("rompe"))

    r = web.actualizar()

    assert r.estado == "repuesto"
    assert "/ responde 500 (antes 200)" in r.motivo
    assert web.leer() == "vieja"


def test_si_wordpress_deja_de_cargar_tambien_es_un_fallo(web):
    web.hace(_hace("fatal"))

    r = web.actualizar()

    assert r.estado == "repuesto" and "ya no carga" in r.motivo
    assert web.leer() == "vieja"


def test_si_tras_reponer_sigue_mal_es_grave(web):
    web.hace(_hace("nueva", antes='echo rompe > "$WEB/wp-content/resto.php"\n'))

    r = web.actualizar()

    assert r.estado == "grave"
    assert web.leer() == "vieja"  # lo que se podía reponer, repuesto
    assert "sigue mal" in r.motivo and "wie undo ejemplo.com" in r.motivo


@pytest.mark.parametrize("fallo", ["al extraer", "copia dañada"])
def test_si_no_se_puede_reponer_es_grave_y_la_carpeta_no_se_pierde(web, fallo):
    if fallo == "al extraer":
        tar = shutil.which("tar")
        web.binario("tar", f'#!/bin/sh\ncase "$*" in *-xpzf*) exit 2;; esac\nexec {tar} "$@"\n')
        web.hace(_hace("rompe"))
    else:  # la orden destroza la copia
        web.hace(_hace("rompe", antes='for f in __COPIAS__/*/1.tar.gz; do echo x > "$f"; done\n'
                       .replace("__COPIAS__", shlex.quote(str(web.casa / "wie-backups")))))

    r = web.actualizar()

    assert r.estado == "grave"
    assert web.leer() == "rompe"
    assert "no pude reponer" in r.motivo and web.copia.ruta in r.motivo


@pytest.mark.parametrize("version, con_opcion", [("WP-CLI 3.0.1", True), ("WP-CLI 2.12.0", False)])
def test_include_vcs_solo_con_wp_cli_3(web, version, con_opcion):
    (web.raiz / ".git").mkdir()
    web.dato("version", version + "\n")
    # Como de verdad: la 3 se lo salta sin decir nada; la 2.12 no conoce la opción.
    if con_opcion:
        web.hace('case "$*" in *--include-vcs*) ;; *) exit 1;; esac\n' + _hace())
    else:
        web.hace('case "$*" in *--include-vcs*) echo "Error: unknown" >&2; exit 1;; esac\n' + _hace())

    r = web.actualizar(en_git=True)

    assert r.estado == "hecho", r.motivo
    (orden,) = web.updates()
    assert ("--include-vcs" in orden.split()) is con_opcion


def test_sin_git_encima_no_se_usa_include_vcs(web):
    assert web.actualizar().estado == "hecho"
    assert "--include-vcs" not in web.updates()[0]


@pytest.mark.parametrize("version", ["", "wp 3\n"])
def test_con_git_encima_y_sin_saber_la_version_no_se_toca(web, version):
    web.dato("version", version)

    with pytest.raises(WieError, match="versión de WP-CLI"):
        web.actualizar(en_git=True)

    assert web.updates() == [] and web.copia.elementos == []


def test_salida_vacia_y_codigo_1_no_es_hecho(web):
    web.hace("exit 1\n")

    r = web.actualizar()

    assert r.estado == "repuesto"
    assert "código 1" in r.motivo
    assert web.leer() == "vieja"


@pytest.mark.parametrize("accion", [
    "exit 0\n",  # no dice nada
    _hace(estado="Error", codigo=1),
    _hace(estado="Error"),
    _hace(codigo=1),
    'echo nueva > "$X/a.php"; echo \'[{"name":"otra","status":"Updated"}]\'\n',
    'echo nueva > "$X/a.php"; echo "Success: Updated 1 of 1 plugins."\n',
])
def test_sin_un_updated_claro_no_es_hecho(web, accion):
    web.hace(accion)

    r = web.actualizar()

    assert r.estado == "repuesto" and r.motivo
    assert web.leer() == "vieja"


def test_si_la_carpeta_desaparece_no_es_hecho(web):
    web.hace('mv "$X" "$X-renombrado"\n'
             'echo \'[{"name":"akismet","status":"Updated"}]\'\n')

    r = web.actualizar()

    assert r.estado == "repuesto" and "carpeta" in r.motivo
    assert web.leer() == "vieja"


def test_si_el_servidor_corta_la_orden_por_tiempo_se_repone_sin_mantenimiento(web):
    web.hace('echo "<?php" > "$WEB/.maintenance"\necho rompe > "$X/a.php"\nexit 124\n')

    r = web.actualizar()

    assert r.estado == "repuesto", r.motivo
    assert web.leer() == "vieja"
    assert not (web.raiz / ".maintenance").exists()


def test_el_mantenimiento_que_deja_la_orden_se_borra(web):
    web.hace(_hace(antes='echo "<?php" > "$WEB/.maintenance"\n'))

    r = web.actualizar()

    assert r.estado == "hecho", r.motivo
    assert not (web.raiz / ".maintenance").exists()


def test_un_mantenimiento_viejo_no_se_toca_ni_estorba(web):
    marca = web.raiz / ".maintenance"
    marca.write_text("<?php")
    os.utime(marca, (1, 1))
    antes = snapshot.Foto(
        [snapshot.Pagina("https://ejemplo.com/", "503", 5000, False, "", "local")], ""
    )

    web.actualizar(antes=antes)

    assert marca.exists() and web.updates()


def test_con_otra_actualizacion_en_marcha_no_se_toca(web):
    antes = snapshot.tomar(web.s)
    (web.raiz / ".maintenance").write_text("<?php")

    with pytest.raises(WieError, match="maintenance"):
        web.actualizar(antes=antes)

    assert web.updates() == [] and web.copia.elementos == []
    assert (web.raiz / ".maintenance").exists()


@pytest.mark.parametrize("corte", [
    subprocess.CompletedProcess([], 255, "", ""),
    subprocess.CompletedProcess([], 0, "[", ""),
    "tiempo",
])
def test_si_la_orden_no_termina_es_grave_y_no_se_pisa(web, corte):
    def cortar(ejecutar):
        ejecutar()  # allí sigue y cambia la carpeta
        if corte == "tiempo":
            raise WieError("el VPS tardó demasiado en responder.")
        return corte

    web.hace(_hace("a-medias"))
    web.en_la_orden(cortar)

    r = web.actualizar()

    assert r.estado == "grave"
    assert web.leer() == "a-medias"  # puede seguir escribiendo: no se toca encima
    assert "wie undo ejemplo.com" in r.motivo and web.copia.ruta in r.motivo
    assert not list(Path(web.copia.ruta).glob("vuelta-*"))
    # Y la copia vale para volver atrás.
    web.copia.restaurar()
    assert web.leer() == "vieja"


@pytest.mark.parametrize("cuando", ["actualizar", "reponer"])
def test_ctrl_c_dice_como_volver_atras(web, capsys, cuando):
    def interrumpir(ejecutar):
        ejecutar()
        raise KeyboardInterrupt

    if cuando == "actualizar":
        web.en_la_orden(interrumpir)
    else:
        web.hace(_hace("rompe"))
        ejecutar = web.s.remoto.run

        def run(script, **kwargs):
            if "-xpzf" in script:
                raise KeyboardInterrupt
            return ejecutar(script, **kwargs)

        web.s.remoto.run = run

    with pytest.raises(KeyboardInterrupt):
        web.actualizar()

    dicho = capsys.readouterr().err
    assert "wie undo ejemplo.com" in dicho and web.copia.ruta in dicho


@pytest.mark.parametrize("fallo", [
    '#!/bin/sh\nexit 2\n',
    '#!/bin/sh\ncase "$*" in *-czf*) echo cortado > "$4"; exit 0;; esac\nexit 1\n',
])
def test_sin_copia_verificada_no_se_actualiza(web, fallo):
    antes = snapshot.tomar(web.s)
    web.binario("tar", fallo)

    with pytest.raises(WieError, match="copia"):
        web.actualizar(antes=antes)

    assert web.updates() == [] and web.copia.elementos == []
    assert web.leer() == "vieja"


def test_con_mal_de_memoria_se_repite_con_mas(web):
    web.binario("php", '#!/bin/sh\necho "$1 $2" >> "$0.log"\nshift 2\nMEM=1 exec "$@"\n')
    web.hace('if [ -z "$MEM" ]; then echo "PHP Fatal error: Allowed memory size of 1 bytes" >&2; '
             'exit 255; fi\n' + _hace())

    r = web.actualizar()

    assert r.estado == "hecho", r.motivo
    assert (web.bin / "php.log").read_text() == "-d memory_limit=512M\n"
    assert len(web.updates()) == 2


def test_un_plugin_de_un_solo_fichero_copia_solo_ese_fichero(web):
    (web.plugins / "hello.php").write_text("vieja\n")
    web.hace('echo rompe > "$WEB/wp-content/plugins/hello.php"\n'
             'echo \'[{"name":"hello","status":"Updated"}]\'\n')

    r = web.actualizar(slug="hello")

    assert r.estado == "repuesto", r.motivo
    assert web.copia.elementos[0]["ruta"] == "wp-content/plugins/hello.php"
    assert (web.plugins / "hello.php").read_text() == "vieja\n"
    assert web.leer() == "vieja"


def test_una_raiz_con_enlaces_vale(web):
    real = web.casa / "de verdad"
    web.raiz.rename(real)
    web.raiz.symlink_to(real)
    web.dato("ruta_plugins", f"{real.resolve()}/wp-content/plugins\n")

    r = web.actualizar()

    assert r.estado == "hecho", r.motivo
    assert web.copia.elementos[0]["ruta"] == "wp-content/plugins/akismet"


@pytest.mark.parametrize("caso", [
    "enlace", "fuera de la raíz", "no existe", "sin ruta", "carpeta y fichero",
])
def test_lo_que_no_se_puede_copiar_bien_no_se_actualiza(web, tmp_path, caso):
    slug = "akismet"
    if caso == "enlace":
        (web.plugins / "akismet").rename(web.casa / "repo")
        (web.plugins / "akismet").symlink_to(web.casa / "repo")
    elif caso == "fuera de la raíz":
        (tmp_path / "fuera" / "akismet").mkdir(parents=True)
        web.dato("ruta_plugins", f"{tmp_path / 'fuera'}\n")
    elif caso == "no existe":
        slug = "nada"
    elif caso == "sin ruta":
        web.dato("ruta_plugins", "")
    else:
        (web.plugins / "akismet.php").write_text("x")
    antes = snapshot.tomar(web.s)

    with pytest.raises(WieError):
        web.actualizar(slug=slug, antes=antes)

    assert web.updates() == [] and web.copia.elementos == []


@pytest.mark.parametrize("tipo, slug, cambios", [
    ("core", "core", {}),  # WordPress va por `actualizar_core`
    ("plugin", "--all", {}),
    ("plugin", "../../..", {}),
    ("plugin", "akismet", {"salta": "su carpeta tiene .git"}),
])
def test_lo_que_no_toca_actualizar_no_pide_nada(web, tipo, slug, cambios):
    antes = snapshot.tomar(web.s)
    web.dato("llamadas", "")

    with pytest.raises(WieError):
        web.actualizar(tipo, slug, antes=antes, **cambios)

    assert web.llamadas() == [] and web.copia.ruta is None


def test_sin_nada_con_que_comparar_no_se_actualiza(web):
    (web.raiz / "wp-content" / "resto.php").write_text("rompe fatal")

    with pytest.raises(WieError, match="comparar"):
        web.actualizar()

    assert web.updates() == [] and web.copia.ruta is None


@pytest.mark.parametrize("contenido", ["nueva", "rompe"])
def test_antes_de_cada_foto_espera_a_que_opcache_vea_el_cambio(web, monkeypatch, contenido):
    pasos = []
    monkeypatch.setattr(update, "time", SimpleNamespace(sleep=pasos.append))
    web.hace(_hace(contenido))
    ejecutar = web.s.remoto.run

    def run(script, **kwargs):
        for marca, paso in ((" update akismet", "cambio"), ("-xpzf", "reponer"),
                            ("command -v curl", "foto")):
            if marca in script:
                pasos.append(paso)
        return ejecutar(script, **kwargs)

    antes = snapshot.tomar(web.s)
    web.s.remoto.run = run

    web.actualizar(antes=antes)

    espera = update._ESPERA_OPCACHE
    assert espera > 5
    cambio = ["cambio", espera, "foto"]
    assert pasos == (cambio if contenido == "nueva" else [*cambio, "reponer", espera, "foto"])


def test_con_sitio_para_copiar_pero_no_para_reponer_no_se_actualiza(web):
    (web.plugins / "akismet" / "grande").write_bytes(b"x" * 1_000_000)
    antes = snapshot.tomar(web.s)
    web.binario("df", "#!/bin/sh\necho x; echo 'd 9 9 2000 0% /'\n")

    with pytest.raises(WieError, match="reponer"):
        web.actualizar(antes=antes)

    assert web.updates() == [] and web.leer() == "vieja"


@pytest.mark.parametrize("escribe", [
    'echo "<?php \\$upgrading = 2;" > "$WEB/.maintenance"\n',  # cambia lo que dice
    'touch "$WEB/.maintenance"\n',  # lo mismo, pero vuelve a estar en vigor
])
def test_un_mantenimiento_viejo_que_la_orden_reescribe_se_borra(web, escribe):
    marca = web.raiz / ".maintenance"
    marca.write_text("<?php $upgrading = 1;")
    os.utime(marca, (1, 1))
    web.hace(escribe + "exit 255\n")

    r = web.actualizar()

    assert not marca.exists()
    assert r.estado == "repuesto", r.motivo


def test_si_queda_una_carpeta_con_otro_nombre_se_dice_y_no_se_borra(web):
    web.hace('mv "$X" "$X-pro"\n'
             'echo \'[{"name":"akismet","status":"Updated"}]\'\n')

    r = web.actualizar()

    assert r.estado == "repuesto"
    assert "carpeta nueva" in r.motivo and "wp-content/plugins/akismet-pro" in r.motivo
    assert "otro" not in r.motivo
    assert (web.plugins / "akismet-pro").is_dir()


def test_sin_carpetas_nuevas_no_se_habla_de_ellas(web):
    web.hace(_hace("rompe"))

    assert "carpeta nueva" not in web.actualizar().motivo


def test_una_carpeta_nueva_se_dice_aunque_haya_que_repetir_por_memoria(web):
    web.binario("php", '#!/bin/sh\nshift 2\nMEM=1 exec "$@"\n')
    web.hace('if [ -z "$MEM" ]; then mkdir "$X-pro"; echo "Allowed memory size" >&2; exit 255; fi\n'
             "exit 1\n")

    assert "wp-content/plugins/akismet-pro" in web.actualizar().motivo


# --- Recorrer los elegidos (E4-T3) -------------------------------------------
#
# El comando entero sobre el WordPress de juguete. Abrir el sitio y vaciar las
# cachés tienen sus propios tests: aquí se sustituyen.


@pytest.fixture
def comando(web, monkeypatch):
    """Lanza `wie update` sobre `web`; apunta cómo se abrió el sitio y qué se vació."""
    abierto, vaciados = [], []

    @contextlib.contextmanager
    def abrir_sitio(*args, **kwargs):
        abierto.append(kwargs)
        yield web.s

    def vaciar(s, poner_prefijo=False, **otros):
        vaciados.append(poner_prefijo)
        return {"hecho": ["transients"], "avisos": [], "portada": "200"}

    monkeypatch.setattr(session, "abrir_sitio", abrir_sitio)
    monkeypatch.setattr(cache, "vaciar", vaciar)

    def lanzar(*respuestas, args=()):
        entrada = "".join(f"{r}\n" for r in respuestas)
        return runner.invoke(app, ["update", "u@vps", "ejemplo.com", *args], input=entrada)

    return SimpleNamespace(lanzar=lanzar, abierto=abierto, vaciados=vaciados)


def _rompe(slug, contenido="rompe"):
    """Actualiza bien todo menos `slug`, que deja `contenido`."""
    return (
        f'C=nueva; [ "$3" != {slug} ] || C={contenido}\n'
        'echo $C > "$X/a.php"\n'
        'printf \'[{"name":"%s","status":"Updated"}]\\n\' "$3"\n'
    )


def _actualizados(web):
    return [linea.split()[2] for linea in web.updates()]


def _copias(web):
    return list((web.casa / "wie-backups").glob("*/manifiesto.json"))


def _manifiesto(web):
    (fichero,) = _copias(web)
    return json.loads(fichero.read_text())


def _historial(tmp_path):
    fichero = tmp_path / ".wie" / "history.jsonl"
    if not fichero.exists():
        return []
    return [json.loads(linea)["resumen"] for linea in fichero.read_text().splitlines()]


def test_todos_bien_actualiza_uno_a_uno_y_termina_la_copia(web, comando, tmp_path):
    web.pendientes(inactivos=("otro",))

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 0, r.output
    # Los inactivos primero y los temas al final.
    assert _actualizados(web) == ["otro", "akismet", "astra"]
    assert not any("--all" in orden.split() for orden in web.updates())
    assert "3 carpetas y la base de datos" in r.stdout and "3.0 MB" in r.stdout
    assert "Hechos 3, repuestos 0" in r.stdout and "wie undo ejemplo.com" in r.stdout
    manifiesto = _manifiesto(web)
    assert manifiesto["estado"] == "hecha"
    assert [e["tipo"] for e in manifiesto["elementos"]] == ["tablas", *["carpeta"] * 3]
    assert comando.vaciados == [False]
    assert comando.abierto[0]["escribe"] is True
    (resumen,) = _historial(tmp_path)
    assert "akismet 1.1" in resumen and "astra 1.1" in resumen


def test_el_segundo_falla_se_repone_y_sigue_con_el_tercero(web, comando, tmp_path):
    web.hace(_rompe("otro"))

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 2, r.output
    assert _actualizados(web) == ["akismet", "otro", "astra"]
    assert (web.leer("akismet"), web.leer("otro"), web.leer("astra", web.temas)) == (
        "nueva", "vieja", "nueva",
    )
    assert "✓ akismet 1.1" in r.stdout and "✗ otro 1.1" in r.stdout
    assert "Repuesta la 1.0" in r.stdout
    assert "Hechos 2, repuestos 1" in r.stdout
    assert "no deshace" in r.stdout.split("Hechos 2")[1]  # la base de datos
    assert "¿Restaurar" not in r.stdout
    assert _manifiesto(web)["estado"] == "hecha"
    assert "repuestos: otro" in _historial(tmp_path)[0]


@pytest.mark.parametrize("respuesta", ["n", "", None])
def test_uno_grave_para_y_ofrece_restaurar(web, comando, respuesta):
    # Deja un resto fuera de su carpeta: reponerla no basta.
    web.hace('[ "$3" != otro ] || echo rompe > "$WEB/wp-content/resto.php"\n' + _hace())

    r = comando.lanzar("todos", "s", *([] if respuesta is None else [respuesta]))

    assert r.exit_code == 2, r.output
    assert _actualizados(web) == ["akismet", "otro"]  # el tercero ni se intenta
    assert "¿Restaurar la copia?" in r.stdout
    assert "Se perderá" in r.stdout and "pedidos" in r.stdout
    assert "sin intentar 1" in r.stdout
    assert web.leer("akismet") == "nueva" and web.leer("otro") == "vieja"
    assert not (web.datos / "importado").exists()  # las tablas, solo con un sí
    assert comando.vaciados == []  # las páginas en caché pueden ser lo único que se ve
    assert "wie cache flush ejemplo.com" in r.stdout
    assert _manifiesto(web)["estado"] == "hecha"


def test_al_aceptar_se_restaura_la_copia_entera(web, comando, tmp_path):
    web.hace('[ "$3" != otro ] || echo rompe > "$WEB/wp-content/resto.php"\n' + _hace())

    r = comando.lanzar("todos", "s", "s")

    assert r.exit_code == 2, r.output
    assert web.leer("akismet") == "vieja" and web.leer("otro") == "vieja"
    assert "INSERT 1;" in (web.datos / "importado").read_text()
    assert comando.vaciados == [True]  # tablas cambiadas por debajo de WordPress
    assert _manifiesto(web)["estado"] == "deshecha"
    assert "vuelta atrás" in _historial(tmp_path)[-1]


def _grave_en_otro(web):
    web.hace('[ "$3" != otro ] || echo rompe > "$WEB/wp-content/resto.php"\n' + _hace())


def _ctrl_c_al_vaciar(monkeypatch):
    def vaciar(s, poner_prefijo=False, **otros):
        raise KeyboardInterrupt

    monkeypatch.setattr(cache, "vaciar", vaciar)


def test_ctrl_c_tras_restaurar_dice_que_ya_esta_restaurada(web, comando, monkeypatch):
    _grave_en_otro(web)
    _ctrl_c_al_vaciar(monkeypatch)

    r = comando.lanzar("todos", "s", "s")

    assert r.exit_code == 1, r.output
    assert web.leer("akismet") == "vieja" and _manifiesto(web)["estado"] == "deshecha"
    assert "ya está restaurada" in r.stderr
    assert "wie cache flush ejemplo.com" in r.stderr and "comprobar la web" in r.stderr
    # La de la vuelta completa es la que guarda las tablas que había.
    (volcado,) = (web.casa / "wie-backups").glob("*/vuelta-*/*.sql.gz")
    assert str(volcado.parent) in r.stderr
    assert "Repite la vuelta atrás" not in r.output


def test_si_restaurar_falla_y_hay_ctrl_c_al_vaciar_no_se_pierde_el_error(
    web, comando, monkeypatch
):
    _grave_en_otro(web)
    _ctrl_c_al_vaciar(monkeypatch)
    web.dato("import_mal", "")

    r = comando.lanzar("todos", "s", "s")

    assert isinstance(r.exception, WieError), r.output
    assert "no pude deshacer las tablas" in str(r.exception)
    assert undo._CACHE_SIN_VACIAR in r.stdout
    assert "Repite la vuelta atrás" not in r.output


def test_ctrl_c_sin_terminar_de_restaurar_pide_repetirla(web, comando, monkeypatch):
    def restaurar(self):
        raise KeyboardInterrupt

    _grave_en_otro(web)
    monkeypatch.setattr(undo.Copia, "restaurar", restaurar)

    r = comando.lanzar("todos", "s", "s")

    assert r.exit_code == 1, r.output
    assert "Repite la vuelta atrás con `wie undo ejemplo.com`" in r.stderr
    assert "ya está restaurada" not in r.output


def test_si_la_orden_no_termina_pide_esperar_antes_de_restaurar(web, comando):
    def cortar(ejecutar):
        ejecutar()
        return subprocess.CompletedProcess([], 255, "", "")

    web.en_la_orden(cortar)

    r = comando.lanzar("todos", "s", "n")

    assert r.exit_code == 2, r.output
    assert _actualizados(web) == ["akismet"]
    assert r.stdout.index("espera unos minutos antes de contestar") < r.stdout.index("¿Restaurar")
    assert "wie undo ejemplo.com" in r.stderr
    assert web.copia.ruta is None and _manifiesto(web)["estado"] == "en curso"
    assert comando.vaciados == []


def test_el_motivo_se_muestra_entero_con_como_volver(web, comando):
    largo = "x" * 400  # con el fallo delante, `limpio` cortaría antes de decir cómo volver
    web.hace(f'echo rompe > "$WEB/wp-content/resto.php"; echo "Error: {largo}" >&2; exit 1\n')

    r = comando.lanzar("1", "s", "n")

    assert "sigue mal" in r.stderr
    assert "Vuelve atrás con `wie undo ejemplo.com` (copia en " in r.stderr


@pytest.mark.parametrize("respuestas", [("todos", "n"), ("todos", ""), ("todos",), ("",), ()])
def test_sin_un_si_no_crea_copia_ni_cambia_nada(web, comando, tmp_path, respuestas):
    r = comando.lanzar(*respuestas)

    assert r.exit_code == 2, r.output
    assert web.updates() == []
    assert not (web.casa / "wie-backups").exists()
    assert not any(linea.startswith(("db export", "db import")) for linea in web.llamadas())
    assert comando.vaciados == [] and _historial(tmp_path) == []
    assert "no se ha cambiado nada" in r.stdout


def test_solo_los_elegidos_por_numero(web, comando):
    r = comando.lanzar("9", "a", "3, 1 3", "s")

    assert r.exit_code == 0, r.output
    assert _actualizados(web) == ["akismet", "astra"]
    assert web.leer("otro") == "vieja"
    assert r.stderr.count("del 1 al 3") == 2


def test_si_solo_hay_lo_que_no_puede_actualizar_no_pregunta(web, comando):
    web.pendientes(plugins=(), temas=(), nucleo=("la de mañana",))

    r = comando.lanzar()

    assert r.exit_code == 2, r.output
    assert "¿Cuáles?" not in r.stdout and web.updates() == []


def test_lo_que_no_se_puede_copiar_no_para_a_los_demas(web, comando):
    web.pendientes(plugins=("fantasma", "akismet"), temas=())

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 2, r.output
    assert _actualizados(web) == ["akismet"]
    assert "fantasma: sin actualizar" in r.stdout
    assert "Hechos 1, repuestos 0, sin actualizar 1" in r.stdout


# Un plugin que se queda desactivado


def test_si_se_desactiva_y_al_reponer_vuelve_queda_repuesto(web):
    web.hace(_hace("apagado"))

    r = web.actualizar()

    assert r.estado == "repuesto", r.motivo
    assert "desactivado" in r.motivo and "akismet" in r.motivo
    assert web.leer() == "vieja"


@pytest.mark.parametrize("victima", ["akismet", "otro"])
def test_si_sigue_desactivado_es_grave(web, victima):
    lista = json.dumps([_item(n, status="inactive" if n == victima else "active")
                        for n in ("akismet", "otro")])
    web.hace(f"printf '%s\\n' {shlex.quote(lista)} > \"$D/plugins\"\n" + _hace())

    r = web.actualizar()

    assert r.estado == "grave"
    assert f"desactivado: {victima}" in r.motivo and "wie undo ejemplo.com" in r.motivo
    assert web.leer() == "vieja"
    assert not any(linea.startswith("plugin activate") for linea in web.llamadas())


def test_uno_que_ya_estaba_inactivo_queda_hecho(web):
    web.pendientes(inactivos=("akismet",))

    assert web.actualizar().estado == "hecho"


def test_sin_saber_cuales_estan_activos_no_se_actualiza(web):
    web.dato("plugins", "Fatal error\n")

    with pytest.raises(WieError, match="plugins"):
        web.actualizar()

    assert web.updates() == [] and web.copia.elementos == []


# Lo que ya estaba mal y lo que empeora al final


def _curl_con(web, regla):
    web.binario("curl", web._rellenar(_CURL.replace("printf '<html>", regla + "\nprintf '<html>")))


def test_las_paginas_que_ya_fallaban_se_dicen_en_el_resumen(web, comando):
    _curl_con(web, 'case "$*" in *wp-login*) C=404;; esac')

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 2, r.output
    assert "Hechos 3" in r.stdout
    assert "Ya fallaba antes de actualizar: /wp-login.php (404)" in r.stdout


def test_si_empeora_al_final_ofrece_restaurar(web, comando, monkeypatch):
    def vaciar(s, poner_prefijo=False, **otros):
        comando.vaciados.append(poner_prefijo)
        if not poner_prefijo:  # al vaciar aparece el fallo que la caché tapaba
            (web.raiz / "wp-content" / "resto.php").write_text("rompe")
        return {"hecho": [], "avisos": [], "portada": "500"}

    monkeypatch.setattr(cache, "vaciar", vaciar)

    r = comando.lanzar("todos", "s", "s")

    assert r.exit_code == 2, r.output
    assert "Ha empeorado" in r.stdout and "¿Restaurar la copia?" in r.stdout
    assert web.leer() == "vieja" and comando.vaciados == [False, True]


def test_sin_web_con_que_comparar_no_hace_ni_la_copia(web, comando):
    (web.raiz / "wp-content" / "resto.php").write_text("rompe fatal")

    r = comando.lanzar("todos", "s")

    assert r.exit_code != 0
    assert web.updates() == [] and not (web.casa / "wie-backups").exists()


def test_ctrl_c_a_medias_apunta_y_dice_como_volver(web, comando, tmp_path):
    def interrumpir(ejecutar):
        ejecutar()
        raise KeyboardInterrupt

    web.en_la_orden(interrumpir)

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 1, r.output
    assert _actualizados(web) == ["akismet"]
    assert "wie undo ejemplo.com" in r.stderr
    assert "interrumpido" in _historial(tmp_path)[0]
    assert _manifiesto(web)["estado"] == "en curso"


# Abrir el sitio


def test_en_un_multisitio_no_actualiza_pero_json_lista(monkeypatch, falso):
    falso.responde(plugins=_lista(_item("akismet")))
    reglas = [*_reglas_php(), *_reglas_de_abrir(multisitio=True)]

    for args, codigo in (([], 1), (["--json"], 0)):
        remoto, _ = _simular_ssh(monkeypatch, reglas)
        falso.enchufar(remoto)
        r = runner.invoke(app, ["update", "u@vps", "ejemplo.com", *args], input="todos\ns\n")

        assert r.exit_code == codigo, r.output
    assert not any("plugin update" in orden for orden in falso.llamadas())


# --- WordPress y las bases de datos de plugins (E4-T4) ------------------------

_INSTALA_72 = "core update --version=7.2 --force --skip-plugins --skip-themes"
_REPONE_68 = "core update --version=6.8 --force --skip-plugins --skip-themes"
_UPDATE_DB = "core update-db --skip-plugins --skip-themes"
_SOLTAR = "option delete core_updater.lock --skip-plugins --skip-themes"
# La 7.2 rompe la web; cualquier otra, no.
_CORE_ROMPE = _CORE + '[ "$V" != 7.2 ] || echo rompe > "$WEB/wp-content/nucleo.php"\n'


def _core(web):
    """Las órdenes que escriben en WordPress, en orden."""
    return [l for l in web.llamadas() if l.split()[:2] in (["core", "update"], ["core", "update-db"])]


def _version(web):
    return (web.datos / "core_version").read_text().strip()


def _solo_core(web, **cambios):
    web.pendientes(plugins=(), temas=(), nucleo=("7.2",), **cambios)


def _actualizar_core(web, antes=None):
    pendiente = update.Pendiente("core", "core", "WordPress", "6.8", "7.2")
    antes = antes or snapshot.tomar(web.s)
    web.copia.tablas(None)
    return update.actualizar_core(web.s, web.copia, pendiente, antes)


def test_wordpress_se_actualiza_el_ultimo(web, comando, tmp_path):
    web.pendientes(nucleo=("7.2",), inactivos=("otro",))

    r = comando.lanzar("4, 1, 2, 3", "s")

    assert r.exit_code == 0, r.output
    cambios = [l for l in web.llamadas() if l.split()[1:2] in (["update"], ["update-db"])]
    assert [l.split()[:3] for l in cambios[:3]] == [
        ["plugin", "update", "otro"], ["plugin", "update", "akismet"], ["theme", "update", "astra"],
    ]
    assert cambios[3:] == [_INSTALA_72, "core update-db --skip-plugins --skip-themes"]
    assert "✓ WordPress 7.2" in r.stdout and "Hechos 4, repuestos 0" in r.stdout
    assert "3 carpetas y la base de datos" in r.stdout
    assert "wp core update --version=6.8 --force" in r.stdout  # `wie undo` no la devuelve
    assert "core 7.2" in _historial(tmp_path)[0]
    assert _manifiesto(web)["estado"] == "hecha"


def test_solo_wordpress_copia_solo_la_base_de_datos(web, comando):
    _solo_core(web)

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 0, r.output
    assert "Copia: la base de datos (3.0 MB)" in r.stdout
    assert [e["tipo"] for e in _manifiesto(web)["elementos"]] == ["tablas"]
    assert _version(web) == "7.2"
    assert not any("elementor" in l or l.startswith("wc ") for l in web.llamadas())


def test_si_wordpress_rompe_la_web_reinstala_la_anterior(web, comando, tmp_path):
    _solo_core(web)
    web.dato("core_actualizar", _CORE_ROMPE)

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 2, r.output
    # `core update` ya puede haber migrado la base: se ajusta tras reinstalar.
    assert _core(web) == [_INSTALA_72, _REPONE_68, _UPDATE_DB]
    assert "base de datos puede haber cambiado" in r.stdout
    assert "`wie undo ejemplo.com` repone las tablas" in r.stdout
    assert _version(web) == "6.8"
    assert "✗ WordPress 7.2" in r.stdout and "Repuesta la 6.8" in r.stdout
    assert "responde 500" in r.stdout
    assert "¿Restaurar" not in r.stdout
    assert "repuestos: core" in _historial(tmp_path)[0]


def test_si_rompe_al_actualizar_la_base_reinstala_y_la_vuelve_a_ajustar(web):
    web.dato("core_bd", '[ "$(cat "$D/core_version")" != 7.2 ] || '
             'echo rompe > "$WEB/wp-content/nucleo.php"\n')

    r = _actualizar_core(web)

    assert r.estado == "repuesto", r.motivo
    assert _core(web) == [_INSTALA_72, _UPDATE_DB, _REPONE_68, _UPDATE_DB]
    assert "base de datos" in r.motivo and "wie undo ejemplo.com" in r.motivo
    assert not (web.datos / "importado").exists()  # las tablas, solo si se pide


def test_si_update_db_falla_no_queda_hecho(web):
    web.dato("core_bd", '[ "$(cat "$D/core_version")" != 7.2 ] || { echo "Error: x" >&2; exit 1; }\n')

    r = _actualizar_core(web)

    assert r.estado == "repuesto", r.motivo
    assert "update-db" in r.motivo and _version(web) == "6.8"


@pytest.mark.parametrize("accion", [
    'echo "Success: WordPress is up to date."\n',  # dice que bien y no cambia
    _CORE + "exit 1\n",
    "exit 1\n",
])
def test_wordpress_no_queda_hecho_sin_comprobarlo(web, accion):
    web.dato("core_actualizar", f'if [ "$V" = 7.2 ]; then\n{accion}else\n{_CORE}fi\n')

    r = _actualizar_core(web)

    assert r.estado == "repuesto" and r.motivo
    assert _core(web) == [_INSTALA_72, _REPONE_68, _UPDATE_DB] and _version(web) == "6.8"


_NO_VERIFICA = (
    'echo "Warning: File doesn\'t verify against checksum: wp-includes/load.php" >&2; exit 1\n'
)


def test_ficheros_que_no_verifican_reinstalan_la_anterior(web):
    web.dato("sumas", f'if [ "$(cat "$D/core_version")" = 7.2 ]; then {_NO_VERIFICA}fi\n')

    r = _actualizar_core(web)

    assert r.estado == "repuesto", r.motivo
    assert "oficiales" in r.motivo and _version(web) == "6.8"


def test_si_la_anterior_tampoco_verifica_es_grave(web):
    web.dato("sumas", _NO_VERIFICA)

    r = _actualizar_core(web)

    assert r.estado == "grave" and "oficiales" in r.motivo


def test_sin_sumas_oficiales_se_avisa_y_no_se_reinstala(web, capsys):
    web.dato("sumas", 'echo "Error: Couldn\'t get checksums from WordPress.org." >&2; exit 1\n')

    r = _actualizar_core(web)

    assert r.estado == "hecho", r.motivo
    assert _REPONE_68 not in _core(web)
    assert "no pude comprobar" in capsys.readouterr().out.lower()


def test_si_no_se_puede_reinstalar_es_grave_y_dice_como(web):
    web.dato("core_actualizar", f'if [ "$V" != 7.2 ]; then exit 255; fi\n{_CORE_ROMPE}')

    r = _actualizar_core(web)

    assert r.estado == "grave" and not r.en_marcha
    assert "wp core update --version=6.8 --force" in r.motivo
    assert "wie undo ejemplo.com" in r.motivo


@pytest.mark.parametrize("orden", [_INSTALA_72, "core update-db", _REPONE_68])
def test_con_una_orden_de_wordpress_sin_terminar_no_se_reinstala_encima(web, orden):
    if orden == _REPONE_68:
        web.dato("core_actualizar", _CORE_ROMPE)
    ejecutar = web.s.remoto.run
    lanzados = []
    marca = "core update --version=6.8" if orden == _REPONE_68 else (
        "core update --version=7.2" if orden == _INSTALA_72 else orden
    )

    def run(script, **kwargs):
        lanzados.append(script)
        if marca in script:
            ejecutar(script, **kwargs)  # allí sigue
            return subprocess.CompletedProcess([], 255, "", "")
        return ejecutar(script, **kwargs)

    antes = snapshot.tomar(web.s)
    web.s.remoto.run = run

    r = _actualizar_core(web, antes)

    assert r.estado == "grave" and r.en_marcha
    assert "wp core update --version=6.8 --force" in r.motivo
    assert [marca in s for s in lanzados].index(True) == max(
        i for i, s in enumerate(lanzados) if "core update" in s
    )


@pytest.mark.parametrize("version, motivo", [
    ("7.2", "ya está en"), ("7.3", "ya está en"), ("", "versión"), ("basura", "versión"),
])
def test_sin_version_de_partida_clara_no_se_toca_wordpress(web, version, motivo):
    web.dato("core_version", version + "\n")

    with pytest.raises(WieError, match=motivo):
        _actualizar_core(web)

    assert _core(web) == []


def test_con_mantenimiento_no_se_toca_wordpress(web):
    antes = snapshot.tomar(web.s)
    (web.raiz / ".maintenance").write_text("<?php")

    with pytest.raises(WieError, match="maintenance"):
        _actualizar_core(web, antes)

    assert _core(web) == [] and (web.raiz / ".maintenance").exists()


def test_ctrl_c_actualizando_wordpress_dice_como_volver(web, capsys):
    ejecutar = web.s.remoto.run

    def run(script, **kwargs):
        if "core update --version" in script:
            raise KeyboardInterrupt
        return ejecutar(script, **kwargs)

    antes = snapshot.tomar(web.s)
    web.s.remoto.run = run

    with pytest.raises(KeyboardInterrupt):
        _actualizar_core(web, antes)

    dicho = capsys.readouterr().err
    assert "wp core update --version=6.8 --force" in dicho
    assert "wie undo ejemplo.com" in dicho and web.copia.ruta in dicho


def test_si_empeora_al_final_avisa_de_que_la_copia_no_trae_wordpress(web, comando, monkeypatch):
    def vaciar(s, poner_prefijo=False, **otros):
        if not poner_prefijo:
            (web.raiz / "wp-content" / "resto.php").write_text("rompe")
        return {"hecho": [], "avisos": [], "portada": "500"}

    monkeypatch.setattr(cache, "vaciar", vaciar)
    _solo_core(web)

    r = comando.lanzar("todos", "s", "n")

    assert r.exit_code == 2, r.output
    antes_de_preguntar = r.stdout.split("¿Restaurar")[0].split("Ha empeorado", 1)[1]
    assert "wp core update --version=6.8 --force" in antes_de_preguntar


# Las bases de datos de Elementor y WooCommerce


def _con_plugins(web, *nombres, **cambios):
    for nombre in nombres:
        (web.plugins / nombre).mkdir(exist_ok=True)
        (web.plugins / nombre / "a.php").write_text("vieja\n")
    web.pendientes(plugins=nombres, temas=(), **cambios)


def _bases(web):
    return [l for l in web.llamadas() if l.split()[0] in ("elementor", "wc")]


def test_elementor_y_woocommerce_actualizados_actualizan_su_base(web, comando):
    _con_plugins(web, "elementor", "woocommerce", nucleo=("7.2",))

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 0, r.output
    assert _bases(web) == ["elementor update db", "wc update"]
    # Al final, con WordPress ya actualizado.
    llamadas = web.llamadas()
    assert llamadas.index(_INSTALA_72) < llamadas.index("elementor update db")


@pytest.mark.parametrize("caso", ["sin elegir", "repuesto", "inactivo"])
def test_sin_actualizar_elementor_no_se_toca_su_base(web, comando, caso):
    _con_plugins(web, "elementor", "akismet",
                 inactivos=("elementor",) if caso == "inactivo" else ())
    if caso == "repuesto":
        web.hace(_rompe("elementor"))

    r = comando.lanzar("2" if caso == "sin elegir" else "todos", "s")

    assert r.exit_code == (2 if caso == "repuesto" else 0), r.output
    assert _bases(web) == []
    if caso == "inactivo":
        assert "wp elementor update db" in r.stdout


def test_con_uno_grave_no_se_tocan_las_bases(web, comando):
    _con_plugins(web, "elementor", "akismet", inactivos=("elementor",))
    web.pendientes(plugins=("elementor", "akismet"), temas=())
    web.hace('[ "$3" != akismet ] || echo rompe > "$WEB/wp-content/resto.php"\n' + _hace())

    r = comando.lanzar("todos", "s", "n")

    assert r.exit_code == 2, r.output
    assert _actualizados(web) == ["elementor", "akismet"]
    assert _bases(web) == []
    assert "wp elementor update db" in r.stdout


def test_si_falla_la_base_de_elementor_se_dice(web, comando):
    _con_plugins(web, "elementor")
    web.dato("bd_plugin", 'echo "Error: no" >&2; exit 1\n')

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 2, r.output
    assert "wp elementor update db" in r.stdout and "Error: no" in r.stdout


def test_si_la_base_no_termina_la_copia_queda_en_curso(web, comando):
    _con_plugins(web, "elementor")
    ejecutar = web.s.remoto.run

    def run(script, **kwargs):
        if "wpx elementor update db" in script:
            return subprocess.CompletedProcess([], 255, "", "")
        return ejecutar(script, **kwargs)

    web.s.remoto.run = run

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 2, r.output
    assert "puede seguir en marcha" in r.stdout
    assert _manifiesto(web)["estado"] == "en curso"


def test_ctrl_c_en_la_base_dice_como_volver(web, comando, tmp_path):
    _con_plugins(web, "elementor", nucleo=("7.2",))
    ejecutar = web.s.remoto.run

    def run(script, **kwargs):
        if "wpx elementor update db" in script:
            raise KeyboardInterrupt
        return ejecutar(script, **kwargs)

    web.s.remoto.run = run

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 1, r.output
    assert "wie undo ejemplo.com" in r.stderr
    assert "wp core update --version=6.8 --force" in r.stderr
    assert "interrumpido" in _historial(tmp_path)[0]
    assert _manifiesto(web)["estado"] == "en curso"


# El cerrojo de WordPress: si `core update` muere a medias, queda 15 minutos

_OTRA = 'echo "Error: Another update is currently in progress." >&2; exit 1'
# Con el cerrojo puesto, WordPress no instala nada.
_RESPETA_CERROJO = f'[ ! -e "$D/cerrojo" ] || {{ {_OTRA}; }}\n'


@pytest.mark.parametrize("codigo", [124, 137, 255])
def test_si_core_update_muere_se_suelta_su_cerrojo_y_se_reinstala(web, codigo):
    web.dato("core_actualizar", (
        'if [ "$V" = 7.2 ]; then date +%s > "$D/cerrojo"; : > "$D/mezclados"\n'
        f'echo rompe > "$WEB/wp-content/nucleo.php"; exit {codigo}; fi\n'
        f'{_RESPETA_CERROJO}rm -f "$D/mezclados"\n{_CORE}'
    ))
    web.dato("sumas", f'if [ -e "$D/mezclados" ]; then {_NO_VERIFICA}fi\n')

    r = _actualizar_core(web)

    assert r.estado == "repuesto", r.motivo
    assert _version(web) == "6.8" and not (web.datos / "mezclados").exists()
    llamadas = web.llamadas()
    assert llamadas.index(_INSTALA_72) < llamadas.index(_SOLTAR) < llamadas.index(_REPONE_68)


def test_el_reintento_con_mas_memoria_no_tropieza_con_su_cerrojo(web):
    web.binario("php", '#!/bin/sh\nshift 2\nMEM=1 exec "$@"\n')
    web.dato("core_actualizar", (
        f'{_RESPETA_CERROJO}if [ -z "$MEM" ]; then date +%s > "$D/cerrojo"\n'
        'echo "PHP Fatal error: Allowed memory size of 1 bytes" >&2; exit 255; fi\n' + _CORE
    ))

    r = _actualizar_core(web)

    assert r.estado == "hecho", r.motivo
    assert _core(web) == [_INSTALA_72, _INSTALA_72, _UPDATE_DB]


def test_el_cerrojo_de_otro_proceso_no_se_borra(web):
    web.dato("core_actualizar", f'date +%s > "$D/cerrojo"; {_OTRA}\n')

    r = _actualizar_core(web)

    assert (web.datos / "cerrojo").exists() and _SOLTAR not in web.llamadas()
    assert "Another update" in r.motivo


def test_con_una_actualizacion_de_wordpress_en_marcha_no_se_toca(web):
    antes = snapshot.tomar(web.s)
    web.dato("cerrojo", f"{int(time.time()) - 60}\n")

    with pytest.raises(WieError, match="core_updater.lock"):
        _actualizar_core(web, antes)

    assert _core(web) == [] and (web.datos / "cerrojo").exists()


def test_un_cerrojo_caducado_no_estorba(web):
    web.dato("cerrojo", f"{int(time.time()) - 3600}\n")

    assert _actualizar_core(web).estado == "hecho"


def test_como_volver_dice_como_quitar_el_cerrojo(web):
    web.dato("core_actualizar", f'if [ "$V" != 7.2 ]; then exit 1; fi\n{_CORE_ROMPE}')

    r = _actualizar_core(web)

    assert r.estado == "grave"
    assert "Another update is currently in progress" in r.motivo
    assert "wp option delete core_updater.lock" in r.motivo


def test_las_ordenes_de_wordpress_tienen_un_limite_largo(web, comando):
    _con_plugins(web, "elementor", "woocommerce", nucleo=("7.2",))
    web.binario("timeout", '#!/bin/sh\nshift 3\nexec "$@"\n')
    ejecutar = web.s.remoto.run
    lanzados = []

    def run(script, **kwargs):
        lanzados.append((script, kwargs.get("timeout")))
        return ejecutar(script, **kwargs)

    web.s.remoto.run = run

    r = comando.lanzar("todos", "s")

    assert r.exit_code == 0, r.output
    for marca in ("core update --version=7.2", "core update-db", "wpx elementor update db",
                  "wpx wc update"):
        ((script, espera),) = [x for x in lanzados if marca in x[0]]
        assert 'L="timeout -k 5 1800"' in script and espera > 1800, marca


# --- Opciones: --only, --minor y --version (E4-T5) ----------------------------


def _instalados(web):
    return [linea for linea in web.llamadas() if linea.split()[1:2] == ["install"]]


def _sin_cambios(web):
    return web.updates() == [] and _instalados(web) == [] and not (web.casa / "wie-backups").exists()


# Criterio 1: --version pide exactamente un --only


@pytest.mark.parametrize("args", [
    ["--version", "1.0"],
    ["--only", "akismet,otro", "--version", "1.0"],
    ["--only", "akismet", "--only", "otro", "--version", "1.0"],
    ["--only", " , ", "--version", "1.0"],
])
@pytest.mark.parametrize("salida", [[], ["--json"]])
def test_version_sin_exactamente_un_only_sale_con_1(web, comando, args, salida):
    r = comando.lanzar("todos", "s", args=[*args, *salida])

    assert r.exit_code == 1, r.output
    assert comando.abierto == [] and web.llamadas() == [] and _sin_cambios(web)  # ni conecta
    if salida:
        datos = json.loads(r.stdout)
        assert datos["command"] == "update" and "--only" in datos["error"]
    else:
        assert "--only" in r.stderr


@pytest.mark.parametrize("args, frase", [
    (["--only", ""], "--only"),  # sin nombres no es «todo»
    (["--only", ",,"], "--only"),
    (["--only", "akismet", "--version", "--all"], "--version"),
    (["--only", "akismet", "--version", "1.0; rm -rf /"], "--version"),
    (["--only", "akismet", "--version", ""], "--version"),
    (["--only", "akismet", "--version", "1.0", "--minor"], "--minor"),
])
def test_opciones_que_no_cuadran_salen_con_1(web, comando, args, frase):
    r = comando.lanzar("todos", "s", args=args)

    assert r.exit_code == 1, r.output
    assert comando.abierto == [] and frase in r.stderr


# Criterio 2: --minor


def test_minor_deja_fuera_las_versiones_mayores(falso):
    falso.responde(
        plugins=_lista(
            _item("mayor", version="5.3", update_version="6.0"),
            _item("parche", version="5.3", update_version="5.3.4"),
            _item("rama", version="5.3.1", update_version="5.4"),
            _item("ceros", version="5", update_version="5.0.2"),
            _item("sin-version", version="", update_version="1.0"),
            _item("rara", version="5.3", update_version="la nueva"),
        ),
        temas=_lista(_item("astra", version="4.0", update_version="5.0")),
    )

    lista = update.pendientes(_sitio(falso), menores=True)

    assert [p.slug for p in lista] == ["parche", "ceros"]


def test_minor_dice_lo_que_deja_fuera(monkeypatch, falso):
    falso.responde(plugins=_lista(_item("mayor", version="5.3", update_version="6.0")))

    r = _wie(monkeypatch, falso, "--minor")

    assert r.exit_code == 0, r.output
    assert "mayor 5.3 → 6.0" in r.stderr and "--minor" in r.stderr
    assert "Todo al día" not in r.stdout and "¿Cuáles?" not in r.stdout


@pytest.mark.parametrize("ofrece, elegida", [
    (["7.2", "6.8.3", "6.9"], ["6.8.3"]),  # la mayor de su rama, no la mayor de todas
    (["7.2"], []),
    (["la de mañana"], []),
])
def test_minor_con_wordpress_se_queda_en_su_rama(falso, ofrece, elegida):
    falso.responde(nucleo=(json.dumps([{"version": v} for v in ofrece]), "", 0))

    lista = update.pendientes(_sitio(falso), menores=True)

    assert [p.nueva for p in lista] == elegida
    assert all(p.tipo == "core" and not p.salta for p in lista)


def test_minor_solo_actualiza_lo_menor(web, comando):
    web.dato("plugins", json.dumps([
        _item("akismet", version="5.3", update_version="6.0", requires_php=""),
        _item("otro", version="5.3", update_version="5.3.4", requires_php=""),
    ]))
    web.dato("temas", "")

    r = comando.lanzar("todos", "s", args=["--minor"])

    assert r.exit_code == 0, r.output
    assert _actualizados(web) == ["otro"] and web.leer() == "vieja"


# Criterio 3: --only con algo que no está instalado


@pytest.mark.parametrize("nombres", ["fantasma", "akismet,fantasma", "core,fantasma", "Akismet"])
@pytest.mark.parametrize("salida", [[], ["--json"]])
def test_only_con_algo_sin_instalar_lo_dice_y_no_cambia_nada(monkeypatch, falso, nombres, salida):
    falso.responde(
        plugins=_lista(_item("akismet")),
        nucleo=(json.dumps([{"version": "7.2"}]), "", 0),
    )

    r = _wie(monkeypatch, falso, "--only", nombres, *salida)

    assert r.exit_code == 1, r.output
    mensaje = json.loads(r.stdout)["error"] if salida else r.stderr
    assert "no está instalado" in mensaje
    assert ("fantasma" in mensaje) or nombres == "Akismet"
    assert "¿Cuáles?" not in r.stdout
    for orden in [*falso.llamadas(), *falso.scripts]:
        assert " update akismet" not in orden and "db export" not in orden


def test_only_actualiza_solo_los_nombrados(web, comando):
    web.pendientes(nucleo=("7.2",))

    r = comando.lanzar("todos", "s", args=["--only", "otro, astra"])

    assert r.exit_code == 0, r.output
    assert _actualizados(web) == ["otro", "astra"]
    assert web.leer() == "vieja" and _version(web) == "6.8"
    assert "akismet" not in r.stdout


def test_only_core_actualiza_solo_wordpress(web, comando):
    web.pendientes(nucleo=("7.2",))

    r = comando.lanzar("todos", "s", args=["--only", "core"])

    assert r.exit_code == 0, r.output
    assert _version(web) == "7.2"
    assert not any(linea.startswith(("plugin update", "theme update")) for linea in web.llamadas())


def test_only_sin_nada_pendiente_lo_dice(monkeypatch, falso):
    falso.responde(
        plugins=_lista(_item("akismet", update="none"), _item("otro")),
        nucleo=(json.dumps([{"version": "7.2"}]), "", 0),
    )

    r = _wie(monkeypatch, falso, "--only", "akismet")

    assert r.exit_code == 0, r.output
    assert "akismet" in r.stderr and "Nada que actualizar" in r.stdout
    assert "Todo al día" not in r.stdout and "¿Cuáles?" not in r.stdout


def test_json_con_only_lista_solo_eso(monkeypatch, falso):
    falso.responde(plugins=_lista(_item("akismet"), _item("otro")))

    r = _wie(monkeypatch, falso, "--only", "otro", "--json")

    assert r.exit_code == 0, r.output
    assert [p["slug"] for p in json.loads(r.stdout)["pendientes"]] == ["otro"]


# --version


@pytest.mark.parametrize("tipo, slug, pedida", [
    ("plugin", "akismet", "0.9"),  # bajar
    ("plugin", "otro", "2.0"),
    ("theme", "astra", "0.9"),
])
def test_version_instala_esa_version_sin_preguntar_cuales(web, comando, tipo, slug, pedida):
    web.pendientes(plugins=("akismet", "otro"))

    r = comando.lanzar("s", args=["--only", slug, "--version", pedida])

    assert r.exit_code == 0, r.output
    assert _instalados(web) == [f"{tipo} install {slug} --version={pedida} --force"]
    assert web.updates() == [] and "¿Cuáles?" not in r.stdout
    carpeta = web.plugins if tipo == "plugin" else web.temas
    assert web.leer(slug, carpeta) == "pedida"
    assert f"1.0 → {pedida}" in r.stdout and "wordpress.org" in r.stdout
    assert ("anterior" in r.stdout) == (pedida == "0.9")


def test_version_sirve_aunque_no_haya_nada_pendiente(web, comando):
    web.dato("plugins", json.dumps([_item("akismet", update="none", update_version="")]))

    r = comando.lanzar("s", args=["--only", "akismet", "--version", "0.9"])

    assert r.exit_code == 0, r.output
    assert _instalados(web) == ["plugin install akismet --version=0.9 --force"]


@pytest.mark.parametrize("instalar", [
    _instala(version="1.0"),  # dice que bien y no cambia
    _instala(codigo=1),
    "exit 1\n",
    'echo "Success: ok"\n',  # no se puede saber qué ha quedado
    _instala("rompe"),
])
def test_version_que_no_queda_bien_se_repone(web, comando, instalar):
    web.dato("instalar", instalar)

    r = comando.lanzar("s", args=["--only", "akismet", "--version", "0.9"])

    assert r.exit_code == 2, r.output
    assert web.leer() == "vieja"
    assert "Repuesta la 1.0" in r.stdout


def test_version_con_un_no_no_cambia_nada(web, comando):
    r = comando.lanzar("n", args=["--only", "akismet", "--version", "0.9"])

    assert r.exit_code == 2, r.output
    assert _sin_cambios(web)


@pytest.mark.parametrize("nombre", ["akismet", "core"])
def test_version_que_ya_esta_no_toca_nada(web, comando, nombre):
    r = comando.lanzar(args=["--only", nombre, "--version", "6.8" if nombre == "core" else "1.0"])

    assert r.exit_code == 0, r.output
    assert "ya está en" in r.stdout and _sin_cambios(web)


def test_version_de_algo_sin_instalar(monkeypatch, falso):
    r = _wie(monkeypatch, falso, "--only", "fantasma", "--version", "1.0")

    assert r.exit_code == 1, r.output
    assert "no está instalado" in r.stderr


def test_version_de_un_nombre_que_es_plugin_y_tema(monkeypatch, falso):
    falso.responde(plugins=_lista(_item("astra")), temas=_lista(_item("astra")))

    r = _wie(monkeypatch, falso, "--only", "astra", "--version", "2.0")

    assert r.exit_code == 1, r.output
    assert "plugin" in r.stderr and "tema" in r.stderr


@pytest.mark.parametrize("estado", ["must-use", "dropin"])
def test_version_de_un_must_use_o_un_drop_in_se_salta(monkeypatch, falso, estado):
    falso.responde(plugins=_lista(_item("cargador", status=estado, update="none")))

    r = _wie(monkeypatch, falso, "--only", "cargador", "--version", "2.0")

    assert r.exit_code == 2, r.output
    assert "se salta" in r.stdout and "¿Actualizar?" not in r.stdout


def test_version_respeta_el_control_de_versiones_de_su_carpeta(monkeypatch, falso):
    (falso.plugins / "akismet" / ".git").mkdir(parents=True)
    falso.responde(plugins=_lista(_item("akismet")))

    r = _wie(monkeypatch, falso, "--only", "akismet", "--version", "2.0")

    assert r.exit_code == 2, r.output
    assert "su carpeta tiene .git" in r.stdout


def test_json_con_version_no_instala(monkeypatch, falso):
    falso.responde(plugins=_lista(_item("akismet", update="none", update_version="")))

    r = _wie(monkeypatch, falso, "--only", "akismet", "--version", "2.0", "--json")

    assert r.exit_code == 0, r.output
    (p,) = json.loads(r.stdout)["pendientes"]
    assert (p["slug"], p["ahora"], p["nueva"]) == ("akismet", "1.0", "2.0")
    assert not any("install" in linea for linea in falso.llamadas())


def test_version_de_un_plugin_de_un_solo_fichero_no_se_toca(web, comando):
    # «hello» en wordpress.org es otro plugin: se instalaría uno distinto al lado.
    (web.plugins / "hello.php").write_text("<?php\n")
    web.pendientes(plugins=("hello",), temas=())

    r = comando.lanzar("s", args=["--only", "hello", "--version", "1.6"])

    assert r.exit_code == 2, r.output
    assert _instalados(web) == [] and "un solo fichero" in r.stdout


def test_version_baja_wordpress(web, comando):
    r = comando.lanzar("s", args=["--only", "core", "--version", "6.7.2"])

    assert r.exit_code == 0, r.output
    assert _core(web)[0] == "core update --version=6.7.2 --force --skip-plugins --skip-themes"
    assert _version(web) == "6.7.2" and "anterior" in r.stdout


def test_si_bajar_wordpress_rompe_la_web_vuelve_a_la_que_habia(web, comando):
    web.dato("core_actualizar", _CORE + '[ "$V" != 6.7 ] || echo rompe > "$WEB/wp-content/nucleo.php"\n')

    r = comando.lanzar("s", args=["--only", "core", "--version", "6.7"])

    assert r.exit_code == 2, r.output
    assert _version(web) == "6.8" and "Repuesta la 6.8" in r.stdout


@pytest.mark.parametrize("pedida, ajusta", [("0.9", False), ("2.0", True)])
def test_al_bajar_no_se_actualiza_la_base_del_plugin(web, comando, pedida, ajusta):
    _con_plugins(web, "elementor")

    r = comando.lanzar("s", args=["--only", "elementor", "--version", pedida])

    assert r.exit_code == 0, r.output
    assert any(l.startswith("elementor update db") for l in web.llamadas()) == ajusta
