"""Abrir un sitio: nada se conecta a un servidor."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from falsos import RemotoFalso, respuestas, sitio_falso  # antes que wie.session
import wie.importar as im
import wie.session as session

_SITIO = "/var/www/ejemplo.com/htdocs"
_CANDIDATO = f"CANDIDATE\t{_SITIO}\t/var/www/ejemplo.com/wp-config.php\t6.8\n"
_PERMISOS = (
    "WIE\towner\twww-data\nWIE\tgroup\twww-data\nWIE\tme\tdeploy\n"
    "WIE\tsudo_owner\tyes\nWIE\tsudo_root\tyes\nWIE\two\tyes\n"
)
_INFO = (
    "WIE\twpbin\t/usr/bin/wp\nWIE\twp_version\t6.8\nWIE\ttar_gzip\tyes\n"
    "WIE\troot_writable\tyes\nWIE\tconfig_writable\tyes\n"
)


# Lo que se mira del dueño antes de ejecutar WordPress.
_DUENO = "WIE\tuid\t33\nWIE\thome\t/var/www\nWIE\trunuser\tyes\n"
_DE_ROOT = _PERMISOS.replace("WIE\tme\tdeploy", "WIE\tme\troot").replace(
    "WIE\tsudo_owner\tyes", "WIE\tsudo_owner\tno"
)


_SIN_CONSTANTE = "Error: The constant 'MULTISITE' is not defined in the 'wp-config.php' file.\n"


def _reglas(*, multisitio=False, permisos=_PERMISOS, info=_INFO, candidatos=_CANDIDATO,
            constante=(1, _SIN_CONSTANTE), dueno=_DUENO):
    return [
        ("CANDIDATE", 0, candidatos),
        ("sudo_owner=", 0, permisos),
        ("id -u -- ", 0, dueno),
        ("prefix_line", 0, info),
        ("is-installed --network", 0 if multisitio else 1, ""),
        ("config get MULTISITE", *constante),
    ]


def _simular_ssh(monkeypatch, reglas):
    """Sustituye la conexión. Devuelve el remoto y la lista de conexiones cerradas."""
    remoto = RemotoFalso(reglas)
    cerradas = []
    monkeypatch.setattr(session, "_Remoto", lambda servidor, opciones: remoto)
    monkeypatch.setattr(session, "_conectar", lambda *a, **k: None)
    monkeypatch.setattr(session, "_close_control_master", lambda control, servidor: cerradas.append(servidor))
    monkeypatch.setattr(session, "_ip_del_servidor", lambda servidor: "203.0.113.10")
    return remoto, cerradas


def _abrir(servidor="u@vps", sitio="ejemplo.com", *, as_json=False, escribe=False, identity=None):
    return session.abrir_sitio(
        servidor, sitio, identity, None, comando="prueba", as_json=as_json, escribe=escribe
    )


def test_abrir_sitio_entrega_el_sitio_y_cierra(monkeypatch):
    remoto, cerradas = _simular_ssh(monkeypatch, _reglas())
    with _abrir() as s:
        assert s.remoto is remoto
        assert (s.servidor, s.dominio, s.ip) == ("u@vps", "ejemplo.com", "203.0.113.10")
        assert s.info["wp_version"] == "6.8" and s.permisos["me"] == "deploy"
        assert s.wordops is True and s.root is True
        assert cerradas == []
    assert cerradas == ["u@vps"]
    assert "--skip-plugins --skip-themes" in remoto.llamadas[-1][0]


def test_entrando_como_root_el_sitio_se_abre_con_runuser(monkeypatch):
    remoto, _ = _simular_ssh(monkeypatch, _reglas(permisos=_DE_ROOT))
    with _abrir() as s:
        assert (s.remoto.modo, s.remoto.home, s.root) == ("runuser", "/var/www", True)
    assert "ALLOWROOT=\n" in remoto.cabecera()


@pytest.mark.parametrize("escribe", [False, True])
@pytest.mark.parametrize("dueno, motivo", [
    ("WIE\tuid\t0\nWIE\thome\t/root\nWIE\trunuser\tyes\n", "uid 0"),
    ("WIE\tuid\t33\nWIE\thome\t/var/www\n", "falta runuser"),
])
def test_tambien_los_que_solo_miran_se_niegan(monkeypatch, capsys, dueno, motivo, escribe):
    remoto, cerradas = _simular_ssh(monkeypatch, _reglas(permisos=_DE_ROOT, dueno=dueno))
    with pytest.raises(typer.Exit) as salida:
        with _abrir(as_json=True, escribe=escribe):
            pytest.fail("ha abierto el sitio")
    _comprobar_error_json(capsys, salida, motivo)
    assert cerradas == ["u@vps"]
    assert not any("prefix_line" in x or "wpx " in x for x, _ in remoto.llamadas)


def test_sin_wo_ni_root(monkeypatch):
    permisos = "WIE\towner\tu\nWIE\tgroup\tu\nWIE\tme\tu\nWIE\tsudo_root\tno\nWIE\two\tno\n"
    _simular_ssh(monkeypatch, _reglas(permisos=permisos))
    with _abrir() as s:
        assert s.wordops is False and s.root is False


@pytest.mark.parametrize("as_json", [False, True])
def test_multisitio_con_escribe_sale_sin_ejecutar_nada_mas(monkeypatch, capsys, as_json):
    remoto, cerradas = _simular_ssh(monkeypatch, _reglas(multisitio=True))
    ips = []
    monkeypatch.setattr(session, "_ip_del_servidor", ips.append)
    dentro = []
    with pytest.raises(typer.Exit) as salida:
        with _abrir(as_json=as_json, escribe=True):
            dentro.append(True)
    assert salida.value.exit_code == 1
    assert dentro == [] and ips == []
    assert "is-installed --network" in remoto.llamadas[-1][0]
    assert cerradas == ["u@vps"]
    out, err = capsys.readouterr()
    assert "wie no modifica instalaciones multisitio" in (out if as_json else err)


def test_multisitio_sin_escribir_sigue_y_avisa(monkeypatch, capsys):
    _simular_ssh(monkeypatch, _reglas(multisitio=True))
    with _abrir(as_json=True) as s:
        session.emitir("prueba", sitio=s.dominio)
    out, err = capsys.readouterr()
    assert json.loads(out) == {"command": "prueba", "sitio": "ejemplo.com"}  # el aviso no ensucia el JSON
    assert "multisitio" in err


def _comprobar_error_json(capsys, salida, texto):
    assert salida.value.exit_code == 1
    datos = json.loads(capsys.readouterr().out)
    assert set(datos) == {"command", "error"} and datos["command"] == "prueba"
    assert texto in datos["error"]


def test_error_al_abrir_en_json(monkeypatch, capsys):
    _, cerradas = _simular_ssh(monkeypatch, _reglas(info=""))
    with pytest.raises(typer.Exit) as salida:
        with _abrir(as_json=True):
            pass
    _comprobar_error_json(capsys, salida, "WP-CLI")
    assert cerradas == ["u@vps"]


def test_error_dentro_del_bloque_en_json(monkeypatch, capsys):
    _simular_ssh(monkeypatch, _reglas())
    with pytest.raises(typer.Exit) as salida:
        with _abrir(as_json=True):
            raise session.WieError("algo falló.")
    _comprobar_error_json(capsys, salida, "algo falló.")


@pytest.mark.parametrize("argumentos, texto", [
    ({"servidor": None}, "falta el argumento [servidor]"),
    ({"servidor": ""}, "falta el argumento [servidor]"),
    ({"servidor": "-oProxyCommand=x"}, "no parece un destino SSH válido"),
    ({"sitio": "no es un dominio"}, "no parece un dominio"),
    ({"identity": Path("/no/existe")}, "fichero de clave"),
])
def test_argumentos_mal_en_json_no_preguntan_ni_conectan(monkeypatch, capsys, argumentos, texto):
    remoto, _ = _simular_ssh(monkeypatch, _reglas())
    monkeypatch.setattr(session, "_preguntar", lambda *a, **k: pytest.fail("ha preguntado"))
    with pytest.raises(typer.Exit) as salida:
        with _abrir(**argumentos, as_json=True):
            pass
    _comprobar_error_json(capsys, salida, texto)
    assert remoto.llamadas == []


_DOS_CANDIDATOS = _CANDIDATO + "CANDIDATE\t/var/www/otro.com/htdocs\t/var/www/otro.com/wp-config.php\t6.8\n"
_SIN_DOMINIO = "CANDIDATE\t/home/u/public_html\t/home/u/public_html/wp-config.php\t6.8\n"


@pytest.mark.parametrize("candidatos, sitio, texto", [
    (_DOS_CANDIDATOS, None, "falta el argumento [sitio]"),
    (_SIN_DOMINIO, None, "no se ha podido comprobar el dominio"),
    (_DOS_CANDIDATOS, "nada.com", "revisa [sitio]"),
    ("", "ejemplo.com", "[servidor]"),
])
def test_con_json_no_pregunta_el_sitio_y_dice_que_hacer(monkeypatch, capsys, candidatos, sitio, texto):
    _simular_ssh(monkeypatch, _reglas(candidatos=candidatos))
    monkeypatch.setattr(typer, "prompt", lambda *a, **k: pytest.fail("ha preguntado"))
    with pytest.raises(typer.Exit) as salida:
        with _abrir(sitio=sitio, as_json=True):
            pass
    _comprobar_error_json(capsys, salida, texto)


@pytest.mark.parametrize("as_json, preguntas", [(True, 0), (False, 1)])
def test_si_falla_la_conexion_solo_ofrece_reintentar_sin_json(monkeypatch, capsys, as_json, preguntas):
    remoto, cerradas = _simular_ssh(monkeypatch, _reglas())
    hechas = []
    monkeypatch.setattr(session, "_conectar", im._conectar)  # la de verdad, con un ssh que falla
    monkeypatch.setattr(im.subprocess, "run", lambda orden, **k: subprocess.CompletedProcess(orden, 255))
    monkeypatch.setattr(im.time, "sleep", lambda segundos: None)
    monkeypatch.setattr(typer, "prompt", lambda *a, **k: hechas.append(a) or "n")
    with pytest.raises(typer.Exit) as salida:
        with _abrir(as_json=as_json):
            pass
    assert salida.value.exit_code == 1
    assert len(hechas) == preguntas
    assert remoto.llamadas == [] and cerradas == ["u@vps"]
    out, err = capsys.readouterr()
    if as_json:
        datos = json.loads(out)
        assert set(datos) == {"command", "error"}
        assert "falló la conexión SSH" in datos["error"]
    else:
        assert "falló la conexión SSH" in err


def test_el_sitio_se_normaliza(monkeypatch):
    _simular_ssh(monkeypatch, _reglas())
    with _abrir(sitio=" Ejemplo.COM ") as s:
        assert s.dominio == "ejemplo.com"


def test_pregunta_el_servidor_que_falta(monkeypatch):
    _simular_ssh(monkeypatch, _reglas())
    monkeypatch.setattr(session, "_preguntar", lambda *a, **k: " u@otro ")
    with _abrir(servidor=None) as s:
        assert s.servidor == "u@otro"


def test_sin_servidor_sale_con_2(monkeypatch):
    remoto, _ = _simular_ssh(monkeypatch, _reglas())
    monkeypatch.setattr(session, "_preguntar", lambda *a, **k: "")
    with pytest.raises(typer.Exit) as salida:
        with _abrir(servidor=None):
            pass
    assert salida.value.exit_code == 2 and remoto.llamadas == []


def test_sin_elegir_sitio_sale_con_2(monkeypatch):
    remoto, cerradas = _simular_ssh(monkeypatch, _reglas())
    preguntas = respuestas(monkeypatch, "n")
    with pytest.raises(typer.Exit) as salida:
        with _abrir(sitio=None):
            pass
    assert salida.value.exit_code == 2 and preguntas == []
    assert len(remoto.llamadas) == 1 and cerradas == ["u@vps"]


def test_solo_exige_escritura_si_va_a_escribir(monkeypatch):
    _simular_ssh(monkeypatch, _reglas(info="WIE\twpbin\t/usr/bin/wp\n"))  # sin tar ni permisos
    with _abrir() as s:
        assert s.dominio == "ejemplo.com"
    with pytest.raises(typer.Exit) as salida:
        with _abrir(escribe=True):
            pass
    assert salida.value.exit_code == 1


@pytest.mark.parametrize("fallo, esperado", [
    (RuntimeError("boom"), RuntimeError),
    (KeyboardInterrupt(), KeyboardInterrupt),
    (session.WieError("no"), typer.Exit),
    (typer.Abort(), typer.Exit),
])
def test_si_falla_el_bloque_cierra_la_conexion(monkeypatch, fallo, esperado):
    _, cerradas = _simular_ssh(monkeypatch, _reglas())
    with pytest.raises(esperado):
        with _abrir():
            raise fallo
    assert cerradas == ["u@vps"]


@pytest.mark.parametrize("fallo, codigo", [(session.WieError("no va."), 1), (typer.Abort(), 2)])
def test_codigo_y_mensaje_sin_json(monkeypatch, capsys, fallo, codigo):
    _simular_ssh(monkeypatch, _reglas())
    with pytest.raises(typer.Exit) as salida:
        with _abrir():
            raise fallo
    assert salida.value.exit_code == codigo
    out, err = capsys.readouterr()
    assert ("Error: no va." in err) if codigo == 1 else ("Cancelado." in out)


def test_php_ignora_los_avisos_antes_del_json():
    salida = 'Warning: algo de un plugin\n<p>ruido</p>\nWIE_JSON {"a": 1, "b": ["ñ"]}\nDeprecated: y después\n'
    s = sitio_falso([("eval-file", 0, salida)])
    assert s.php("<?php echo 1;", "dos palabras", "; rm -rf /") == {"a": 1, "b": ["ñ"]}
    orden, entrada = s.remoto.llamadas[0]
    assert orden == "wpx eval-file - 'dos palabras' '; rm -rf /' --skip-plugins --skip-themes"
    assert entrada == b"<?php echo 1;"


def test_php_con_plugins_los_carga():
    s = sitio_falso([("eval-file", 0, "WIE_JSON []\n")])
    assert s.php("<?php", plugins=True) == []
    assert "--skip" not in s.remoto.llamadas[0][0]


def test_php_sin_respuesta_es_un_error():
    s = sitio_falso([("eval-file", 255, "PHP Fatal error: Uncaught Error: X\n")])
    with pytest.raises(session.WieError, match="Fatal error"):
        s.php("<?php")


def test_sitio_falso():
    s = sitio_falso([])
    assert s.remoto.root == _SITIO and s.remoto.modo == "sudo"
    assert s.dominio == "ejemplo.com" and s.wordops and s.root


def test_argumentos_comunes():
    app = typer.Typer()

    @app.command()
    def prueba(
        servidor: str | None = session.SERVIDOR,
        sitio: str | None = session.SITIO,
        identity: Path | None = session.IDENTIDAD,
        port: int | None = session.PUERTO,
        as_json: bool = session.JSON,
    ) -> None:
        session.emitir("prueba", datos=[servidor, sitio, str(identity), port, as_json])

    r = CliRunner().invoke(app, ["u@vps", "ejemplo.com", "-i", "clave", "-p", "22", "--json"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["datos"] == ["u@vps", "ejemplo.com", "clave", 22, True]


def test_session_se_puede_importar_el_primero():
    r = subprocess.run(
        [sys.executable, "-c", "import wie.session"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr


def _candidatos(*rutas):
    return "".join(f"CANDIDATE\t{ruta}\t{ruta}/wp-config.php\t6.8\n" for ruta in rutas)


def _web(dominio):
    return f"/var/www/{dominio}/htdocs"


def _contestar(monkeypatch, *valores):
    """Contesta en orden y devuelve las preguntas hechas."""
    cola, preguntas = list(valores), []

    def preguntar(texto, **k):
        preguntas.append(texto)
        return cola.pop(0)

    monkeypatch.setattr(im, "_preguntar", preguntar)
    return preguntas


@pytest.mark.parametrize("pedido, parecido", [
    ("ejemplo.com", "staging.ejemplo.com"),
    ("hop.com", "shop.com"),
])
def test_una_coincidencia_parcial_se_pregunta(monkeypatch, pedido, parecido):
    remoto, _ = _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(_web(parecido), _web("otro.com"))))
    preguntas = _contestar(monkeypatch, "")
    with pytest.raises(typer.Exit) as salida:
        with _abrir(sitio=pedido, escribe=True):
            pytest.fail("ha abierto un sitio sin preguntar")
    assert salida.value.exit_code == 2 and len(preguntas) == 1
    assert len(remoto.llamadas) == 1

    _contestar(monkeypatch, _web(parecido))
    with _abrir(sitio=pedido, escribe=True) as s:
        assert (s.dominio, s.remoto.root) == (parecido, _web(parecido))


@pytest.mark.parametrize("pedido, parecido", [
    ("ejemplo.com", "staging.ejemplo.com"),
    ("hop.com", "shop.com"),
])
def test_una_coincidencia_parcial_con_json_es_un_error(monkeypatch, capsys, pedido, parecido):
    _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(_web(parecido), _web("otro.com"))))
    with pytest.raises(typer.Exit) as salida:
        with _abrir(sitio=pedido, as_json=True, escribe=True):
            pass
    _comprobar_error_json(capsys, salida, f"'{pedido}' no está entre los WordPress")


def test_una_errata_corregida_en_la_lista_usa_el_dominio_elegido(monkeypatch):
    _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(_web("ejemplo.com"), _web("otro.com"))))
    preguntas = _contestar(monkeypatch, _SITIO)
    with _abrir(sitio="ejemlo.com", escribe=True) as s:
        assert (s.dominio, s.remoto.root) == ("ejemplo.com", _SITIO)
    assert len(preguntas) == 1


def test_una_errata_con_un_solo_sitio_usa_su_dominio(monkeypatch):
    _simular_ssh(monkeypatch, _reglas())
    preguntas = _contestar(monkeypatch, "s")
    with _abrir(sitio="ejemlo.com", escribe=True) as s:
        assert s.dominio == "ejemplo.com"
    assert len(preguntas) == 1 and "¿Trabajar en «ejemplo.com»?" in preguntas[0]


_CPANEL = "/home/u/public_html"


def test_sin_dominio_en_la_ruta_conserva_lo_escrito_y_la_pregunta_la_muestra(monkeypatch):
    _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(_CPANEL)))
    preguntas = _contestar(monkeypatch, "s", "s")
    with _abrir(sitio="ejemplo.com", escribe=True) as s:
        assert (s.dominio, s.remoto.root) == ("ejemplo.com", _CPANEL)
    assert len(preguntas) == 2
    assert all(_CPANEL in p and "«ejemplo.com»" in p for p in preguntas)
    assert "No se ha podido comprobar" in preguntas[1]


@pytest.mark.parametrize("respuesta", ["s", "n"])
def test_sin_dominio_en_la_ruta_elegida_de_la_lista_se_confirma(monkeypatch, respuesta):
    remoto, _ = _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(_CPANEL, _web("otro.com"))))
    preguntas = _contestar(monkeypatch, _CPANEL, respuesta)
    if respuesta == "s":
        with _abrir(sitio="ejemplo.com", escribe=True) as s:
            assert (s.dominio, s.remoto.root) == ("ejemplo.com", _CPANEL)
    else:
        with pytest.raises(typer.Exit) as salida:
            with _abrir(sitio="ejemplo.com", escribe=True):
                pytest.fail("ha abierto un sitio rechazado")
        assert salida.value.exit_code == 2
        assert len(remoto.llamadas) == 4  # buscar, permisos, dueño y leer `home`; nada más
    assert _CPANEL in preguntas[1] and "«ejemplo.com»" in preguntas[1]


def test_sin_sitio_escrito_el_dominio_es_el_de_la_ruta_sin_preguntarlo(monkeypatch):
    _simular_ssh(monkeypatch, _reglas())
    preguntas = _contestar(monkeypatch, "s")
    with _abrir(sitio=None) as s:
        assert s.dominio == "ejemplo.com"
    assert len(preguntas) == 1


def test_sin_sitio_escrito_ni_dominio_en_la_ruta_lo_pregunta_mostrandola(monkeypatch):
    _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(_CPANEL)))
    preguntas = _contestar(monkeypatch, "s", "ejemplo.com")
    with _abrir(sitio=None) as s:
        assert s.dominio == "ejemplo.com"
    assert _CPANEL in preguntas[1]


# `1` y línea vacía las imprime WP-CLI 2.12; `true` y `false`, la 3.0.1.
@pytest.mark.parametrize("salida", ["1\n", "true\n", "TRUE\n", "Notice: de PHP\n1\n"])
def test_multisitio_sin_base_de_datos_se_sabe_por_la_constante(monkeypatch, capsys, salida):
    remoto, _ = _simular_ssh(monkeypatch, _reglas(constante=(0, salida)))
    with pytest.raises(typer.Exit) as fin:
        with _abrir(escribe=True):
            pytest.fail("es multisitio")
    assert fin.value.exit_code == 1
    assert "wie no modifica instalaciones multisitio" in capsys.readouterr().err
    assert remoto.llamadas[-1][0] == (
        "wpx config get MULTISITE --type=constant --skip-plugins --skip-themes"
    )


@pytest.mark.parametrize("salida", ["\n", "false\n", "False\n", "Notice: x\n\n"])
def test_constante_falsa_no_es_multisitio(monkeypatch, capsys, salida):
    _simular_ssh(monkeypatch, _reglas(constante=(0, salida)))
    with _abrir(escribe=True) as s:
        assert s.dominio == "ejemplo.com"
    assert "multisitio" not in capsys.readouterr().err


def test_constante_sin_definir_no_es_multisitio(monkeypatch, capsys):
    remoto, _ = _simular_ssh(monkeypatch, _reglas())
    simulada = remoto.run

    def run(script, **kwargs):  # WP-CLI escribe el error por stderr
        r = simulada(script, **kwargs)
        if "config get MULTISITE" in script:
            r.stdout, r.stderr = "", r.stdout
        return r

    remoto.run = run
    with _abrir(escribe=True) as s:
        assert s.dominio == "ejemplo.com"
    assert "multisitio" not in capsys.readouterr().err


@pytest.mark.parametrize("salida", ["", "0\n", "yes\n", "Notice: de PHP\n"])
def test_un_valor_desconocido_no_deja_escribir(monkeypatch, capsys, salida):
    _simular_ssh(monkeypatch, _reglas(constante=(0, salida)))
    with pytest.raises(typer.Exit):
        with _abrir(escribe=True):
            pytest.fail("no se sabe si es multisitio")
    assert "no pude saber si es una instalación multisitio" in capsys.readouterr().err


_NO_SE_SABE = (255, "PHP Parse error: syntax error in wp-config.php on line 3\n")


def test_sin_saber_si_es_multisitio_no_deja_escribir(monkeypatch, capsys):
    _simular_ssh(monkeypatch, _reglas(constante=_NO_SE_SABE))
    with pytest.raises(typer.Exit) as salida:
        with _abrir(as_json=True, escribe=True):
            pytest.fail("no se sabe si es multisitio")
    _comprobar_error_json(capsys, salida, "no pude saber si es una instalación multisitio")


def test_sin_saber_si_es_multisitio_deja_mirar_y_avisa(monkeypatch, capsys):
    _simular_ssh(monkeypatch, _reglas(constante=_NO_SE_SABE))
    with _abrir(as_json=True):
        session.emitir("prueba")
    out, err = capsys.readouterr()
    assert json.loads(out) == {"command": "prueba"}
    assert "No pude saber si es una instalación multisitio" in err


@pytest.mark.parametrize("linea", ['WIE_JSON {"correo": "ana@ejemplo.com", "x', "WIE_JSON "])
def test_php_con_el_json_cortado_es_un_error(linea):
    s = sitio_falso([("eval-file", 255, f'WIE_JSON {{"viejo": 1}}\n{linea}')])
    with pytest.raises(session.WieError, match="no respondió como se esperaba") as error:
        s.php("<?php")
    assert "ana@ejemplo.com" not in str(error.value)  # los datos cortados no se muestran


def _con_home(home):
    return _INFO + f"WIE\thome\t{home}\n"


def _cpanel(monkeypatch, home):
    return _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(_CPANEL), info=_con_home(home)))


@pytest.mark.parametrize("pedido", ["ejemplo.com", "www.ejemplo.com"])
def test_cpanel_con_json_se_abre_si_home_coincide(monkeypatch, pedido):
    _cpanel(monkeypatch, "https://WWW.Ejemplo.com:8443/blog")
    monkeypatch.setattr(typer, "prompt", lambda *a, **k: pytest.fail("ha preguntado"))
    with _abrir(sitio=pedido, as_json=True, escribe=True) as s:
        assert (s.dominio, s.remoto.root) == ("ejemplo.com", _CPANEL)


def test_cpanel_sin_json_no_confirma_lo_que_ya_dice_home(monkeypatch):
    _cpanel(monkeypatch, "https://ejemplo.com")
    preguntas = _contestar(monkeypatch, "s")
    with _abrir(escribe=True) as s:
        assert s.dominio == "ejemplo.com"
    assert len(preguntas) == 1


@pytest.mark.parametrize("as_json, preguntas_hechas", [(True, 0), (False, 1)])
def test_cpanel_sin_sitio_usa_el_de_home_sin_preguntarlo(monkeypatch, as_json, preguntas_hechas):
    _cpanel(monkeypatch, "https://www.ejemplo.com")
    preguntas = _contestar(monkeypatch, "s")
    with _abrir(sitio=None, as_json=as_json) as s:
        assert s.dominio == "ejemplo.com"
    assert len(preguntas) == preguntas_hechas


@pytest.mark.parametrize("as_json, escribe", [(False, True), (True, True), (True, False)])
def test_cpanel_con_otro_home_es_un_error(monkeypatch, capsys, as_json, escribe):
    _cpanel(monkeypatch, "https://usuario:clave@otro.com/x")
    _contestar(monkeypatch, "s")
    with pytest.raises(typer.Exit) as salida:
        with _abrir(as_json=as_json, escribe=escribe):
            pytest.fail("ha abierto otro sitio")
    assert salida.value.exit_code == 1
    out, err = capsys.readouterr()
    mensaje = json.loads(out)["error"] if as_json else err
    assert "ejemplo.com" in mensaje and "otro.com" in mensaje and _CPANEL in mensaje
    assert "clave" not in mensaje


def test_cpanel_con_otro_home_sin_escribir_avisa_y_usa_el_de_home(monkeypatch, capsys):
    _cpanel(monkeypatch, "https://otro.com")
    _contestar(monkeypatch, "s")
    with _abrir() as s:
        assert s.dominio == "otro.com"
    err = capsys.readouterr().err
    assert "ejemplo.com" in err and "otro.com" in err and _CPANEL in err


_HOME_NO_VALIDOS = ["", "http://127.0.0.1", "Notice: algo de PHP", "http://[mal"]


@pytest.mark.parametrize("home", _HOME_NO_VALIDOS)
def test_cpanel_sin_home_con_json_es_un_error(monkeypatch, capsys, home):
    _cpanel(monkeypatch, home)
    with pytest.raises(typer.Exit) as salida:
        with _abrir(as_json=True):
            pass
    _comprobar_error_json(capsys, salida, "no se ha podido comprobar el dominio")


@pytest.mark.parametrize("home", _HOME_NO_VALIDOS)
def test_cpanel_sin_home_se_puede_rechazar(monkeypatch, home):
    _cpanel(monkeypatch, home)
    preguntas = _contestar(monkeypatch, "s", "n")
    with pytest.raises(typer.Exit) as salida:
        with _abrir(escribe=True):
            pytest.fail("no se ha confirmado el dominio")
    assert salida.value.exit_code == 2 and _CPANEL in preguntas[1]


@pytest.mark.parametrize("as_json", [False, True])
def test_con_el_dominio_en_la_ruta_no_se_compara_home(monkeypatch, capsys, as_json):
    _simular_ssh(monkeypatch, _reglas(info=_con_home("https://produccion.com")))
    with _abrir(as_json=as_json, escribe=True) as s:
        assert s.dominio == "ejemplo.com"
    assert "produccion.com" not in "".join(capsys.readouterr())


_CPANEL_B = "/home/v/public_html"


def _varios_cpanel(monkeypatch, home_a, home_b):
    rutas = _candidatos(_CPANEL, _CPANEL_B, _web("otro.com"))
    remoto, _ = _simular_ssh(monkeypatch, _reglas(candidatos=rutas))
    homes = {_CPANEL: home_a, _CPANEL_B: home_b}
    remoto.reglas.insert(0, ("prefix_line", 0, lambda: _con_home(homes[remoto.root])))
    return remoto


def test_con_json_y_varios_sitios_se_busca_por_home(monkeypatch):
    _varios_cpanel(monkeypatch, "https://uno.com", "https://www.ejemplo.com")
    with _abrir(as_json=True, escribe=True) as s:
        assert (s.dominio, s.remoto.root, s.remoto.cfg) == (
            "ejemplo.com", _CPANEL_B, f"{_CPANEL_B}/wp-config.php"
        )


@pytest.mark.parametrize("home_a, home_b, rutas", [
    ("https://uno.com", "", (_CPANEL, _CPANEL_B, _web("otro.com"))),
    ("https://ejemplo.com", "https://ejemplo.com", (_CPANEL, _CPANEL_B)),
])
def test_con_json_y_ninguno_o_varios_por_home_da_las_rutas(monkeypatch, capsys, home_a, home_b, rutas):
    _varios_cpanel(monkeypatch, home_a, home_b)
    with pytest.raises(typer.Exit) as salida:
        with _abrir(as_json=True):
            pytest.fail("no se sabe cuál es")
    assert salida.value.exit_code == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert "ejemplo.com" in error and all(ruta in error for ruta in rutas)


_CLONES = ("/home/deploy/ejemplo.com", _SITIO)


def test_dos_sitios_con_el_mismo_dominio_con_json_da_las_rutas(monkeypatch, capsys):
    remoto, _ = _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(*_CLONES)))
    with pytest.raises(typer.Exit) as salida:
        with _abrir(as_json=True):
            pytest.fail("ha abierto el primero")
    assert salida.value.exit_code == 1 and len(remoto.llamadas) == 1
    error = json.loads(capsys.readouterr().out)["error"]
    assert all(ruta in error for ruta in _CLONES)


@pytest.mark.parametrize("pedido", ["ejemplo.com", None])
@pytest.mark.parametrize("eleccion, ruta", [("1", _CLONES[0]), ("2", _SITIO), (_SITIO, _SITIO)])
def test_dos_sitios_con_el_mismo_dominio_se_eligen_por_numero_o_ruta(
    monkeypatch, capsys, pedido, eleccion, ruta
):
    _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(*_CLONES)))
    preguntas = _contestar(monkeypatch, "ejemplo.com", eleccion)  # el dominio solo no vale
    with _abrir(sitio=pedido, escribe=True) as s:
        assert (s.dominio, s.remoto.root) == ("ejemplo.com", ruta)
    assert len(preguntas) == 2 and "el número" in preguntas[0]
    out, err = capsys.readouterr()
    assert f"1. ejemplo.com  {_CLONES[0]}" in out and f"2. ejemplo.com  {_SITIO}" in out
    assert "Escribe el número de la lista o la ruta completa" in out + err


@pytest.mark.parametrize("salida", [
    'ruido sin salto WIE_JSON {"a": 1}\n',
    '\ufeffWIE_JSON {"a": 1}\n',
    '<br />\n</div>WIE_JSON {"a": 1}\ndespués\n',
])
def test_php_encuentra_wie_json_a_media_linea(salida):
    assert sitio_falso([("eval-file", 0, salida)]).php("<?php") == {"a": 1}


@pytest.mark.parametrize("prefijo", ["", "ruido sin salto ", "\ufeff"])
def test_php_cortado_a_media_linea_no_muestra_los_datos(prefijo):
    cortada = f'{prefijo}WIE_JSON {{"correo": "ana@ejemplo.com", "x'
    s = sitio_falso([("eval-file", 255, f"PHP Fatal error: algo\n{cortada}")])
    with pytest.raises(session.WieError, match="Fatal error") as error:
        s.php("<?php")
    assert "ana@ejemplo.com" not in str(error.value)


_CARPETAS = {
    "httpdocs": ("/var/www/vhosts/a.com/httpdocs", "/var/www/vhosts/b.com/httpdocs"),
    "blog": ("/var/www/a.com/htdocs/blog", "/var/www/b.com/htdocs/blog"),
    "htdocs": ("/var/www/a.com/htdocs", "/var/www/b.com/htdocs"),
}


def _dos_en_carpetas(monkeypatch, carpeta):
    rutas = _CARPETAS[carpeta]
    homes = dict(zip(rutas, ("https://a.com", "https://b.com")))
    remoto, _ = _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(*rutas)))
    remoto.reglas.insert(0, ("prefix_line", 0, lambda: _con_home(homes[remoto.root])))
    return remoto, rutas


@pytest.mark.parametrize("carpeta, respuesta", [
    ("httpdocs", "httpdocs"),
    ("blog", "blog"),
    ("htdocs", "htdocs"),
    ("htdocs", "a.com"),  # ni el dominio
    ("htdocs", "a.co"),  # ni una errata
    ("htdocs", "a"),  # ni una parte
    ("htdocs", "/var/www/a.com"),  # ni media ruta
    ("htdocs", "/VAR/WWW/A.COM/HTDOCS"),
    ("htdocs", "0"),
    ("htdocs", "3"),
    ("htdocs", "²"),
])
def test_la_lista_solo_admite_numero_o_ruta_completa(monkeypatch, capsys, carpeta, respuesta):
    remoto, _ = _dos_en_carpetas(monkeypatch, carpeta)
    preguntas = _contestar(monkeypatch, respuesta, "")
    with pytest.raises(typer.Exit) as salida:
        with _abrir(sitio=None, escribe=True):
            pytest.fail("ha elegido un sitio")
    assert salida.value.exit_code == 2 and len(remoto.llamadas) == 1
    assert preguntas == [
        "Escribe el número o la ruta completa del sitio donde trabajar (vacío para salir)"
    ] * 2
    assert "Escribe el número de la lista o la ruta completa" in capsys.readouterr().out


@pytest.mark.parametrize("carpeta", ["httpdocs", "blog", "htdocs"])
@pytest.mark.parametrize("eleccion", [0, 1])
def test_carpetas_repetidas_se_eligen_por_numero_o_ruta(monkeypatch, carpeta, eleccion):
    for respuesta in (str(eleccion + 1), _CARPETAS[carpeta][eleccion]):
        _, rutas = _dos_en_carpetas(monkeypatch, carpeta)
        _contestar(monkeypatch, respuesta)
        with _abrir(sitio=None, escribe=True) as s:
            assert (s.dominio, s.remoto.root) == (("a.com", "b.com")[eleccion], rutas[eleccion])


@pytest.mark.parametrize("carpeta", ["httpdocs", "blog"])
def test_la_lista_no_da_una_carpeta_por_dominio(monkeypatch, capsys, carpeta):
    _, rutas = _dos_en_carpetas(monkeypatch, carpeta)
    _contestar(monkeypatch, "")
    with pytest.raises(typer.Exit):
        with _abrir(sitio=None):
            pass
    assert f"1. (sin dominio en la ruta)  {rutas[0]}" in capsys.readouterr().out


@pytest.mark.parametrize("carpeta", ["httpdocs", "blog", "htdocs"])
@pytest.mark.parametrize("as_json", [False, True])
def test_una_carpeta_como_sitio_no_elige_nada(monkeypatch, carpeta, as_json):
    # Por `abrir_sitio` no llega a conectar: no es un dominio.
    remoto, _ = _dos_en_carpetas(monkeypatch, carpeta)
    with pytest.raises(typer.Exit) as salida:
        with _abrir(sitio=carpeta, as_json=as_json):
            pytest.fail("ha elegido un sitio")
    assert salida.value.exit_code == 1 and remoto.llamadas == []
    # Y la búsqueda tampoco lo toma por un nombre.
    preguntas = _contestar(monkeypatch, "")
    if as_json:
        with pytest.raises(im._ImportarError):
            im._localizar_sitio(remoto, carpeta, True, verbo="Trabajar")
    else:
        assert im._localizar_sitio(remoto, carpeta, False, verbo="Trabajar") is None
        assert len(preguntas) == 1


def test_php_tampoco_muestra_los_datos_que_lleguen_por_stderr():
    s = sitio_falso([])
    errores = 'Warning: algo\nNotice: WIE_JSON {"correo": "ana@ejemplo.com"}\n'
    s.remoto.run = lambda *a, **k: subprocess.CompletedProcess([], 255, "", errores)
    with pytest.raises(session.WieError, match="Warning: algo") as error:
        s.php("<?php")
    assert "ana@ejemplo.com" not in str(error.value)


# U+0085 y U+2028 son válidos sin escapar en JSON: no son finales de línea.
_SEPARADORES = "uno\u0085dos\u2028tres"


@pytest.mark.parametrize("final", ["\n", "\r\n"])
def test_php_no_parte_el_json_por_otros_separadores(final):
    salida = f'aviso{final}WIE_JSON {{"a": "{_SEPARADORES}"}}{final}después{final}'
    assert sitio_falso([("eval-file", 0, salida)]).php("<?php") == {"a": _SEPARADORES}


@pytest.mark.parametrize("por_stderr", [False, True])
def test_php_cortado_con_otros_separadores_no_muestra_los_datos(por_stderr):
    cortada = f'Warning: algo\r\nWIE_JSON {{"a": "{_SEPARADORES} ana@ejemplo.com'
    salida, errores = ("", cortada) if por_stderr else (cortada, "")
    s = sitio_falso([])
    s.remoto.run = lambda *a, **k: subprocess.CompletedProcess([], 255, salida, errores)
    with pytest.raises(session.WieError, match="Warning: algo") as error:
        s.php("<?php")
    assert "ana@ejemplo.com" not in str(error.value) and "tres" not in str(error.value)


# Fuera del CSI: `typer.echo` ya quita los colores cuando no hay terminal.
_SUCIO = "\x1b]0;malo\x07\u202e\x07"


def _sin_controles(texto):
    assert not any(c in texto for c in "\x1b\x07\x9b\u202e") and "malo" not in texto


def _error_json(capsys, **opciones):
    with pytest.raises(typer.Exit):
        with _abrir(as_json=True, **opciones):
            pytest.fail("ha abierto el sitio")
    return json.loads(capsys.readouterr().out)["error"]


def test_el_detalle_de_un_error_del_servidor_sale_limpio(monkeypatch, capsys):
    remoto, _ = _simular_ssh(monkeypatch, _reglas())
    remoto.reglas.insert(0, ("sudo_owner=", 1, f"Error: {_SUCIO}boom\x9b31m\n"))
    error = _error_json(capsys)
    _sin_controles(error)
    assert "boom" in error


@pytest.mark.parametrize("as_json", [False, True])
def test_un_error_con_texto_del_servidor_sale_limpio(monkeypatch, capsys, as_json):
    info = "WIE\twpbin\t/usr/bin/wp\nWIE\ttar_gzip\tyes\n"
    permisos = f"WIE\towner\twww{_SUCIO}\nWIE\tme\tdeploy\nWIE\tsudo_owner\tyes\n"
    _simular_ssh(monkeypatch, _reglas(info=info, permisos=permisos))
    with pytest.raises(typer.Exit):
        with _abrir(as_json=as_json, escribe=True):
            pytest.fail("ha abierto el sitio")
    out, err = capsys.readouterr()
    mensaje = json.loads(out)["error"] if as_json else err
    _sin_controles(mensaje)
    assert "como 'www' no se puede escribir" in mensaje


def test_un_error_largo_no_pierde_lo_que_hay_que_hacer(monkeypatch, capsys):
    rutas = [f"/var/www/sitio-numero-{n}.com/htdocs" for n in range(20)]
    _simular_ssh(monkeypatch, _reglas(candidatos=_candidatos(*rutas)))
    error = _error_json(capsys, sitio=None)
    assert all(ruta in error for ruta in rutas)
    assert error.endswith("Indica el dominio de aquel donde trabajar.")


def test_php_limpia_el_detalle():
    s = sitio_falso([("eval-file", 255, f"PHP Fatal error: {_SUCIO}algo\x1b[31m\n")])
    with pytest.raises(session.WieError, match="algo") as error:
        s.php("<?php")
    _sin_controles(str(error.value))
