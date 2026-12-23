#!/usr/bin/env python3
"""Hook PreToolUse: impide a los subagentes wie-* salir a servidores reales y tocar el historial de git.

A la sesión principal y a los demás agentes no les afecta. Está en settings.json y no en cada agente
porque los hooks de un agente solo se cargan si la carpeta está marcada como de confianza.
Evita descuidos; no es una barrera contra quien quiera saltársela.
"""

import json
import re
import shlex
import sys
from pathlib import PurePosixPath

RED = {"ssh", "scp", "sftp", "rsync", "ssh-copy-id", "gh"}
GIT = {"push", "commit", "stash", "reset", "clean", "rebase", "merge", "checkout", "switch", "restore", "tag", "branch"}
WIE_SIN_RED = {"--help", "--version", "help", "version"}
OPCIONES_CON_VALOR = {"-C", "-c", "--project", "--directory", "--with", "--python", "-p"}
SEPARADOR = re.compile(r"[;&|()\n`]+")
# El texto de un heredoc es un dato, salvo que la línea lo pase a un intérprete de shell.
HEREDOC = re.compile(r"^(?P<linea>[^\n]*<<-?\s*(['\"]?)(?P<fin>\w+)\2[^\n]*)\n.*?^\s*(?P=fin)[ \t]*$", re.S | re.M)
SHELL = re.compile(r"\b(?:ba|z|da)?sh\b")


def sin_heredocs(orden: str) -> str:
    return HEREDOC.sub(lambda m: m[0] if SHELL.search(m["linea"]) else m["linea"], orden)


def segmentos(orden: str) -> list[list[str]]:
    lector = shlex.shlex(orden, posix=True, punctuation_chars=";&|()\n`")
    lector.whitespace, lector.whitespace_split, lector.commenters = " \t\r", True, ""
    try:
        piezas = list(lector)
    except ValueError:  # comillas sin cerrar, por ejemplo dentro de un heredoc
        return [s.split() for s in SEPARADOR.split(orden)]
    grupos: list[list[str]] = [[]]
    for pieza in piezas:
        if SEPARADOR.fullmatch(pieza):
            grupos.append([])
        else:
            grupos[-1].append(pieza)
    return grupos


def sin_opciones(palabras: list[str]) -> list[str]:
    while palabras and palabras[0].startswith("-"):
        palabras = palabras[2 if palabras[0] in OPCIONES_CON_VALOR else 1:]
    return palabras


def motivo(palabras: list[str]) -> str:
    while palabras:
        nombre = PurePosixPath(palabras[0]).name
        if re.match(r"\w+=", palabras[0]) or nombre in {"$", "env", "command", "exec", "time", "nohup", "sudo", "then", "do", "else", "if", "!", "{"}:
            palabras = palabras[1:]
        elif nombre == "timeout":
            palabras = sin_opciones(palabras[1:])[1:]
        elif nombre == "uv" and palabras[1:2] == ["run"]:
            palabras = sin_opciones(palabras[2:])
        elif nombre.startswith("python") and palabras[1:2] == ["-m"]:
            palabras = palabras[2:]
        else:
            break
    if not palabras:
        return ""
    nombre, resto = PurePosixPath(palabras[0]).name, palabras[1:]
    if nombre in RED:
        return f"«{nombre}» sale a la red. Los tests simulan SSH con tests/falsos.py."
    if nombre in {"wie", "wie.cli"} and not WIE_SIN_RED & set(resto) and resto[:1] not in (["migration-guide"], ["como-migrar"]):
        return "No ejecutes wie contra un sitio: usa los tests, o «wie <comando> --help»."
    if nombre == "git" and (sin_opciones(resto) or [""])[0] in GIT:
        return "El historial y la rama los lleva quien coordina. Usa solo git status, diff, log y show."
    return ""


def main() -> None:
    datos = json.load(sys.stdin)
    if not str(datos.get("agent_type", "")).startswith("wie-"):
        return
    orden = datos.get("tool_input", {}).get("command", "")
    for palabras in segmentos(sin_heredocs(orden)):
        if m := motivo(palabras):
            print(f"Bloqueado: {m}", file=sys.stderr)
            raise SystemExit(2)


if __name__ == "__main__":
    main()
