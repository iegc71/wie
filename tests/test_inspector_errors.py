"""Inspector de errores: nada se conecta; los scripts se prueban en un `sh` local."""

import json
import os
import shutil
import subprocess
import sys
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from falsos import sitio_falso  # antes que wie.check
import wie.check as check
import wie.inspectors as inspectors
from wie.inspectors import cron, database, errors, php, server, web, wordpress
from wie.session import WieError

_HOY = date(2026, 12, 26)
_SH = pytest.mark.skipif(sys.platform == "win32", reason="ejecuta el script con sh")
_ZONA = timezone(timedelta(hours=5))  # la hora del servidor de pruebas; TZ=<+05>-5
_PRIVADO = (
    "203.0.113.77", "2001:db8::1", "juan.perez@correo.com", "https://", "tienda.example.org",
    "s3cr3t-token", "SELECT", "otrositio.com", "Juan Perez", "/pedido/",
)


def _ahora(horas=0):
    return datetime.now(timezone.utc) - timedelta(hours=horas)


def _nginx(mensaje, *, horas=1, cola=True):
    """Una línea como las que escribe nginx con lo que PHP-FPM manda a stderr."""
    fecha = _ahora(horas).astimezone(_ZONA).strftime("%Y/%m/%d %H:%M:%S")
    fin = (
        '" while reading response header from upstream, client: 203.0.113.77, '
        'server: tienda.example.org, request: "GET /pedido/?token=s3cr3t-token HTTP/2.0", '
        'host: "tienda.example.org", referrer: "https://otrositio.com/juan.perez@correo.com"'
    )
    return (
        f"{fecha} [error] 812#812: *5 FastCGI sent in stderr: \"PHP message: {mensaje}"
        + (fin if cola else "")
    )


def _debug(mensaje, *, horas=1, zona="UTC"):
    fecha = _ahora(horas).strftime("%d-%b-%Y %H:%M:%S")
    return f"[{fecha} {zona}] {mensaje}"


def _fatal(ruta, linea=12, tipo="Fatal error", texto="Uncaught Error: algo"):
    return f"PHP {tipo}:  {texto} in {ruta}:{linea}"


def _aviso(ruta, linea=3, texto="Undefined variable $x"):
    return f"PHP Warning:  {texto} in {ruta} on line {linea}"


def _plugin(tmp_path, nombre="formularios-x", fichero="inc/envio.php"):
    return f"{tmp_path}/htdocs/wp-content/plugins/{nombre}/{fichero}"


def _ejecutar(
    tmp_path, *, nginx=(), debug=None, root=True, wordops=True, vhost=None, nombre_log=None,
    cortar=None, preparar=None,
):
    """`recoger` de principio a fin sobre un /etc/nginx y un /var/log de `tmp_path`.

    `nginx` son las líneas (texto o bytes) del registro; None si no existe.
    `vhost` es el texto del vhost; `{log}` se cambia por la carpeta de registros.
    `cortar(script)` puede devolver (código, salida) para simular un fallo de SSH.
    """
    etc = tmp_path / "etc" / "nginx"
    logs = tmp_path / "log"
    for carpeta in (etc / "sites-enabled", etc / "conf.d", logs / "nginx", tmp_path / "htdocs"):
        carpeta.mkdir(parents=True, exist_ok=True)
    if vhost is not None:
        (etc / "sites-enabled" / "ejemplo.com").write_text(vhost.replace("{log}", str(logs)))
    if nginx is not None:
        ruta = logs / "nginx" / (nombre_log or "ejemplo.com.error.log")
        ruta.write_bytes(
            b"".join((l if isinstance(l, bytes) else l.encode()) + b"\n" for l in nginx)
        )
    if debug is not None:
        contenido = tmp_path / "htdocs" / "wp-content"
        contenido.mkdir(exist_ok=True)
        (contenido / "debug.log").write_bytes(
            b"".join((l if isinstance(l, bytes) else l.encode()) + b"\n" for l in debug)
        )
    if preparar is not None:
        preparar(tmp_path)

    s = sitio_falso([])
    s.root = root
    s.wordops = wordops
    s.remoto.root = str(tmp_path / "htdocs")
    enviados = []

    def lanzar(script, **kwargs):
        enviados.append((script, kwargs))
        if cortar is not None and (fallo := cortar(script)) is not None:
            if fallo == "tiempo":
                raise WieError("el VPS tardó demasiado en responder.")
            return subprocess.CompletedProcess([], fallo[0], fallo[1], "")
        local = script.replace("/etc/nginx", str(etc)).replace("/var/log", str(logs))
        if kwargs.get("sitio", True):
            local = s.remoto.cabecera() + local
        r = subprocess.run(
            [shutil.which("sh"), "-c", local],
            env={"PATH": "/usr/bin:/bin", "TZ": "<+05>-5"},
            capture_output=True, check=False,
        )
        return subprocess.CompletedProcess(
            [], r.returncode, r.stdout.decode("utf-8", "replace"),
            r.stderr.decode("utf-8", "replace"),
        )

    def como_root(script, **kwargs):
        return lanzar(script, como_root=True, sitio=False, **kwargs)

    s.remoto.run = lanzar
    s.remoto.como_root = como_root
    return s, enviados


def _revisar(tmp_path, **opciones):
    s, _ = _ejecutar(tmp_path, **opciones)
    datos = errors.recoger(s)
    return datos, errors.interpretar(datos, _HOY)


def _todo(datos, hallazgos) -> str:
    """Lo que sale por pantalla y por `--json`."""
    return json.dumps(
        {"datos": datos, "hallazgos": [asdict(h) for h in hallazgos]}, ensure_ascii=False
    )


# Criterio 1: el mismo fallo, una sola línea


@_SH
def test_cuarenta_veces_el_mismo_fallo_es_una_linea(tmp_path):
    lineas = [_nginx(_fatal(_plugin(tmp_path)), horas=i % 5) for i in range(40)]
    datos, hallazgos = _revisar(tmp_path, nginx=lineas)
    (h,) = hallazgos
    assert h.riesgo == "alto" and "40 veces" in h.evidencia
    (grupo,) = datos["errores"]
    assert grupo["veces"] == 40 and grupo["linea"] == 12


@_SH
def test_se_suman_los_dos_registros(tmp_path):
    ruta = _plugin(tmp_path)
    datos, (h,) = _revisar(
        tmp_path, nginx=[_nginx(_fatal(ruta))] * 15, debug=[_debug(_fatal(ruta))] * 25,
    )
    assert "40 veces" in h.evidencia


@_SH
def test_la_ultima_fecha_es_la_mas_reciente_en_utc(tmp_path):
    ruta = _plugin(tmp_path)
    reciente = _ahora(2)
    datos, _ = _revisar(
        tmp_path, nginx=[_nginx(_fatal(ruta), horas=2), _nginx(_fatal(ruta), horas=30)],
    )
    ultima = datetime.fromisoformat(datos["errores"][0]["ultima"])
    assert abs((ultima - reciente).total_seconds()) < 60


@_SH
def test_en_dos_lineas_distintas_son_dos_grupos(tmp_path):
    ruta = _plugin(tmp_path)
    datos, hallazgos = _revisar(
        tmp_path, debug=[_debug(_fatal(ruta, 1)), _debug(_fatal(ruta, 2))],
    )
    assert len(hallazgos) == 2 and all("1 vez" in h.evidencia for h in hallazgos)


# Lo que no se puede enseñar no se une entre sí


@_SH
@pytest.mark.parametrize(
    "una, otra",
    [
        ("{r}/vendor/a.php", "{r}/tools/b.php"),
        ("{r}/blog/wp-includes/a.php", "{r}/blog/wp-includes/b.php"),
        ("/srv/comun/a.php", "/srv/comun/b.php"),
    ],
    ids=["vendor-y-tools", "en-subcarpeta", "fuera-de-la-raiz"],
)
def test_dos_ficheros_que_no_se_ensenan_son_dos_fallos(tmp_path, una, otra):
    rutas = [r.replace("{r}", f"{tmp_path}/htdocs") for r in (una, otra)]
    datos, hallazgos = _revisar(tmp_path, nginx=[_nginx(_fatal(r)) for r in rutas])
    assert len(hallazgos) == 2
    for h in hallazgos:
        assert "en un fichero fuera de las carpetas de WordPress, línea 12: 1 vez" in h.evidencia
    texto = _todo(datos, hallazgos)
    for trozo in ("a.php", "b.php", "vendor", "tools", "blog", "comun", str(tmp_path)):
        assert trozo not in texto
    assert all("ruta" not in grupo for grupo in datos["errores"])


@_SH
def test_el_mismo_fichero_que_no_se_ensena_se_suma_entre_los_dos_registros(tmp_path):
    ruta = f"{tmp_path}/htdocs/vendor/a.php"
    datos, (h,) = _revisar(
        tmp_path, nginx=[_nginx(_fatal(ruta))], debug=[_debug(_fatal(ruta))],
    )
    assert "2 veces" in h.evidencia and "vendor" not in _todo(datos, [h])


@_SH
def test_dos_nombres_ocultos_son_dos_fallos(tmp_path):
    rutas = [_plugin(tmp_path, "x", f"{nombre}@correo.com.php") for nombre in ("ana", "luis")]
    datos, hallazgos = _revisar(tmp_path, debug=[_debug(_fatal(r)) for r in rutas])
    assert len(hallazgos) == 2
    assert all("un fichero cuyo nombre no muestro, línea 12" in h.evidencia for h in hallazgos)
    assert "correo" not in _todo(datos, hallazgos)


# Criterio 2: ni IP, ni correos, ni URL, tampoco en el JSON


@_SH
def test_no_salen_ip_correos_url_ni_el_mensaje(tmp_path):
    ruta = _plugin(tmp_path)
    mensajes = [
        "Uncaught Exception: cliente Juan Perez juan.perez@correo.com desde 2001:db8::1",
        "SELECT * FROM wp_users WHERE user_email = 'juan.perez@correo.com'",
        "failed to open https://tienda.example.org/pedido/?k=s3cr3t-token in /home/otrositio.com/x",
    ]
    lineas = [_nginx(_fatal(ruta, texto=m)) for m in mensajes]
    lineas += [
        _nginx(_aviso(ruta, texto=mensajes[2])),
        '2026/12/26 10:00:00 [error] 1#1: *1 open() "/pedido/juan.perez@correo.com" failed, '
        "client: 2001:db8::1",
    ]
    datos, hallazgos = _revisar(
        tmp_path, nginx=lineas, debug=[_debug(_fatal(ruta, texto=mensajes[0]))],
    )
    assert hallazgos
    texto = _todo(datos, hallazgos)
    for privado in _PRIVADO:
        assert privado not in texto
    assert str(tmp_path) not in texto


@_SH
@pytest.mark.parametrize(
    "ruta",
    [
        "{r}/wp-content/plugins/juan.perez@correo.com/a.php",
        "{r}/wp-content/plugins/203.0.113.77/a.php",
        "{r}/wp-content/plugins/x/203.0.113.77.php",
        "{r}/wp-content/plugins/x/%40juan.perez.php",
        "{r}/wp-content/uploads/pedido/Juan Perez/a.php",
        "{r}/wp-content/cache/wp-rocket/tienda.example.org/pedido/a.php",
        "/var/www/otrositio.com/htdocs/a.php",
        "/home/juan.perez@correo.com/a.php",
    ],
)
def test_una_ruta_con_datos_personales_no_se_muestra(tmp_path, ruta):
    ruta = ruta.replace("{r}", f"{tmp_path}/htdocs")
    datos, hallazgos = _revisar(tmp_path, debug=[_debug(_fatal(ruta))])
    assert [h.riesgo for h in hallazgos] == ["alto"]
    texto = _todo(datos, hallazgos)
    for privado in _PRIVADO:
        assert privado not in texto


@_SH
def test_el_json_de_check_tampoco_los_lleva(tmp_path, monkeypatch):
    s, _ = _ejecutar(tmp_path, nginx=[_nginx(_fatal(_plugin(tmp_path)))])
    datos, hallazgos = check.revisar(s, [errors], _HOY)
    texto = json.dumps(check._limpiar([datos, [asdict(h) for h in hallazgos]]))
    assert "formularios-x" in texto
    for privado in _PRIVADO:
        assert privado not in texto


# Criterio 3: la carpeta del plugin


@_SH
def test_el_plugin_sale_con_su_carpeta(tmp_path):
    datos, (h,) = _revisar(tmp_path, nginx=[_nginx(_fatal(_plugin(tmp_path)))])
    assert h.recurso == "plugin formularios-x"
    assert "inc/envio.php" in h.evidencia and "línea 12" in h.evidencia
    assert datos["errores"][0]["componente"] == "formularios-x"


@_SH
@pytest.mark.parametrize(
    "relativa, recurso, fichero",
    [
        ("wp-content/themes/mi-tema/functions.php", "tema mi-tema", "functions.php"),
        ("wp-content/mu-plugins/ajustes/a.php", "mu-plugin ajustes", "a.php"),
        ("wp-content/plugins/hello.php", "plugin hello.php", ""),
        ("wp-content/plugins/mi plugin (2)/a.php", "plugin mi plugin (2)", "a.php"),
        ("wp-includes/functions.php", "PHP", "wp-includes/functions.php"),
        ("wp-content/object-cache.php", "PHP", "wp-content/object-cache.php"),
        ("wp-content/uploads/2026/12/x.php", "PHP", "wp-content/uploads/…"),
    ],
)
def test_componente_y_fichero(tmp_path, relativa, recurso, fichero):
    datos, (h,) = _revisar(tmp_path, nginx=[_nginx(_fatal(f"{tmp_path}/htdocs/{relativa}"))])
    assert h.recurso == recurso and datos["errores"][0]["fichero"] == fichero


# Formatos de PHP


@_SH
def test_parse_error_on_line(tmp_path):
    mensaje = f"PHP Parse error:  syntax error, unexpected '}}' in {_plugin(tmp_path)} on line 7"
    datos, (h,) = _revisar(tmp_path, nginx=[_nginx(mensaje)])
    assert h.riesgo == "alto" and "Parse error" in h.evidencia and "línea 7" in h.evidencia


@_SH
def test_la_traza_no_cambia_el_sitio_del_fallo(tmp_path):
    ruta = _plugin(tmp_path)
    otra = f"{tmp_path}/htdocs/wp-settings.php"
    lineas = [
        _nginx(_fatal(ruta), cola=False),
        "Stack trace:",
        f"#0 {otra}(473): include_once()",
        "#1 {main}",
        f'  thrown in {ruta} on line 12" while reading response header from upstream, '
        "client: 203.0.113.77",
    ]
    datos, (h,) = _revisar(tmp_path, nginx=lineas)
    assert h.recurso == "plugin formularios-x" and "1 vez" in h.evidencia


@_SH
def test_un_mensaje_de_varias_lineas_toma_el_sitio_de_thrown_in(tmp_path):
    ruta = _plugin(tmp_path)
    fecha = _debug("PHP Fatal error:  Uncaught Exception: primera")
    datos, (h,) = _revisar(
        tmp_path, debug=[fecha, "segunda", "Stack trace:", f"  thrown in {ruta} on line 9"],
    )
    assert h.recurso == "plugin formularios-x" and "línea 9" in h.evidencia


@_SH
def test_varios_mensajes_en_la_misma_linea(tmp_path):
    a = _plugin(tmp_path, "uno")
    b = _plugin(tmp_path, "dos")
    mensaje = (
        f"{_aviso(a)}; PHP message: PHP Notice:  nada in {b} on line 5; PHP message: {_fatal(b)}"
    )
    lineas = [_nginx(mensaje, cola=False), f"PHP message: {_aviso(a)}" + '" while reading upstream']
    datos, hallazgos = _revisar(tmp_path, nginx=lineas)
    assert [(h.riesgo, h.recurso) for h in hallazgos] == [
        ("alto", "plugin dos"), ("bajo", "plugin uno"),
    ]
    assert "2 veces" in hallazgos[1].evidencia and "línea 3" in hallazgos[1].evidencia


@_SH
def test_el_codigo_evaluado_da_el_fichero_que_lo_evalua(tmp_path):
    ruta = _plugin(tmp_path)
    mensaje = f"PHP Fatal error:  x in {ruta}(33) : eval()'d code on line 1"
    datos, (h,) = _revisar(tmp_path, nginx=[_nginx(mensaje)])
    assert h.recurso == "plugin formularios-x" and "línea 33" in h.evidencia


@_SH
def test_un_fatal_sin_sitio_tambien_cuenta_en_el_registro_propio(tmp_path):
    datos, (h,) = _revisar(tmp_path, nginx=[_nginx("PHP Fatal error:  " + "x" * 3000, cola=False)])
    assert h.riesgo == "alto" and h.recurso == "PHP"
    assert "xxx" not in _todo(datos, [h])


@_SH
def test_en_debug_log_un_mensaje_enorme_conserva_el_sitio(tmp_path):
    texto = "Uncaught Exception: " + "y" * 200_000
    datos, (h,) = _revisar(tmp_path, debug=[_debug(_fatal(_plugin(tmp_path), texto=texto))])
    assert h.recurso == "plugin formularios-x"


# Riesgos


@_SH
def test_solo_es_alto_en_las_ultimas_24_horas(tmp_path):
    nueva = _plugin(tmp_path, "nuevo")
    vieja = _plugin(tmp_path, "viejo")
    lineas = [_nginx(_fatal(nueva), horas=23), _nginx(_fatal(vieja), horas=25)]
    datos, hallazgos = _revisar(tmp_path, nginx=lineas)
    assert [h.recurso for h in hallazgos] == ["plugin nuevo"]
    assert {g["componente"] for g in datos["errores"]} == {"nuevo", "viejo"}


@_SH
def test_debug_log_va_en_utc(tmp_path):
    lineas = [
        _debug(_fatal(_plugin(tmp_path, "nuevo")), horas=23),
        _debug(_fatal(_plugin(tmp_path, "viejo")), horas=25),
    ]
    _, hallazgos = _revisar(tmp_path, debug=lineas)
    assert [h.recurso for h in hallazgos] == ["plugin nuevo"]


@_SH
@pytest.mark.parametrize("zona", ["America/Havana", "+05:00"])
def test_otra_zona_en_debug_log_es_la_hora_del_servidor(tmp_path, zona):
    cuando = _ahora(2)
    fecha = cuando.astimezone(_ZONA).strftime("%d-%b-%Y %H:%M:%S")
    linea = f"[{fecha} {zona}] {_fatal(_plugin(tmp_path))}"
    datos, _ = _revisar(tmp_path, debug=[linea])
    ultima = datetime.fromisoformat(datos["errores"][0]["ultima"])
    assert abs((ultima - cuando).total_seconds()) < 60


@_SH
def test_de_los_avisos_solo_los_tres_mas_repetidos(tmp_path):
    lineas = []
    for veces, nombre in enumerate(("a", "b", "c", "d", "e"), start=1):
        lineas += [_nginx(_aviso(_plugin(tmp_path, nombre)), horas=100)] * veces
    datos, hallazgos = _revisar(tmp_path, nginx=lineas)
    assert [(h.riesgo, h.recurso) for h in hallazgos] == [
        ("bajo", "plugin e"), ("bajo", "plugin d"), ("bajo", "plugin c"),
    ]
    assert len(datos["errores"]) == 5


# De qué sitio es cada línea


_VHOST = "server {\n  server_name ejemplo.com;\n  error_log {log}/nginx/LOG warn;\n}\n"


@_SH
def test_sin_wordops_se_usa_el_error_log_del_vhost(tmp_path):
    datos, (h,) = _revisar(
        tmp_path, wordops=False, vhost=_VHOST.replace("LOG", "compartido.log"),
        nombre_log="compartido.log", nginx=[_nginx(_fatal(_plugin(tmp_path)))],
    )
    assert h.recurso == "plugin formularios-x"


@_SH
def test_en_un_registro_compartido_solo_cuenta_lo_de_este_sitio(tmp_path):
    ajenas = [
        "/var/www/otrositio.com/htdocs/wp-content/plugins/ajeno/a.php",
        f"{tmp_path}/htdocs/otro/wp-content/plugins/ajeno/a.php",
        f"{tmp_path}/htdocs/../otrositio.com/wp-content/plugins/ajeno/a.php",
        f"{tmp_path}/htdocs-2/wp-content/plugins/ajeno/a.php",
    ]
    lineas = [_nginx(_fatal(ruta)) for ruta in ajenas]
    lineas += [_nginx("PHP Fatal error:  sin sitio", cola=False)]
    lineas += [_nginx(_fatal(_plugin(tmp_path)))]
    datos, (h,) = _revisar(
        tmp_path, wordops=False, vhost=_VHOST.replace("LOG", "error.log"),
        nombre_log="error.log", nginx=lineas,
    )
    assert h.recurso == "plugin formularios-x" and "ajeno" not in _todo(datos, [h])


@_SH
def test_el_registro_de_un_dominio_mas_largo_no_es_el_propio(tmp_path):
    ajena = "/var/www/ejemplo.com.ec/htdocs/wp-content/plugins/ajeno/a.php"
    datos, hallazgos = _revisar(
        tmp_path, wordops=False, vhost=_VHOST.replace("LOG", "ejemplo.com.ec.error.log"),
        nombre_log="ejemplo.com.ec.error.log", nginx=[_nginx(_fatal(ajena))],
    )
    assert datos["errores"] == [] and hallazgos == []


@_SH
def test_el_registro_con_el_nombre_del_dominio_es_propio(tmp_path):
    datos, (h,) = _revisar(
        tmp_path, wordops=False, vhost=_VHOST.replace("LOG", "ejemplo.com.error.log"),
        nginx=[_nginx("PHP Fatal error:  sin sitio", cola=False)],
    )
    assert h.riesgo == "alto"


def _bloque(nombres, log=None, extra=""):
    registro = f"  error_log {{log}}/nginx/{log};\n" if log else ""
    return f"server {{\n  server_name {nombres};\n{registro}{extra}}}\n"


def _otro_registro(nombre, *lineas):
    def escribir(carpeta):
        (carpeta / "log" / "nginx" / nombre).write_text("".join(f"{l}\n" for l in lineas))

    return escribir


@_SH
def test_con_dos_bloques_se_lee_el_del_sitio_y_no_el_primero(tmp_path):
    vhost = _bloque("otro.com", "otro.com.error.log") + _bloque(
        "ejemplo.com www.ejemplo.com", "ejemplo.com.error.log",
    )
    s, enviados = _ejecutar(
        tmp_path, wordops=False, vhost=vhost, nginx=[_nginx(_fatal(_plugin(tmp_path)))],
        preparar=_otro_registro(
            "otro.com.error.log", _nginx(_fatal("/var/www/otro/wp-content/plugins/ajeno/a.php")),
        ),
    )
    datos = errors.recoger(s)
    (h,) = errors.interpretar(datos, _HOY)
    assert h.recurso == "plugin formularios-x" and h.riesgo == "alto"
    assert datos["registros"]["nginx"] == "ok" and "ajeno" not in _todo(datos, [h])


@_SH
@pytest.mark.parametrize("log_del_80", [None, "redireccion.log"])
def test_un_bloque_de_redireccion_delante_no_tapa_al_del_sitio(tmp_path, log_del_80):
    vhost = _bloque(
        "ejemplo.com", log_del_80, "  if ($host = ejemplo.com) { return 301 https://$host; }\n"
        "  listen 80;\n  return 404; # certbot\n",
    ) + _bloque("ejemplo.com", "ssl.log", "  location ~ \\.php$ { fastcgi_pass php; }\n")
    preparar = _otro_registro("ssl.log", _nginx(_fatal(_plugin(tmp_path))))
    if log_del_80:
        def preparar(carpeta, escribir=preparar):
            escribir(carpeta)
            (carpeta / "log" / "nginx" / log_del_80).touch()

    datos, (h,) = _revisar(tmp_path, wordops=False, vhost=vhost, nginx=None, preparar=preparar)
    assert h.recurso == "plugin formularios-x" and datos["registros"]["nginx"] == "ok"


@_SH
def test_si_el_bloque_del_sitio_no_tiene_error_log_no_vale_el_de_otro(tmp_path):
    vhost = _bloque("otro.com", "otro.com.error.log") + _bloque("ejemplo.com")
    datos, (h,) = _revisar(
        tmp_path, wordops=False, vhost=vhost, nginx=None,
        preparar=_otro_registro("otro.com.error.log", "-"),
    )
    assert datos["registros"]["nginx"] == "sin_registro"
    assert (h.riesgo, h.confianza) == ("info", "desconocido")


@_SH
def test_un_bloque_que_sirve_el_sitio_sin_error_log_se_avisa(tmp_path):
    vhost = _bloque("ejemplo.com", "a.log") + _bloque("ejemplo.com")
    datos, (h,) = _revisar(
        tmp_path, wordops=False, vhost=vhost, nginx=None, preparar=_otro_registro("a.log", "-"),
    )
    assert datos["registros"]["nginx"] == "sin_registro" and h.riesgo == "info"


@_SH
def test_se_leen_todos_los_registros_del_sitio_y_el_que_falta_se_avisa(tmp_path):
    vhost = (
        _bloque("ejemplo.com", "a.log") + _bloque("ejemplo.com", "falta.log")
        + _bloque("ejemplo.com", "b.log")
    )

    def escribir(carpeta):
        _otro_registro("a.log", _nginx(_fatal(_plugin(carpeta, "uno"))))(carpeta)
        _otro_registro("b.log", _nginx(_fatal(_plugin(carpeta, "dos"))))(carpeta)

    datos, hallazgos = _revisar(tmp_path, wordops=False, vhost=vhost, nginx=None, preparar=escribir)
    assert sorted((h.riesgo, h.recurso) for h in hallazgos) == [
        ("alto", "plugin dos"), ("alto", "plugin uno"), ("info", "registros"),
    ]
    assert datos["registros"]["nginx"] == "no_existe"


@_SH
def test_el_mismo_registro_por_dos_rutas_cuenta_una_vez(tmp_path):
    vhost = _bloque("ejemplo.com", "a.log") + _bloque("ejemplo.com", "enlace.log")

    def escribir(carpeta):
        _otro_registro("a.log", _nginx(_fatal(_plugin(carpeta))))(carpeta)
        (carpeta / "log" / "nginx" / "enlace.log").symlink_to("a.log")

    _, (h,) = _revisar(tmp_path, wordops=False, vhost=vhost, nginx=None, preparar=escribir)
    assert "1 vez" in h.evidencia


@_SH
@pytest.mark.parametrize(
    "vhost",
    [
        "server{server_name ejemplo.com;error_log {log}/nginx/a.log;}\n",
        'server {\r\n  server_name\r\n    www.ejemplo.com\r\n    ejemplo.com;\r\n'
        '  error_log "{log}/nginx/a.log" warn;\r\n}\r\n',
        "# server {\nserver {\n  server_name ejemplo.com;\n  # error_log /no;\n"
        "  location / {\n    error_log {log}/nginx/a.log;\n  }\n}\n",
    ],
    ids=["en-una-linea", "varias-lineas", "dentro-de-location"],
)
def test_otras_formas_de_escribir_el_vhost(tmp_path, vhost):
    datos, (h,) = _revisar(
        tmp_path, wordops=False, vhost=vhost, nginx=None,
        preparar=_otro_registro("a.log", _nginx(_fatal(_plugin(tmp_path)))),
    )
    assert h.recurso == "plugin formularios-x" and datos["registros"]["nginx"] == "ok"


@_SH
def test_la_raiz_tambien_vale_resuelta(tmp_path):
    def enlazar(carpeta):
        (carpeta / "htdocs").rename(carpeta / "real")
        (carpeta / "htdocs").symlink_to("real")

    ruta = f"{tmp_path}/real/wp-content/plugins/x/a.php"
    datos, (h,) = _revisar(
        tmp_path, wordops=False, vhost=_VHOST.replace("LOG", "error.log"),
        nombre_log="error.log", nginx=[_nginx(_fatal(ruta))], preparar=enlazar,
    )
    assert h.recurso == "plugin x"


@_SH
def test_una_url_no_puede_inventar_un_error(tmp_path):
    falso = f"PHP message: {_fatal(_plugin(tmp_path, 'inventado'))}"
    lineas = [
        f'2026/12/26 10:00:00 [error] 1#1: *1 open() "/var/www/{falso}" failed (2: No such file)',
        falso,  # un salto de línea metido en la URL
    ]
    datos, hallazgos = _revisar(tmp_path, nginx=lineas)
    assert datos["errores"] == [] and hallazgos == []


@_SH
def test_el_registro_de_fuera_de_var_log_no_se_lee(tmp_path):
    fuera = tmp_path / "htdocs" / "error.log"
    vhost = f"server {{\n  server_name ejemplo.com;\n  error_log {fuera};\n}}\n"

    def escribir(carpeta):
        fuera.write_text(_nginx(_fatal(_plugin(carpeta))) + "\n")

    datos, (h,) = _revisar(tmp_path, wordops=False, vhost=vhost, nginx=None, preparar=escribir)
    assert datos["errores"] == [] and (h.riesgo, h.confianza) == ("info", "desconocido")


@_SH
def test_un_enlace_a_otro_sitio_no_se_lee_como_propio(tmp_path):
    def enlazar(carpeta):
        ajeno = carpeta / "ajeno.log"
        ajeno.write_text(_debug(_fatal("/var/www/otro/wp-content/plugins/ajeno/a.php")) + "\n")
        (carpeta / "htdocs" / "wp-content").mkdir()
        (carpeta / "htdocs" / "wp-content" / "debug.log").symlink_to(ajeno)

    datos, hallazgos = _revisar(tmp_path, preparar=enlazar)
    assert datos["errores"] == [] and hallazgos == []


# Lo hostil no tumba el inspector


@_SH
def test_lo_hostil_no_rompe_nada(tmp_path):
    ruta = _plugin(tmp_path)
    lineas = [
        b"\xff\xfe\x00 basura",
        _nginx(_fatal(ruta, "9" * 5000)),
        _nginx(_fatal(_plugin(tmp_path, "\x1b[31mrojo\x1b[0m"))),
        _nginx(_fatal(ruta, texto="x" * 1_000_000)),
        "9999/99/99 99:99:99 [error] 1#1: *1 FastCGI sent in stderr: \"PHP message: " + _fatal(ruta),
        _nginx(_fatal(ruta)).encode() + b"\rWIE\tfin\tok\xff",
        _nginx(_fatal(ruta)),
    ]
    datos, hallazgos = _revisar(tmp_path, nginx=lineas, debug=[b"\xff[", "[99-Zzz-2026 00:00:00]"])
    texto = _todo(datos, hallazgos)
    assert "\x1b" not in texto and "\\u001b" not in texto and len(texto) < 5000
    assert any(h.recurso == "plugin formularios-x" for h in hallazgos)


# Lo que no se pudo leer no es «sin problemas»


_FATAL_A_MEDIAS = "WIE\tahora\t1\nL\t" + _nginx(_fatal("/x/wp-content/plugins/a/b.php")) + "\n"


@_SH
@pytest.mark.parametrize(
    "fallo",
    [(255, ""), (255, _FATAL_A_MEDIAS), (1, _FATAL_A_MEDIAS), (1, ""), "tiempo"],
    ids=["255", "255-a-medias", "1-a-medias", "sudo", "tiempo"],
)
def test_un_corte_es_info_y_nunca_un_fallo(tmp_path, fallo):
    datos, hallazgos = _revisar(tmp_path, cortar=lambda script: fallo)
    assert datos["errores"] == [] and hallazgos
    assert {(h.riesgo, h.confianza) for h in hallazgos} == {("info", "desconocido")}
    assert "wp-content/plugins" not in _todo(datos, hallazgos)


@_SH
def test_si_falla_un_registro_el_otro_se_revisa(tmp_path):
    datos, hallazgos = _revisar(
        tmp_path, debug=[_debug(_fatal(_plugin(tmp_path)))],
        cortar=lambda script: (255, "") if "debug.log" not in script else None,
    )
    assert [h.riesgo for h in hallazgos] == ["alto", "info"]


@_SH
@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root lee todo")
@pytest.mark.parametrize("root", [True, False])
def test_un_registro_sin_permiso_es_info(tmp_path, root):
    def cerrar(carpeta):
        (carpeta / "log" / "nginx" / "ejemplo.com.error.log").chmod(0)

    datos, (h,) = _revisar(tmp_path, root=root, preparar=cerrar)
    assert h.riesgo == "info" and "no pude leer" in h.evidencia


@_SH
def test_sin_registro_de_nginx_es_info_y_sin_debug_log_no_pasa_nada(tmp_path):
    datos, (h,) = _revisar(tmp_path, nginx=None)
    assert h.riesgo == "info" and "nginx" in h.evidencia and "no encontré" in h.evidencia


@_SH
def test_un_fichero_que_el_vhost_nombra_y_no_esta_es_info(tmp_path):
    datos, (h,) = _revisar(
        tmp_path, wordops=False, vhost=_VHOST.replace("LOG", "falta.log"), nginx=None,
    )
    assert datos["registros"]["nginx"] == "no_existe"
    assert h.riesgo == "info" and "no encontré" in h.evidencia


@_SH
def test_registros_sin_errores_no_dan_hallazgos(tmp_path):
    datos, hallazgos = _revisar(tmp_path, debug=[_debug("WordPress database error algo")])
    assert hallazgos == []


@_SH
def test_nginx_va_como_root_y_debug_log_como_el_dueno(tmp_path):
    s, enviados = _ejecutar(tmp_path, debug=[])
    errors.recoger(s)
    (_, a), (_, b) = enviados
    assert a.get("como_root")
    assert not b.get("como_root") and b.get("como_dueno", True) and b.get("sitio", True)
    assert a["timeout"] > 0 and b["timeout"] > 0


@_SH
def test_solo_las_ultimas_5000_y_2000_lineas(tmp_path):
    vieja = _plugin(tmp_path, "vieja")
    datos, _ = _revisar(
        tmp_path,
        nginx=[_nginx(_fatal(vieja))] + [_nginx(_fatal(_plugin(tmp_path, "a")))] + ["-"] * 4999,
        debug=[_debug(_fatal(vieja))] + [_debug(_fatal(_plugin(tmp_path, "b")))] + ["-"] * 1999,
    )
    assert sorted(g["componente"] for g in datos["errores"]) == ["a", "b"]


@_SH
def test_sin_root_nginx_se_lee_con_el_usuario_de_la_conexion(tmp_path):
    s, enviados = _ejecutar(tmp_path, root=False, nginx=[_nginx(_fatal(_plugin(tmp_path)))])
    datos = errors.recoger(s)
    opciones = enviados[0][1]
    assert not opciones.get("como_root") and opciones["como_dueno"] is False
    assert opciones["sitio"] is False and len(datos["errores"]) == 1


def test_va_despues_de_cron_y_no_necesita_wordpress():
    assert inspectors.INSPECTORES[:6] == [server, php, wordpress, database, cron, errors]
    assert web in inspectors.INSPECTORES and errors.NOMBRE == "errors"
    assert not getattr(errors, "NECESITA_WORDPRESS", False)


def test_se_puede_importar_el_primero():
    r = subprocess.run(
        [sys.executable, "-c", "import wie.inspectors.errors"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr
