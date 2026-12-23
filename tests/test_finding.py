"""Hallazgos: orden, código de salida y limpieza de lo que llega del servidor."""

import time
import unicodedata

import pytest

from wie.finding import Hallazgo, codigo, limpio, mostrar


def _hallazgo(**cambios) -> Hallazgo:
    datos = {
        "recurso": "plugin contact-form-7",
        "tipo": "vulnerabilidad",
        "evidencia": "versión 5.0",
        "confianza": "confirmado",
        "riesgo": "alto",
        "recomendacion": "Actualízalo.",
    }
    return Hallazgo(**{**datos, **cambios})


@pytest.mark.parametrize(
    ("riesgos", "esperado"),
    [
        ([], 0),
        (["info"], 0),
        (["bajo", "info"], 0),
        (["medio"], 2),
        (["alto"], 2),
        (["info", "bajo", "medio"], 2),
    ],
)
def test_codigo_es_2_solo_con_riesgo_alto_o_medio(riesgos, esperado):
    assert codigo([_hallazgo(riesgo=r) for r in riesgos]) == esperado


@pytest.mark.parametrize(
    "cambio",
    [{"riesgo": "crítico"}, {"riesgo": ""}, {"confianza": "segura"}, {"confianza": "Probable"}],
)
def test_riesgo_o_confianza_no_validos_lanzan_value_error(cambio):
    with pytest.raises(ValueError):
        _hallazgo(**cambio)


@pytest.mark.parametrize("confianza", ["confirmado", "probable", "coincidencia", "desconocido"])
def test_admite_las_cuatro_confianzas(confianza):
    assert _hallazgo(confianza=confianza).confianza == confianza


def test_mostrar_quita_las_secuencias_de_escape_de_la_evidencia(capsys):
    mostrar([_hallazgo(evidencia="\x1b[31mrojo\x1b[0m \x1b]8;;http://malo.example\x07enlace\x1b]8;;\x07")])

    salida = capsys.readouterr().out
    assert "● plugin contact-form-7: rojo enlace\n" in salida
    assert "\x1b" not in salida
    assert "[31m" not in salida
    assert "malo.example" not in salida


@pytest.mark.parametrize(
    "secuencia",
    [
        "\x1b[31m",  # CSI de color
        "\x1b[?25l",  # CSI privada
        "\x1b[2J",  # CSI que borra la pantalla
        "\x9b31m",  # CSI de un solo byte (C1)
        "\x1b]0;título\x07",  # OSC con BEL
        "\x1b]0;título\x1b\\",  # OSC con ST
        "\x1bPq#0\x1b\\",  # DCS
        "\x1b_datos\x1b\\",  # APC
        "\x1b(B",  # juego de caracteres
        "\x1b7",
        "\x1bc",
    ],
)
def test_limpio_quita_la_secuencia_entera_sin_restos(secuencia):
    assert limpio(f"antes{secuencia}después") == "antesdespués"


@pytest.mark.parametrize("secuencia", ["\x1b[31", "\x1b]52;c;cm0gLXJm", "\x1b"])
def test_limpio_quita_las_secuencias_cortadas(secuencia):
    assert limpio(f"antes{secuencia}") == "antes"


@pytest.mark.parametrize("introductor", ["\x90", "\x98", "\x9d", "\x9e", "\x9f"])
def test_limpio_quita_solo_el_c1_de_cadena_y_deja_el_texto(introductor):
    assert limpio(f"a{introductor}texto\x9cb") == "atextob"
    assert limpio(f"a{introductor}texto") == "atexto"


def test_limpio_no_se_come_el_texto_mal_codificado():
    # Las comillas en UTF-8 leídas como ISO-8859-1 traen U+009C y U+009D.
    texto = "“a” importante “b”".encode().decode("iso-8859-1")

    assert "importante" in limpio(texto)


@pytest.mark.parametrize("introductor", ["\x1b]", "\x1bP", "\x1bX", "\x1b^", "\x1b_"])
@pytest.mark.parametrize("salto", ["\n", "\r\n", "\r", "\u2028", "\x85"])
def test_limpio_una_cadena_sin_cierre_termina_en_el_salto_de_linea(introductor, salto):
    assert limpio(f"{introductor}52;c;x{salto}Fatal error") == " Fatal error"


@pytest.mark.parametrize("trozo", ["\x9d", "\x90", "\x1b]", "\x9b"])
def test_limpio_no_se_atasca_con_un_millon_de_caracteres(trozo):
    texto = trozo * (1_000_000 // len(trozo))

    inicio = time.perf_counter()
    assert limpio(texto) == ""
    assert time.perf_counter() - inicio < 5  # holgado: en lineal tarda menos de 1 s


def test_limpio_no_deja_controles_ni_cambios_de_direccion():
    controles = [chr(n) for n in (*range(0x20), *range(0x7F, 0xA0))]
    direccion = [chr(n) for n in (*range(0x202A, 0x202F), *range(0x2066, 0x206A))]
    for caracter in [*controles, *direccion, "\u2028", "\u2029", "\u200b", "\ufeff"]:
        limpiado = limpio(f"a{caracter}b")
        assert caracter not in limpiado, repr(caracter)
        assert not any(unicodedata.category(c) in {"Cc", "Cf", "Zl", "Zp"} for c in limpiado), repr(caracter)


@pytest.mark.parametrize("salto", ["\n", "\r\n", "\r", "\t", "\u2028", "\x85"])
def test_limpio_cambia_los_saltos_por_un_espacio(salto):
    assert limpio(f"una{salto}otra") == "una otra"


def test_limpio_conserva_tildes_enie_y_emojis():
    texto = "Año de camión, pingüino 🚀 ❤️ 👨\u200d👩\u200d👧 👍🏽 🇪🇨 \U0001FAE9"
    texto += " 🏴\U000E0067\U000E0062\U000E0073\U000E0063\U000E0074\U000E007F"  # bandera de Escocia

    assert limpio(texto) == texto
    assert limpio(unicodedata.normalize("NFD", "camión")) == unicodedata.normalize("NFD", "camión")


def test_limpio_quita_las_etiquetas_invisibles_sueltas():
    assert limpio("a\U000E0069\U000E0067b") == "ab"


def test_limpio_deja_como_espacio_los_espacios_de_no_separacion():
    assert limpio("10\u00a0MB a las 9\u202fh") == "10 MB a las 9 h"


def test_limpio_corta_a_300_despues_de_limpiar():
    assert limpio("\x1b[31m" * 200 + "x" * 400) == "x" * 300


def test_mostrar_limpia_todo_lo_que_imprime(capsys):
    sucio = "a\x1b[2J\u202eb\nc"
    mostrar([_hallazgo(recurso=sucio, evidencia=sucio, recomendacion=sucio)])
    mostrar([_hallazgo(orden=sucio)])

    salida = capsys.readouterr().out
    assert "● ab c: ab c\n  → ab c\n" in salida
    assert salida.endswith("  → ab c\n")
    assert "\x1b" not in salida
    assert "\u202e" not in salida


def test_mostrar_ensena_los_corchetes_tal_cual(capsys):
    mostrar([_hallazgo(recurso="opción [bold]x[/bold]", evidencia="[red] [/] :smile:")])

    assert "● opción [bold]x[/bold]: [red] [/] :smile:\n" in capsys.readouterr().out


def test_mostrar_ordena_de_mas_a_menos_riesgo_y_prefiere_la_orden(capsys):
    mostrar(
        [
            _hallazgo(recurso="d", riesgo="info"),
            _hallazgo(recurso="b", riesgo="medio"),
            _hallazgo(recurso="c", riesgo="bajo"),
            _hallazgo(recurso="a", riesgo="alto", orden="wie update"),
            _hallazgo(recurso="b2", riesgo="medio"),
        ]
    )

    lineas = capsys.readouterr().out.splitlines()
    assert [l.split(":")[0] for l in lineas[::2]] == ["● a", "● b", "● b2", "● c", "● d"]
    assert lineas[1] == "  → wie update"
    assert lineas[3] == "  → Actualízalo."
