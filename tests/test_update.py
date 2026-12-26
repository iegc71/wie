"""`wie update`: nada se conecta; los scripts del listado se ejecutan en un `sh` local.

`wp` es un script falso que contesta como WP-CLI.
"""

import json
import shutil
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falsos import sitio_falso  # antes que wie.update
from test_session import _reglas as _reglas_de_abrir, _simular_ssh
import wie.update as update
from wie.cli import app
from wie.inspectors import php, wordpress
from wie.session import WieError

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="ejecuta los scripts con sh")

runner = CliRunner()


@pytest.fixture(autouse=True)
def sin_red(monkeypatch):
    def urlopen(peticion, timeout=None):
        raise urllib.error.URLError("sin red")

    monkeypatch.setattr(php.urllib.request, "urlopen", urlopen)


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

    assert r.exit_code == 0, r.output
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
    assert r.exit_code == 0, r.output
    assert "exige PHP 8.2 y el sitio usa 8.1: se salta" in r.stdout


@pytest.mark.parametrize("fallo", ["tiempo", (255, "", ""), (0, "WIE\tfin\tok\n", "")])
def test_sin_saber_el_php_se_avisa(monkeypatch, falso, fallo):
    falso.responde(plugins=_lista(_item(requires_php="8.9")))

    r = _wie(monkeypatch, falso, cortar=lambda script: fallo if "BLOQUES=" in script else None)

    assert r.exit_code == 0, r.output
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
    assert r.exit_code == 0, r.output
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

    assert r.exit_code == 0, r.output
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
