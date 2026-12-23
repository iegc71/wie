"""Hallazgos: lo que wie encuentra, cómo se muestra y con qué código se sale."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

import typer

from wie.cli import (
    COLOR_ADVERTENCIA,
    COLOR_ERROR,
    COLOR_SECUNDARIO,
    COLOR_TEXTO,
    _colorear,
    _secundario_echo,
)

CONFIANZAS = ("confirmado", "probable", "coincidencia", "desconocido")
# De más a menos riesgo, con el color de cada uno.
RIESGOS = {
    "alto": COLOR_ERROR,
    "medio": COLOR_ADVERTENCIA,
    "bajo": COLOR_TEXTO,
    "info": COLOR_SECUNDARIO,
}
_MAXIMO = 300

# Secuencias enteras, para que no queden restos como «[31m» al quitar el ESC.
_ESCAPES = re.compile(
    # OSC, DCS, APC… Sin cierre acaban con la línea. Sus formas de un byte
    # (U+009D…) no se tratan: salen en texto mal codificado y se llevarían lo
    # que sigue. _visible quita el carácter y el resto queda inerte.
    r"\x1b[\]PX^_][^\x07\x1b\x9c\n\r\v\f\x1c-\x1e\x85\u2028\u2029]*(?:\x07|\x1b\\|\x9c)?"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]?"  # CSI: colores y cursor
    r"|\x1b[ -/]*[0-~]?"  # las demás: ESC ( B, ESC 7…
)
# Banderas como la de Escocia: llevan «etiquetas», invisibles fuera de ellas.
_BANDERA = re.compile("(\U0001F3F4[\U000E0030-\U000E007A]{1,6}\U000E007F)")


@dataclass
class Hallazgo:
    recurso: str  # "plugin contact-form-7"
    tipo: str  # "vulnerabilidad"
    evidencia: str
    confianza: str  # una de CONFIANZAS
    riesgo: str  # uno de RIESGOS
    recomendacion: str
    orden: str = ""  # comando de wie que lo arregla

    def __post_init__(self) -> None:
        if self.confianza not in CONFIANZAS:
            raise ValueError(f"confianza no válida: {self.confianza!r}")
        if self.riesgo not in RIESGOS:
            raise ValueError(f"riesgo no válido: {self.riesgo!r}")


def _visible(caracter: str) -> str:
    # U+200D une los emojis compuestos, como el de una familia.
    if caracter.isprintable() or caracter == "\u200d":
        return caracter
    categoria = unicodedata.category(caracter)
    if categoria == "Zs":  # espacios de no separación
        return " "
    # Un emoji más nuevo que el Unicode de este Python figura como sin asignar.
    if categoria == "Cn" and "\U0001F000" <= caracter <= "\U0001FAFF":
        return caracter
    return ""


def limpio(texto: str) -> str:
    """Quita escapes del terminal y caracteres no imprimibles, y corta a 300."""
    texto = _ESCAPES.sub("", texto)
    texto = " ".join(texto.splitlines()).replace("\t", " ")
    partes = _BANDERA.split(texto)  # las posiciones impares son banderas
    return "".join(
        parte if i % 2 else "".join(map(_visible, parte)) for i, parte in enumerate(partes)
    )[:_MAXIMO]


def mostrar(hallazgos: list[Hallazgo]) -> None:
    """De más a menos riesgo, dos líneas por hallazgo.

    Con `typer.echo` y no con Rich: los corchetes del servidor no son formato.
    """
    orden_de_riesgo = list(RIESGOS)
    for h in sorted(hallazgos, key=lambda h: orden_de_riesgo.index(h.riesgo)):
        typer.echo(_colorear(f"● {limpio(h.recurso)}: {limpio(h.evidencia)}", RIESGOS[h.riesgo]))
        _secundario_echo(f"  → {limpio(h.orden or h.recomendacion)}")


def codigo(hallazgos: list[Hallazgo]) -> int:
    """Código de salida: 2 si algo requiere atención; si no, 0."""
    return 2 if any(h.riesgo in ("alto", "medio") for h in hallazgos) else 0
