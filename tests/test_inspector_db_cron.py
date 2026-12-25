"""Inspectores de base de datos y cron: nada se conecta.

Los scripts se ejecutan en un `sh` local. `wp` es un script falso que contesta como
WP-CLI 2.12, y el PHP que se le manda se ejecuta de verdad con un `$wpdb` sobre SQLite.
"""

import json
import shutil
import subprocess
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from falsos import sitio_falso  # antes que wie.check
import wie.check as check
import wie.inspectors as inspectors
from wie.inspectors import cron, database, php, server, web, wordpress
from wie.session import WieError

_HOY = date(2026, 12, 26)
_PHP = shutil.which("php")
_CON_SQLITE = _PHP is not None and subprocess.run(
    [_PHP, "-r", "exit(in_array('sqlite', PDO::getAvailableDrivers()) ? 0 : 1);"], check=False
).returncode == 0
_SERVIDOR = pytest.mark.skipif(
    sys.platform == "win32" or not _CON_SQLITE, reason="ejecuta los scripts con sh y php"
)

_WP = r"""#!/bin/sh
printf '%s\n' "$*" >> "$D/llamadas"
case " $* " in *" --skip-plugins --skip-themes "*) ;; *) echo 'Error: sin --skip' >&2; exit 9;; esac
case "$*" in
  *"db size --size_format=b"*) k=tamano;;
  *"db check"*) k=tablas;;
  *"cron event list --fields=hook,next_run_gmt,recurrence --format=json"*) k=eventos;;
  *"eval-file -"*) cat "$D/previo.php" - | "$PHPBIN"; exit;;
  *) echo "Error: orden inesperada: $*" >&2; exit 9;;
esac
cat "$D/$k.err" >&2
cat "$D/$k.out"
exit "$(cat "$D/$k.code")"
"""

# `$wpdb` sobre SQLite: las consultas del inspector se ejecutan de verdad.
_WPDB = r"""<?php
class WpdbFalso {
    public $options = 'wp_options';
    public $prefix = 'wp_';
    public $last_error = '';
    public $base;
    public $mudo = '';  // las consultas que lo contengan fallan sin dejar `last_error`
    function esc_like($t) { return addcslashes($t, '_%\\'); }
    function prepare($sql, ...$args) {
        return vsprintf(str_replace('%s', "'%s'", $sql),
            array_map(function ($a) { return str_replace("'", "''", $a); }, $args));
    }
    function query($sql) {
        $filas = $this->filas($sql);
        return $filas === false ? false : count($filas);
    }
    function get_var($sql) {
        $filas = $this->filas($sql);
        return $filas ? $filas[0][0] : null;
    }
    private function filas($sql) {
        $this->last_error = '';
        if ($this->mudo !== '' && strpos($sql, $this->mudo) !== false) {
            return false;
        }
        if (preg_match("/^SHOW TABLES LIKE '(.*)'$/", $sql, $m)) {
            $sql = "SELECT name FROM sqlite_master WHERE type = 'table' AND name = '"
                . stripslashes($m[1]) . "'";
        }
        try {
            return $this->base->query($sql)->fetchAll(PDO::FETCH_NUM);
        } catch (PDOException $e) {
            $this->last_error = $e->getMessage();
            return false;
        }
    }
}
function wp_json_encode($v) { return json_encode($v); }
$wpdb = new WpdbFalso();
$wpdb->base = new PDO('sqlite::memory:');
$wpdb->base->setAttribute(PDO::ATTR_ERRMODE, PDO::ERRMODE_EXCEPTION);
"""


def _opciones(*filas):
    """PHP que crea `wp_options` con las filas (autoload, bytes)."""
    sql = "$wpdb->base->exec('CREATE TABLE wp_options (option_value TEXT, autoload TEXT)');\n"
    for autoload, octetos in filas:
        sql += (
            '$wpdb->base->exec("INSERT INTO wp_options VALUES '
            f"(printf('%.*c', {octetos}, 'x'), '{autoload}')\");\n"
        )
    return sql


def _acciones(*filas):
    """PHP que crea la tabla de Action Scheduler con las filas (estado, fecha UTC)."""
    sql = (
        "$wpdb->base->exec('CREATE TABLE wp_actionscheduler_actions "
        "(status TEXT, scheduled_date_gmt TEXT)');\n"
    )
    for estado, fecha in filas:
        sql += (
            '$wpdb->base->exec("INSERT INTO wp_actionscheduler_actions VALUES '
            f"('{estado}', '{fecha}')\");\n"
        )
    return sql


def _hace(minutos):
    cuando = datetime.now(timezone.utc) - timedelta(minutes=minutos)
    return cuando.strftime("%Y-%m-%d %H:%M:%S")


def _evento(hook="wp_version_check", minutos=-30, **cambios):
    return {"hook": hook, "next_run_gmt": _hace(minutos), "recurrence": "12 hours", **cambios}


_TABLAS_BIEN = (
    "base.wp_options                                    OK\n"
    "base.wp_posts                                      OK\n"
    "Success: Database checked.\n"
)
_TABLA_MAL = (
    "base.wp_options                                    OK\n"
    "base.wp_posts\n"
    "warning  : 1 client is using or hasn't closed the table properly\n"
    "Error    : Table './base/wp_posts' is marked as crashed and should be repaired\n"
    "error    : Corrupt\n"
    "base.wp_users\n"
    "note     : The storage engine for the table doesn't support check\n"
)


def _ejecutar(tmp_path, *, previo=None, cortar=None, extra_bin=None, **respuestas):
    """Un sitio cuyos scripts se ejecutan de verdad.

    `previo` es el PHP que prepara la base. `cortar(script)` puede devolver
    (código, salida, errores) o «tiempo» para simular un fallo de SSH.
    """
    datos = tmp_path / "wp"
    datos.mkdir(exist_ok=True)
    base = {
        "tamano": ("5865472\n", "", 0),
        "tablas": (_TABLAS_BIEN, "", 0),
        "eventos": (json.dumps([_evento()]), "", 0),
    }
    for clave, (salida, errores, codigo) in {**base, **respuestas}.items():
        (datos / f"{clave}.out").write_text(salida)
        (datos / f"{clave}.err").write_text(errores)
        (datos / f"{clave}.code").write_text(str(codigo))
    if previo is None:
        previo = _opciones(("yes", 1000))
    (datos / "previo.php").write_text(f"{_WPDB}{previo}?>\n")
    bin_ = tmp_path / "bin"
    bin_.mkdir(exist_ok=True)
    for nombre, cuerpo in {"wp": _WP, **(extra_bin or {})}.items():
        (bin_ / nombre).write_text(cuerpo)
        (bin_ / nombre).chmod(0o755)

    s = sitio_falso([])
    s.remoto.root = str(tmp_path)
    s.remoto.wpbin = str(bin_ / "wp")
    enviados = []

    def run(script, *, entrada=None, como_dueno=True, sitio=True, timeout=None):
        enviados.append((script, {"como_dueno": como_dueno, "sitio": sitio, "timeout": timeout}))
        if cortar is not None and (fallo := cortar(script)) is not None:
            if fallo == "tiempo":
                raise WieError("el VPS tardó demasiado en responder.")
            return subprocess.CompletedProcess([], *fallo)
        local = (s.remoto.cabecera() if sitio else "") + script
        r = subprocess.run(
            [shutil.which("sh"), "-c", local],
            env={"PATH": f"{bin_}:/usr/bin:/bin", "D": str(datos), "PHPBIN": _PHP or ""},
            input=entrada or b"", capture_output=True, check=False,
        )
        return subprocess.CompletedProcess([], r.returncode, r.stdout.decode(), r.stderr.decode())

    def como_root(script, **kwargs):
        raise AssertionError("nada de WordPress se ejecuta como root")

    s.remoto.run = run
    s.remoto.como_root = como_root
    return s, enviados


def _revisar(inspector, tmp_path, **opciones):
    s, _ = _ejecutar(tmp_path, **opciones)
    datos = inspector.recoger(s)
    return datos, inspector.interpretar(datos, _HOY)


def _bd(**cambios):
    datos = {
        "sitio": "ejemplo.com", "bytes": 1000, "autoload": 1000, "prefijo": "wp_", "danadas": [],
    }
    return database.interpretar({**datos, **cambios}, _HOY)


def _tareas(**cambios):
    datos = {
        "sitio": "ejemplo.com", "eventos": [], "ahora": 1_800_000_000,
        "desactivado": False, "acciones": False,
    }
    return cron.interpretar({**datos, **cambios}, _HOY)


def _a_las(segundos):
    cuando = datetime.fromtimestamp(1_800_000_000 - segundos, timezone.utc)
    return {"hook": "x", "next_run_gmt": cuando.strftime("%Y-%m-%d %H:%M:%S"), "recurrence": ""}


# Criterio 1: más de 800.000 bytes que cargan solos es riesgo medio


@_SERVIDOR
def test_mas_de_800000_bytes_que_cargan_solos_es_riesgo_medio(tmp_path):
    filas = [("yes", 200_001), ("on", 200_000), ("auto-on", 200_000), ("auto", 200_000)]
    datos, hallazgos = _revisar(database, tmp_path, previo=_opciones(*filas))
    assert datos == {
        "sitio": "ejemplo.com", "bytes": 5865472, "autoload": 800_001, "prefijo": "wp_",
        "danadas": [],
    }
    (h,) = hallazgos
    assert (h.riesgo, h.confianza, h.orden) == ("medio", "confirmado", "wie db check ejemplo.com")


@_SERVIDOR
def test_lo_que_no_carga_solo_no_cuenta(tmp_path):
    filas = [("yes", 800_000), ("no", 500_000), ("off", 500_000), ("auto-off", 500_000)]
    datos, hallazgos = _revisar(database, tmp_path, previo=_opciones(*filas))
    assert datos["autoload"] == 800_000 and hallazgos == []


@pytest.mark.parametrize("octetos, riesgos", [(800_000, []), (800_001, ["medio"])])
def test_el_limite_de_autoload(octetos, riesgos):
    assert [h.riesgo for h in _bd(autoload=octetos)] == riesgos


@_SERVIDOR
def test_si_la_consulta_de_autoload_falla_no_vale_cero(tmp_path):
    datos, (h,) = _revisar(database, tmp_path, previo="")  # sin la tabla
    assert datos["autoload"] is None
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert "cargan solos" in h.evidencia


@_SERVIDOR
@pytest.mark.parametrize(
    "valor",
    [
        "null", '"900000"', "[900000]", "true", "-1", "1e400", "1" + "0" * 30, "1" * 6000,
        "[" * 100_000 + "]" * 100_000,
    ],
    ids=["null", "texto", "lista", "si", "negativo", "infinito", "enorme", "cifras", "anidado"],
)
def test_un_autoload_con_forma_hostil_es_desconocido(tmp_path, valor):
    s, _ = _ejecutar(tmp_path)
    normal = s.remoto.run

    def run(script, *, entrada=None, **kwargs):
        if "eval-file" in script:
            return subprocess.CompletedProcess([], 0, f'WIE_JSON {{"autoload": {valor}}}\n', "")
        return normal(script, entrada=entrada, **kwargs)

    s.remoto.run = run
    datos = database.recoger(s)
    assert datos["autoload"] is None
    assert [h.riesgo for h in database.interpretar(datos, _HOY)] == ["info"]


@_SERVIDOR
def test_un_autoload_que_no_llega_y_no_deja_error_no_vale_cero(tmp_path):
    previo = _opciones(("yes", 900_000)) + "$wpdb->mudo = 'SUM(';\n"
    datos, (h,) = _revisar(database, tmp_path, previo=previo)
    assert datos["autoload"] is None
    assert h.riesgo == "info" and "cargan solos" in h.evidencia


# Tablas dañadas


@_SERVIDOR
@pytest.mark.parametrize("codigo", [0, 1, 2])
def test_una_tabla_danada_es_riesgo_alto(tmp_path, codigo):
    # mysqlcheck puede salir con 0 aunque haya tablas dañadas.
    salida = _TABLA_MAL + ("Success: Database checked.\n" if codigo == 0 else "")
    datos, (h,) = _revisar(database, tmp_path, tablas=(salida, "", codigo))
    assert datos["danadas"] == ["wp_posts"]
    assert (h.riesgo, h.orden) == ("alto", "wie db repair ejemplo.com")
    assert "wp_posts" in h.evidencia and "base." not in h.evidencia


def _marcadas(*tablas):
    """La salida de mysqlcheck con esas tablas dañadas."""
    return "".join(f"base.{tabla}\nerror    : Corrupt\n" for tabla in tablas)


@_SERVIDOR
def test_una_tabla_danada_de_otro_prefijo_no_es_de_este_sitio(tmp_path):
    salida = _marcadas("otro_posts") + "Success: Database checked.\n"
    datos, hallazgos = _revisar(database, tmp_path, tablas=(salida, "", 0))
    assert datos["danadas"] == [] and hallazgos == []


@_SERVIDOR
@pytest.mark.parametrize(
    "errores, codigo",
    [("", 124), ("mysqlcheck: Got error: 2013: Lost connection to MySQL server during query\n", 2)],
    ids=["sin-tiempo", "conexion-perdida"],
)
def test_con_la_revision_a_medias_una_tabla_ajena_no_es_todo_bien(tmp_path, errores, codigo):
    tablas = (_marcadas("otro_posts"), errores, codigo)
    datos, (h,) = _revisar(database, tmp_path, tablas=tablas)
    assert datos["danadas"] is None
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert "tablas" in h.evidencia


@_SERVIDOR
def test_solo_cuentan_las_danadas_con_el_prefijo_del_sitio(tmp_path):
    previo = "$wpdb->prefix = 'mio_';\n" + _opciones()
    salida = _marcadas("wp_posts", "mio_posts", "otro_mio_posts")
    datos, (h,) = _revisar(database, tmp_path, previo=previo, tablas=(salida, "", 1))
    assert (datos["prefijo"], datos["danadas"]) == ("mio_", ["mio_posts"])
    assert h.riesgo == "alto" and h.evidencia == "1 tabla dañada: mio_posts"


@_SERVIDOR
@pytest.mark.parametrize(
    "previo",
    [
        "$wpdb->prefix = null;", "$wpdb->prefix = 7;", "$wpdb->prefix = ['wp_'];",
        "$wpdb->prefix = 'wp_ x';", "$wpdb->prefix = str_repeat('a', 6000);", "exit(1);",
    ],
    ids=["nulo", "numero", "lista", "raro", "enorme", "sin-php"],
)
def test_sin_prefijo_una_tabla_danada_queda_sin_comprobar(tmp_path, previo):
    datos, hallazgos = _revisar(
        database, tmp_path, previo=f"{_opciones()}{previo}\n",
        tablas=(_marcadas("otro_posts"), "", 0),
    )
    assert datos["prefijo"] is None
    assert hallazgos and all((h.riesgo, h.orden) == ("info", "") for h in hallazgos)
    (h,) = [h for h in hallazgos if "otro_posts" in h.evidencia]
    assert h.confianza == "desconocido" and "prefijo" in h.evidencia


@_SERVIDOR
@pytest.mark.parametrize(
    "salida, errores, codigo",
    [
        ("", "mysqlcheck: Got error: 1045: Access denied when trying to connect\n", 2),
        ("", "env: mysqlcheck: No such file or directory\n", 127),
        ("base.wp_options   OK\n", "", 124),
        ("", "Error: algo ha ido mal.\n", 1),
        ("", "", 0),
    ],
    ids=["sin-acceso", "sin-mysqlcheck", "sin-tiempo", "error", "sin-salida"],
)
def test_una_revision_de_tablas_que_no_se_hizo_es_desconocida(tmp_path, salida, errores, codigo):
    datos, (h,) = _revisar(database, tmp_path, tablas=(salida, errores, codigo))
    assert datos["danadas"] is None
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert "tablas" in h.evidencia


@_SERVIDOR
@pytest.mark.parametrize(
    "salida, tamano",
    [("5865472\n", 5865472), ("Deprecated: algo\n5865472 B\n", 5865472), ("mucho\n", None),
     ("9" * 6000 + "\n", None), ("", None)],
    ids=["numero", "con-unidad", "texto", "cifras", "vacio"],
)
def test_el_tamano_de_la_base(tmp_path, salida, tamano):
    datos, hallazgos = _revisar(database, tmp_path, tamano=(salida, "", 0))
    assert datos["bytes"] == tamano
    assert [h.riesgo for h in hallazgos] == ([] if tamano else ["info"])


# Criterio 2: 61 minutos de retraso avisa; 59, no


@_SERVIDOR
@pytest.mark.parametrize("minutos, riesgos", [(61, ["medio"]), (59, [])])
def test_un_evento_atrasado_61_minutos_avisa(tmp_path, minutos, riesgos):
    eventos = json.dumps([_evento("mi_tarea", minutos), _evento("otra", -30)])
    _, hallazgos = _revisar(cron, tmp_path, eventos=(eventos, "", 0))
    assert [h.riesgo for h in hallazgos] == riesgos
    if riesgos:
        (h,) = hallazgos
        assert h.orden == "wie cron run ejemplo.com"
        assert "mi_tarea" in h.evidencia and "otra" not in h.evidencia


@pytest.mark.parametrize("segundos, riesgos", [(3600, []), (3601, ["medio"])])
def test_el_limite_del_retraso(segundos, riesgos):
    assert [h.riesgo for h in _tareas(eventos=[_a_las(segundos)])] == riesgos


def test_los_eventos_atrasados_van_en_una_sola_linea():
    eventos = [{**_a_las(7200), "hook": f"tarea_{i % 5}"} for i in range(40)]
    (h,) = _tareas(eventos=eventos)
    assert h.evidencia.startswith("40 ")
    assert "tarea_0, tarea_1, tarea_2 y 2 más" in h.evidencia


@_SERVIDOR
def test_se_lee_disable_wp_cron(tmp_path):
    previo = "define('DISABLE_WP_CRON', true);\n" + _opciones()
    eventos = json.dumps([_evento("mi_tarea", 90)])
    datos, (h,) = _revisar(cron, tmp_path, previo=previo, eventos=(eventos, "", 0))
    assert datos["desactivado"] is True
    assert "DISABLE_WP_CRON" in h.evidencia


@_SERVIDOR
def test_sin_eventos_no_hay_nada_que_contar(tmp_path):
    datos, hallazgos = _revisar(cron, tmp_path, eventos=("[]\n", "", 0))
    assert datos["eventos"] == [] and datos["desactivado"] is False and hallazgos == []


@_SERVIDOR
@pytest.mark.parametrize(
    "evento",
    [
        {"hook": 2024, "next_run_gmt": None},
        {"hook": None, "next_run_gmt": 0},
        {"hook": ["a"], "next_run_gmt": ["b"]},
        {"hook": {"a": 1}},
        {"hook": "x", "next_run_gmt": "9" * 6000},
        {"hook": "x", "next_run_gmt": "0000-00-00 00:00:00"},
    ],
    ids=["numero", "nulo", "lista", "sin-fecha", "cifras", "cero"],
)
def test_un_evento_con_forma_hostil_queda_como_desconocido(tmp_path, evento):
    _, (h,) = _revisar(cron, tmp_path, eventos=(json.dumps([evento]), "", 0))
    assert (h.riesgo, h.confianza) == ("info", "desconocido")


@_SERVIDOR
@pytest.mark.parametrize(
    "salida",
    ["[" * 100_000, '[{"hook": ' + "1" * 6000 + "}]", "no es JSON", '{"hook": "x"}'],
    ids=["anidado", "cifras", "texto", "objeto"],
)
def test_una_lista_de_eventos_ilegible_es_desconocida(tmp_path, salida):
    datos, (h,) = _revisar(cron, tmp_path, eventos=(salida, "", 0))
    assert datos["eventos"] is None
    assert h.riesgo == "info" and "tareas programadas" in h.evidencia


# Criterio 3: sin la tabla de Action Scheduler no falla


@_SERVIDOR
def test_sin_la_tabla_de_action_scheduler_no_falla(tmp_path):
    datos, hallazgos = _revisar(cron, tmp_path, previo=_opciones())
    assert datos["acciones"] is False and hallazgos == []


@_SERVIDOR
def test_una_tabla_parecida_no_es_la_de_action_scheduler(tmp_path):
    previo = "$wpdb->base->exec('CREATE TABLE wpXactionschedulerXactions (status TEXT)');\n"
    datos, hallazgos = _revisar(cron, tmp_path, previo=previo)
    assert datos["acciones"] is False and hallazgos == []


@_SERVIDOR
def test_las_acciones_fallidas_y_vencidas_se_cuentan(tmp_path):
    previo = _acciones(
        ("failed", _hace(5)), ("failed", _hace(9000)),
        ("pending", _hace(61)), ("pending", _hace(600)), ("pending", _hace(9000)),
        # No cuentan: aún a tiempo, sin fecha o ya terminadas.
        ("pending", _hace(59)), ("pending", _hace(-60)), ("pending", "0000-00-00 00:00:00"),
        ("complete", _hace(9000)),
    )
    datos, hallazgos = _revisar(cron, tmp_path, previo=previo)
    assert datos["acciones"] == {"fallidas": 2, "vencidas": 3}
    vencidas, fallidas = hallazgos
    assert (vencidas.riesgo, vencidas.orden) == ("medio", "wie cron run ejemplo.com")
    assert vencidas.evidencia.startswith("3 ")
    assert (fallidas.riesgo, fallidas.orden) == ("bajo", "")
    assert fallidas.evidencia.startswith("2 ")


@_SERVIDOR
def test_si_la_consulta_de_acciones_falla_no_vale_cero(tmp_path):
    previo = "$wpdb->base->exec('CREATE TABLE wp_actionscheduler_actions (otra TEXT)');\n"
    datos, (h,) = _revisar(cron, tmp_path, previo=previo)
    assert datos["acciones"] is None
    assert h.riesgo == "info" and "Action Scheduler" in h.evidencia


@_SERVIDOR
@pytest.mark.parametrize("consulta", ["SHOW TABLES", "'failed'", "'pending'"])
def test_una_consulta_de_acciones_perdida_sin_error_no_es_todo_bien(tmp_path, consulta):
    previo = _acciones(("failed", _hace(90)), ("pending", _hace(90)))
    previo += f'$wpdb->mudo = "{consulta}";\n'
    datos, (h,) = _revisar(cron, tmp_path, previo=previo)
    assert datos["acciones"] is None
    assert h.riesgo == "info" and "Action Scheduler" in h.evidencia


@_SERVIDOR
@pytest.mark.parametrize(
    "salida",
    [
        "[1]", "null", "7", '{"ahora": "1800000000"}', '{"ahora": ' + "1" * 6000 + "}",
        '{"ahora": 1e400, "acciones": [1]}',
        '{"acciones": {"fallidas": "3", "vencidas": null}}',
        "[" * 100_000 + "]" * 100_000,
    ],
    ids=["lista", "nulo", "numero", "texto", "cifras", "infinito", "acciones", "anidado"],
)
def test_unos_ajustes_de_cron_hostiles_son_desconocidos(tmp_path, salida):
    s, _ = _ejecutar(tmp_path, eventos=(json.dumps([_evento(minutos=90)]), "", 0))
    normal = s.remoto.run

    def run(script, *, entrada=None, **kwargs):
        if "eval-file" in script:
            return subprocess.CompletedProcess([], 0, f"WIE_JSON {salida}\n", "")
        return normal(script, entrada=entrada, **kwargs)

    s.remoto.run = run
    (h,) = cron.interpretar(cron.recoger(s), _HOY)
    assert (h.riesgo, h.confianza) == ("info", "desconocido")


# Lo que no se pudo leer no es un fallo del sitio


_A_MEDIAS = (
    "base.wp_posts\nerror    : Corrupt\n5865472\n"
    f'[{{"hook": "x", "next_run_gmt": "2020-01-01 00:00:00"}}]\nWIE_JSON {{"autoload": 9000000\nWIE\tfin\t0'
)


@_SERVIDOR
@pytest.mark.parametrize(
    "fallo", [(255, "", ""), (255, _A_MEDIAS, ""), "tiempo"], ids=["255", "a-medias", "tiempo"]
)
@pytest.mark.parametrize(
    "inspector, parte",
    [
        (database, "db size"), (database, "db check"), (database, "eval-file"),
        (cron, "cron event list"), (cron, "eval-file"),
    ],
    ids=["tamano", "tablas", "autoload", "eventos", "ajustes"],
)
def test_un_corte_en_una_orden_es_info(tmp_path, inspector, parte, fallo):
    _, (h,) = _revisar(
        inspector, tmp_path, cortar=lambda script: fallo if parte in script else None
    )
    assert (h.riesgo, h.confianza, h.orden) == ("info", "desconocido", "")
    assert "no he podido revisar" in h.evidencia


@_SERVIDOR
def test_check_no_da_nada_grave_si_se_corta_la_conexion(tmp_path):
    s, _ = _ejecutar(tmp_path, cortar=lambda script: (255, "", ""))
    datos, hallazgos = check.revisar(s, [database, cron], _HOY)
    assert hallazgos and all(h.riesgo == "info" for h in hallazgos) and datos == {}


@_SERVIDOR
def test_todo_va_con_limite_como_el_dueno_y_nunca_como_root(tmp_path):
    registro = tmp_path / "limites"
    falso = f'#!/bin/sh\nshift 2\necho "$*" >> "{registro}"\nshift\nexec "$@"\n'
    s, enviados = _ejecutar(tmp_path, extra_bin={"timeout": falso})
    database.recoger(s)
    cron.recoger(s)
    assert len(enviados) == 5 and all(
        k["como_dueno"] and k["sitio"] and k["timeout"] > 0 for _, k in enviados
    )
    limitadas = registro.read_text()
    for orden in ("db size", "db check", "eval-file -", "cron event list"):
        assert orden in limitadas


def test_van_detras_de_wordpress_y_lo_necesitan():
    assert inspectors.INSPECTORES[:5] == [server, php, wordpress, database, cron]
    assert web in inspectors.INSPECTORES
    assert (database.NOMBRE, cron.NOMBRE) == ("database", "cron")
    assert database.NECESITA_WORDPRESS and cron.NECESITA_WORDPRESS


@pytest.mark.parametrize("modulo", ["wie.inspectors.database", "wie.inspectors.cron"])
def test_se_puede_importar_el_primero(modulo):
    r = subprocess.run(
        [sys.executable, "-c", f"import {modulo}"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr
