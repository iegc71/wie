"""Vulnerabilidades conocidas: nada se conecta; WPVulnerability y el VPS son falsos."""

import http.client
import io
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from falsos import sitio_falso  # antes que wie.check
from wie import finding, vulnerabilities
from wie.inspectors import wordpress

_HOY = date(2026, 12, 25)
_URL = "https://www.wpvulnerability.net/"


def _op(**cambios):
    return {"min_version": None, "min_operator": None, "max_version": "5.3.2",
            "max_operator": "lt", "unfixed": "0", **cambios}


def _fallo(cvss="9.8", **op):
    return {"name": "fallo", "operator": _op(**op), "impact": {"cvss": {"score": cvss}},
            "source": [{"name": "CVE-2026-0001", "link": "https://x"}]}


def _marca(dia: date) -> str:
    return str(int(datetime(dia.year, dia.month, dia.day, 12, tzinfo=timezone.utc).timestamp()))


def _respuesta(*fallos, closed=0, latest=None, error=0):
    return {"error": error, "data": {
        "name": "X", "latest": latest or _marca(date(2026, 11, 1)), "closed": closed,
        "closed_reason": "unknown", "vulnerability": list(fallos) or None,
    }}


@pytest.fixture(autouse=True)
def api(monkeypatch):
    """WPVulnerability y wordpress.org falsos.

    `api.fichas` es {"plugin/slug": respuesta}; una excepción se lanza tal cual y lo que
    no está se contesta sin fallos. wordpress.org confirma lo de `api.retirados`.
    """

    class Api:
        def __init__(self):
            self.fichas = {}
            self.retirados = set()
            self.pedidas = []

        def urlopen(self, peticion, timeout=None):
            url = peticion.full_url
            if url.startswith("https://api.wordpress.org/"):
                slug = url.rpartition("=")[2]
                ficha = {"error": "closed"} if slug in self.retirados else {"slug": slug}
                return io.BytesIO(json.dumps(ficha).encode())
            assert url.startswith(_URL), url
            self.pedidas.append((peticion, timeout))
            ficha = self.fichas.get(url.removeprefix(_URL).rstrip("/"), _respuesta())
            if isinstance(ficha, BaseException):
                raise ficha
            return io.BytesIO(ficha if isinstance(ficha, bytes) else json.dumps(ficha).encode())

    falsa = Api()
    monkeypatch.setattr(vulnerabilities.urllib.request, "urlopen", falsa.urlopen)
    return falsa


def _componente(nombre="formularios-x", version="5.3.1", **cambios):
    return {"name": nombre, "title": nombre, "status": "active", "version": version,
            "update": "none", "update_version": "", "requires_php": "7.4", **cambios}


def _sitio(plugins=(), temas=()):
    def lista(valor):
        return f"{json.dumps(list(valor))}\nWIE\tfin\t0\n"

    return sitio_falso([
        ("plugin list", 0, lista({"wporg_status": "active", **p} for p in plugins)),
        ("theme list", 0, lista(temas)),
    ])


def _hallazgos(plugins=(), temas=()):
    """Lo que `recoger` + `interpretar` dicen de las vulnerabilidades y los retirados."""
    datos = wordpress.recoger(_sitio(plugins, temas))
    # Las demás órdenes no contestan en este sitio falso: ese aviso no es de aquí.
    return [
        h for h in wordpress.interpretar(datos, _HOY)
        if not h.evidencia.startswith("no he podido revisar:")
    ]


# Criterio 1: el máximo `lt 5.3.2`


@pytest.mark.parametrize("version, marcada", [("5.3.1", True), ("5.3.2", False)])
def test_lt_5_3_2_marca_la_5_3_1_y_no_la_5_3_2(api, version, marcada):
    api.fichas["plugin/formularios-x"] = _respuesta(_fallo())
    assert vulnerabilities.afectada(version, _op()) is marcada
    hallazgos = _hallazgos([_componente(version=version)])
    assert [h.tipo for h in hallazgos] == (["vulnerabilidad"] if marcada else [])
    if marcada:
        (h,) = hallazgos
        assert h.recurso == "plugin formularios-x 5.3.1"
        assert h.evidencia == "fallo de seguridad conocido (CVSS 9,8), corregido en 5.3.2"
        assert (h.riesgo, h.confianza) == ("alto", "probable")
        assert h.orden == "wie update ejemplo.com --only formularios-x"


@pytest.mark.parametrize(
    "version, op, afectada",
    [
        ("2.0", {"max_version": "2.0", "max_operator": "le"}, True),
        ("2.0.1", {"max_version": "2.0", "max_operator": "le"}, False),
        ("1.5", {"min_version": "1.5", "min_operator": "ge"}, True),
        ("1.4", {"min_version": "1.5", "min_operator": "ge"}, False),
        ("1.5", {"min_version": "1.5", "min_operator": "gt"}, False),
        ("1.6", {"min_version": "1.5", "min_operator": "gt"}, True),
        ("3.0.0", {"max_version": "3.0", "max_operator": "eq"}, True),
        ("3.1", {"max_version": "3.0", "max_operator": "eq"}, False),
        ("9.9", {"max_version": None, "max_operator": None, "unfixed": "1"}, True),
        ("9.9", {"max_version": None, "max_operator": None, "unfixed": "0"}, False),
    ],
)
def test_afectada(version, op, afectada):
    assert vulnerabilities.afectada(version, _op(**op)) is afectada


@pytest.mark.parametrize(
    "a, b, esperado",
    [
        ("5.3", "5.3.0", 0), ("5.3.1", "5.3.2", -1), ("5.10", "5.9", 1), ("2", "10", -1),
        ("1.0rc1", "1.0", -1), ("1.0-beta", "1.0.0", -1), ("1.0-beta", "1.0-rc", -1),
        ("1.1rc1", "1.0", 1), ("1.0-RC2", "1.0-rc1", 1), ("1.09", "1.9", 0),
        ("1.010", "1.9", 1), ("1.00", "1", 0),
    ],
)
def test_comparar_versiones(a, b, esperado):
    assert vulnerabilities.comparar_versiones(a, b) == esperado
    assert vulnerabilities.comparar_versiones(b, a) == -esperado


# La tabla de riesgos


@pytest.mark.parametrize(
    "impacto, riesgo, nota",
    [
        ({"cvss": {"score": "7.0"}}, "alto", "CVSS 7,0"),
        ({"cvss": {"score": 6.9}}, "medio", "CVSS 6,9"),
        ([], "alto", "sin nota CVSS"),
        (None, "alto", "sin nota CVSS"),
        ({"cvss": {"score": "n/a"}}, "alto", "sin nota CVSS"),
        ({"cvss": []}, "alto", "sin nota CVSS"),
    ],
)
def test_el_riesgo_depende_de_la_nota(api, impacto, riesgo, nota):
    api.fichas["plugin/formularios-x"] = _respuesta({**_fallo(), "impact": impacto})
    (h,) = _hallazgos([_componente()])
    assert h.riesgo == riesgo and nota in h.evidencia


def test_un_fallo_sin_nota_pesa_aunque_otro_la_tenga_baja(api):
    sin_nota = _fallo(max_version="5.4")
    del sin_nota["impact"]
    api.fichas["plugin/formularios-x"] = _respuesta(_fallo("4.0", max_version="6.0"), sin_nota)
    (h,) = _hallazgos([_componente()])
    assert h.riesgo == "alto"
    assert h.evidencia == "2 fallos de seguridad conocidos (CVSS 4,0), corregidos en 6.0"


@pytest.mark.parametrize("cvss", ["2.0", "9.8"])
def test_sin_arreglo_es_alto_y_no_manda_actualizar(api, cvss):
    api.fichas["plugin/formularios-x"] = _respuesta(
        _fallo(cvss, max_version=None, max_operator=None, unfixed="1")
    )
    (h,) = _hallazgos([_componente()])
    assert (h.riesgo, h.orden) == ("alto", "")
    assert "sin arreglo" in h.evidencia and "Desactívalo" in h.recomendacion


def test_con_le_no_se_inventa_la_version_corregida(api):
    api.fichas["plugin/formularios-x"] = _respuesta(_fallo(max_operator="le"))
    (h,) = _hallazgos([_componente()])
    assert "corregido" not in h.evidencia


def test_los_temas_tambien_se_miran(api):
    api.fichas["theme/astra"] = _respuesta(_fallo())
    (h,) = _hallazgos(temas=[_componente("astra")])
    assert h.recurso == "tema astra 5.3.1"
    assert h.orden == "wie update ejemplo.com --only astra"


def test_sin_version_y_con_fallos_es_desconocido(api):
    api.fichas["plugin/formularios-x"] = _respuesta(_fallo())
    (h,) = _hallazgos([_componente(version="")])
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    assert "formularios-x" in h.evidencia


def test_dos_anos_sin_version_nueva_es_bajo(api):
    api.fichas["plugin/viejo"] = _respuesta(latest=_marca(date(2024, 12, 24)))
    api.fichas["plugin/justo"] = _respuesta(latest=_marca(date(2024, 12, 26)))
    (h,) = _hallazgos([_componente("viejo"), _componente("justo")])
    assert (h.recurso, h.riesgo, h.tipo) == ("plugin viejo", "bajo", "sin actualizar")
    assert "24-12-2024" in h.evidencia


@pytest.mark.parametrize("latest", [None, "", "0", "pronto", "9" * 30])
def test_latest_puede_faltar(api, latest):
    ficha = _respuesta()
    ficha["data"]["latest"] = latest
    if latest is None:
        del ficha["data"]["latest"]
    api.fichas["plugin/formularios-x"] = ficha
    assert _hallazgos([_componente()]) == []


@pytest.mark.parametrize("closed", [1, "1"])
def test_closed_es_retirado_aunque_wp_cli_no_lo_diga(api, closed):
    api.fichas["plugin/formularios-x"] = _respuesta(closed=closed)
    (h,) = _hallazgos([_componente()])
    assert (h.recurso, h.riesgo, h.tipo) == (
        "plugin formularios-x", "medio", "retirado del directorio"
    )
    assert "WPVulnerability" in h.evidencia


@pytest.mark.parametrize("confirmado", [True, False])
def test_un_retirado_se_avisa_una_sola_vez(api, confirmado):
    api.fichas["plugin/formularios-x"] = _respuesta(closed=1)
    if confirmado:
        api.retirados.add("formularios-x")
    hallazgos = _hallazgos([_componente(wporg_status="closed")])
    assert [(h.tipo, h.riesgo) for h in hallazgos] == [("retirado del directorio", "medio")]


def test_si_wordpress_org_no_contesta_manda_closed(api, monkeypatch):
    monkeypatch.setattr(wordpress, "_retirado", lambda slug: None)
    api.fichas["plugin/formularios-x"] = _respuesta(closed=1)
    hallazgos = _hallazgos([_componente(wporg_status="closed")])
    assert [h.tipo for h in hallazgos] == ["retirado del directorio"]


# Criterio 2: si la API falla, «desconocido»


_FALLAS = {
    "sin-red": urllib.error.URLError("sin red"),
    "tiempo": TimeoutError(),
    "cortada": http.client.IncompleteRead(b""),
    "500": urllib.error.HTTPError("u", 500, "mal", {}, None),
    "html": b"<html>Checking your browser</html>",
    "vacio": b"",
    "lista": b"[]",
    "sin-data": {"error": 0},
    "data-nula": {"error": 0, "data": None},
    "sin-vulnerability": {"error": 0, "data": {"name": "X"}},
    "vulnerability-rara": {"error": 0, "data": {"vulnerability": "muchas"}},
    "con-error": _respuesta(error=1),
    "muy-anidado": b"[" * 100_000,
}


@pytest.mark.parametrize("fallo", _FALLAS.values(), ids=_FALLAS.keys())
def test_si_la_api_falla_es_desconocido(api, fallo):
    api.fichas["plugin/formularios-x"] = fallo
    (h,) = _hallazgos([_componente()])
    assert (h.riesgo, h.confianza, h.orden) == ("info", "desconocido", "")
    assert "formularios-x" in h.evidencia and "fallos conocidos" in h.evidencia


def test_lo_que_falla_no_tapa_lo_que_contesta(api):
    api.fichas["plugin/roto"] = TimeoutError()
    api.fichas["theme/roto-tambien"] = TimeoutError()
    api.fichas["plugin/formularios-x"] = _respuesta(_fallo())
    hallazgos = _hallazgos(
        [_componente(), _componente("roto")], [_componente("roto-tambien")]
    )
    assert [h.riesgo for h in hallazgos] == ["alto", "info"]
    assert "roto" in hallazgos[1].evidencia and "roto-tambien" in hallazgos[1].evidencia


@pytest.mark.parametrize(
    "malo",
    [
        "texto",
        {"name": "sin operator"},
        {"operator": _op(max_operator="??")},
        {"operator": _op(max_operator=None)},
        {"operator": _op(max_version=["1"])},
    ],
    ids=["texto", "sin-operator", "operador-raro", "sin-operador", "version-rara"],
)
def test_un_fallo_que_no_se_entiende_no_se_da_por_bueno(api, malo):
    api.fichas["plugin/formularios-x"] = _respuesta(malo)
    (h,) = _hallazgos([_componente()])
    assert (h.riesgo, h.confianza) == ("info", "desconocido")
    api.fichas["plugin/otro"] = _respuesta(malo, _fallo())
    assert [h.riesgo for h in _hallazgos([_componente("otro")])] == ["alto", "info"]


# Criterio 3: 24 horas de caché


def _envejecer(horas):
    (fichero,) = (Path.home() / ".wie" / "cache" / "vuln").iterdir()
    antes = time.time() - horas * 3600
    os.utime(fichero, (antes, antes))


@pytest.mark.parametrize("horas, peticiones", [(0, 1), (23, 1), (25, 2)])
def test_una_respuesta_reciente_no_se_vuelve_a_pedir(api, horas, peticiones):
    api.fichas["plugin/formularios-x"] = _respuesta(_fallo())
    primero = _hallazgos([_componente()])
    _envejecer(horas)
    assert _hallazgos([_componente()]) == primero and len(primero) == 1
    assert len(api.pedidas) == peticiones


def test_un_plugin_y_un_tema_con_el_mismo_slug_no_comparten_cache(api):
    api.fichas["theme/x"] = _respuesta(_fallo())
    assert vulnerabilities.consultar("plugin", ["x"])["x"]["fallos"] == []
    assert len(vulnerabilities.consultar("theme", ["x"])["x"]["fallos"]) == 1
    assert len(api.pedidas) == 2


def test_un_fallo_de_la_api_no_se_guarda(api):
    api.fichas["plugin/x"] = TimeoutError()
    assert vulnerabilities.consultar("plugin", ["x"]) == {"x": None}
    api.fichas["plugin/x"] = _respuesta(error=1)
    assert vulnerabilities.consultar("plugin", ["x"]) == {"x": None}
    del api.fichas["plugin/x"]
    assert vulnerabilities.consultar("plugin", ["x"])["x"] is not None
    assert len(api.pedidas) == 3


def test_una_cache_danada_se_vuelve_a_pedir(api):
    vulnerabilities.consultar("plugin", ["x"])
    (fichero,) = (Path.home() / ".wie" / "cache" / "vuln").iterdir()
    fichero.write_bytes(b'{"error": 0, "da')
    assert vulnerabilities.consultar("plugin", ["x"])["x"] is not None
    assert len(api.pedidas) == 2


def test_si_no_se_puede_guardar_la_respuesta_vale_igual(api):
    (Path.home() / ".wie").write_text("no es una carpeta")
    api.fichas["plugin/x"] = _respuesta(_fallo())
    assert len(vulnerabilities.consultar("plugin", ["x"])["x"]["fallos"]) == 1


# Criterio 4: solo se envía el slug


def test_la_peticion_solo_lleva_el_slug(api):
    _hallazgos([_componente()], [_componente("astra", version="4.1.7")])
    assert sorted(p.full_url for p, _ in api.pedidas) == [
        f"{_URL}plugin/formularios-x/", f"{_URL}theme/astra/",
    ]
    for peticion, limite in api.pedidas:
        assert peticion.header_items() == [("User-agent", "wie")]
        assert peticion.data is None and peticion.get_method() == "GET"
        assert limite == 10


def test_lo_que_no_es_un_slug_no_se_envia(api):
    malos = ["object-cache.php", "Mio_2", "a/../b", "a?b=1", "ejemplo.com", "a\n", ""]
    assert vulnerabilities.consultar("plugin", malos) == {}
    assert api.pedidas == []


# Carpetas que no son un slug tal como están


@pytest.mark.parametrize(
    "lista, tipo, nombre",
    [("temas", "theme", "Divi"), ("plugins", "plugin", "LayerSlider")],
)
def test_se_consulta_en_minusculas_y_se_muestra_el_original(api, lista, tipo, nombre):
    api.fichas[f"{tipo}/{nombre.lower()}"] = _respuesta(_fallo())
    (h,) = _hallazgos(**{lista: [_componente(nombre)]})
    assert [p.full_url for p, _ in api.pedidas] == [f"{_URL}{tipo}/{nombre.lower()}/"]
    assert h.recurso.endswith(f" {nombre} 5.3.1") and h.riesgo == "alto"
    assert h.orden == f"wie update ejemplo.com --only {nombre}"


def test_dos_carpetas_que_solo_cambian_en_mayusculas_se_piden_una_vez(api):
    fichas = vulnerabilities.consultar("plugin", ["Akismet", "akismet"])
    assert list(fichas) == ["Akismet", "akismet"] and len(api.pedidas) == 1


def test_lo_que_no_es_un_slug_se_dice_que_no_se_ha_mirado(api):
    (h,) = _hallazgos([_componente("Mi_Plugin")], [_componente("tema.viejo")])
    assert (h.riesgo, h.confianza, h.orden) == ("info", "desconocido", "")
    assert "Mi_Plugin" in h.evidencia and "tema.viejo" in h.evidencia
    assert api.pedidas == []


def test_los_drop_ins_no_avisan(api):
    drop_ins = [
        _componente(n, version="", status="dropin", wporg_status="")
        for n in ("object-cache.php", "advanced-cache.php", "db.php")
    ]
    assert _hallazgos(drop_ins) == [] and api.pedidas == []


# Una versión la escribe quien escribe en el sitio


def test_una_version_de_miles_de_cifras_no_tumba_el_inspector(api):
    larga = "9" * 5000
    assert vulnerabilities.comparar_versiones(larga, "5.3.2") == 1
    assert vulnerabilities.comparar_versiones("0" * 5000 + "5.3", "5.3") == 0
    api.fichas["plugin/formularios-x"] = _respuesta(_fallo())
    api.fichas["plugin/otro"] = _respuesta(_fallo())
    s = _sitio([_componente(version=larga), _componente("otro")])
    s.remoto.reglas.append(("find -H", 0, "wp-content/uploads/x.php\nWIE\tfin\t0\n"))
    hallazgos = wordpress.interpretar(wordpress.recoger(s), _HOY)
    assert [h.recurso for h in hallazgos if h.riesgo == "alto"] == ["uploads", "plugin otro 5.3.1"]
    assert finding.codigo(hallazgos) == 2


# Lo que dice el sitio puede no tener el tipo que se espera


def _sitio_con(api, plugins=(), temas=(), extra=()):
    """Un sitio con PHP en uploads y un plugin vulnerable, además de lo que se pida."""
    api.fichas["plugin/otro"] = _respuesta(_fallo())
    s = _sitio([_componente("otro"), *plugins], temas)
    s.remoto.reglas[:0] = list(extra)
    s.remoto.reglas.append(("find -H", 0, "wp-content/uploads/x.php\nWIE\tfin\t0\n"))
    return s


def _siguen_los_altos(datos):
    hallazgos = wordpress.interpretar(datos, _HOY)
    altos = [h.recurso for h in hallazgos if h.riesgo == "alto"]
    assert "uploads" in altos and "plugin otro 5.3.1" in altos
    assert finding.codigo(hallazgos) == 2
    return hallazgos


def test_un_tema_cuya_carpeta_son_cifras_no_tumba_el_inspector(api):
    api.fichas["theme/2024"] = _respuesta(_fallo())
    datos = wordpress.recoger(_sitio_con(api, temas=[_componente(2024)]))
    assert datos["temas"][0]["name"] == "2024"
    (h,) = [h for h in _siguen_los_altos(datos) if h.recurso.startswith("tema ")]
    assert h.recurso == "tema 2024 5.3.1"
    assert h.orden == "wie update ejemplo.com --only 2024"


_RAROS = [2024, 1.5, None, True, [], ["x"], {}, {"a": 1}]


@pytest.mark.parametrize("valor", _RAROS, ids=json.dumps)
@pytest.mark.parametrize("campo", ["name", "version", "status", "update", "wporg_status"])
@pytest.mark.parametrize("lista", ["plugins", "temas"])
def test_un_campo_de_otro_tipo_no_tumba_el_inspector(api, lista, campo, valor):
    api.fichas["plugin/raro"] = api.fichas["theme/raro"] = _respuesta(_fallo())
    raro = _componente("raro", **{campo: valor})
    datos = wordpress.recoger(_sitio_con(api, **{lista: [raro]}))
    _siguen_los_altos(datos)
    assert all(isinstance(v, str) for e in datos[lista] for v in e.values())


@pytest.mark.parametrize("valor", _RAROS, ids=json.dumps)
def test_un_fichero_alterado_con_campos_de_otro_tipo(api, valor):
    fallos = [{"plugin_name": valor, "file": valor, "message": valor}]
    regla = ("plugin verify-checksums", 1, f"{json.dumps(fallos)}\nWIE\tfin\t1\n")
    datos = wordpress.recoger(_sitio_con(api, extra=[regla]))
    assert all(isinstance(v, str) for f in datos["plugins_alterados"] for v in f.values())
    _siguen_los_altos(datos)


@pytest.mark.parametrize("valor", _RAROS, ids=json.dumps)
def test_unos_ajustes_de_otro_tipo(api, valor):
    ajustes = dict.fromkeys(["blog_public", "debug", "debug_display", "administradores"], valor)
    regla = ("eval-file", 0, f"WIE_JSON {json.dumps(ajustes)}\n")
    datos = wordpress.recoger(_sitio_con(api, extra=[regla]))
    assert isinstance(datos["ajustes"]["blog_public"], str)
    _siguen_los_altos(datos)


def test_blog_public_como_numero_sigue_avisando(api):
    regla = ("eval-file", 0, 'WIE_JSON {"blog_public": 0}\n')
    hallazgos = _siguen_los_altos(wordpress.recoger(_sitio_con(api, extra=[regla])))
    assert "no indexable" in [h.tipo for h in hallazgos]


@pytest.mark.parametrize(
    "orden, salida",
    [
        ("plugin list", "[" * 100_000 + "\nWIE\tfin\t0\n"),
        ("theme list", "[" * 100_000 + "\nWIE\tfin\t0\n"),
        ("eval-file", "WIE_JSON " + "[" * 100_000 + "\n"),
    ],
    ids=["plugins", "temas", "ajustes"],
)
def test_una_salida_demasiado_anidada_solo_pierde_ese_dato(api, orden, salida):
    s = _sitio_con(api, extra=[(orden, 0, salida)])
    datos = wordpress.recoger(s)
    hallazgos = wordpress.interpretar(datos, _HOY)
    assert "uploads" in [h.recurso for h in hallazgos if h.riesgo == "alto"]
    assert any(h.evidencia.startswith("no he podido revisar:") for h in hallazgos)


def test_como_mucho_4_a_la_vez(monkeypatch):
    cerrojo = threading.Lock()
    a_la_vez, maximo = 0, 0

    def urlopen(peticion, timeout=None):
        nonlocal a_la_vez, maximo
        with cerrojo:
            a_la_vez += 1
            maximo = max(maximo, a_la_vez)
        time.sleep(0.05)
        with cerrojo:
            a_la_vez -= 1
        return io.BytesIO(json.dumps(_respuesta()).encode())

    monkeypatch.setattr(vulnerabilities.urllib.request, "urlopen", urlopen)
    fichas = vulnerabilities.consultar("plugin", [f"p{i}" for i in range(12)])
    assert len(fichas) == 12 and None not in fichas.values()
    assert maximo == 4


def test_sin_los_listados_no_se_consulta_nada(api):
    datos = wordpress.recoger(sitio_falso([]))
    assert datos["vulnerabilidades"] is None and api.pedidas == []


def test_se_puede_importar_el_primero():
    r = subprocess.run(
        [sys.executable, "-c", "import wie.vulnerabilities"],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, check=False,
    )
    assert r.returncode == 0, r.stderr
