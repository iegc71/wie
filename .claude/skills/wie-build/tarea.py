#!/usr/bin/env python3
"""Consulta y cambia el estado de docs/planes/tasks.json. Uso: list | next [guía] | show ID | start ID | done ID | tests"""

import json
import os
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[3]
FICHERO = RAIZ / "docs/planes/tasks.json"
TODOS = "uv run --no-project pytest -q"
TROZOS = 4
PYTEST = re.compile(r"uv run --no-project pytest -q( tests/\w+\.py)*")  # solo ficheros enteros


def salir(mensaje: str):
    print(mensaje, file=sys.stderr)
    raise SystemExit(1)


def guardar(tareas: list[dict]) -> None:
    temporal = FICHERO.with_suffix(".tmp")
    temporal.write_text(json.dumps(tareas, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    temporal.replace(FICHERO)


def faltan(tarea: dict, por_id: dict) -> list[str]:
    return [d for d in tarea["dependencies"] if por_id[d]["status"] != "done"]


def mostrar(tarea: dict, por_id: dict) -> None:
    print(f"{tarea['id']} · {tarea['title']} · {tarea['status']}")
    print(f"Guía: docs/planes/epics/{tarea['epic']}.md · Etiqueta: {tarea['checkpoint']}")
    print(f"Espera a: {', '.join(faltan(tarea, por_id)) or 'nada'}")
    for titulo, clave in (("Ficheros", "files"), ("Terminado cuando", "acceptance"), ("Verify", "verify")):
        print(f"\n{titulo}:")
        for n, linea in enumerate(tarea[clave], 1):
            print(f"  {n}. {linea}")


def listar(tareas: list[dict]) -> None:
    for guia in dict.fromkeys(t["epic"] for t in tareas):
        suyas = [t for t in tareas if t["epic"] == guia]
        hechas = sum(t["status"] == "done" for t in suyas)
        print(f"{guia}: {hechas}/{len(suyas)}")
    for t in tareas:
        if t["status"] == "in_progress":
            print(f"En curso: {t['id']} · {t['title']}")


def siguiente(tareas: list[dict], por_id: dict, guia: str) -> None:
    en_curso = [t for t in tareas if t["status"] == "in_progress"]
    if en_curso:
        return mostrar(en_curso[0], por_id)
    pendientes = [t for t in tareas if t["status"] == "pending" and t["epic"].startswith(guia)]
    if not pendientes:
        return print("No queda ninguna tarea pendiente.")
    for t in pendientes:
        if not faltan(t, por_id):
            return mostrar(t, por_id)
    salir("Ninguna se puede hacer todavía:\n" + "\n".join(
        f"  {t['id']} espera a {', '.join(faltan(t, por_id))}" for t in pendientes))


def empezar(tarea: dict, tareas: list[dict], por_id: dict) -> None:
    otras = [t["id"] for t in tareas if t["status"] == "in_progress" and t is not tarea]
    if otras:
        salir(f"Ya hay una tarea en curso: {', '.join(otras)}. Termínala antes.")
    if tarea["status"] == "done":
        salir(f"{tarea['id']} ya está hecha.")
    if faltan(tarea, por_id):
        salir(f"{tarea['id']} espera a {', '.join(faltan(tarea, por_id))}.")
    tarea["status"] = "in_progress"
    guardar(tareas)
    print(f"{tarea['id']} en curso.")


def comprobar(ordenes: list[str]) -> str:
    """Ejecuta las órdenes a la vez y devuelve los fallos. pytest va en trozos: cada test, una vez por orden."""
    bash = shutil.which("bash") or salir("Hace falta bash para ejecutar verify.")
    pasos = []
    for orden in dict.fromkeys(ordenes):
        if not PYTEST.fullmatch(orden):
            pasos.append((orden, orden, {}))
            continue
        for n in range(TROZOS):
            pasos.append((f"{orden} · trozo {n + 1}/{TROZOS}", orden, {
                "WIE_TROZO": f"{n}/{TROZOS}",
                "PYTHONPATH": str(Path(__file__).parent),
                "PYTEST_ADDOPTS": "-p trozo -p no:cacheprovider",
            }))

    def ejecutar(paso) -> subprocess.CompletedProcess:
        return subprocess.run([bash, "-c", paso[1]], cwd=RAIZ, env={**os.environ, **paso[2]},
                              stdin=subprocess.DEVNULL, capture_output=True, text=True)

    # Como mucho, la mitad de los núcleos: no cargar el equipo.
    with ThreadPoolExecutor(max_workers=max(1, (os.cpu_count() or 2) // 2)) as grupo:
        resultados = list(grupo.map(ejecutar, pasos))
    fallos = ""
    for (nombre, _, _), r in zip(pasos, resultados):
        final = (r.stdout.strip().splitlines() or [""])[-1]
        # 5 es «ningún test»: normal en un trozo si el fichero tiene menos tests que trozos.
        bien = r.returncode == 0 or (r.returncode == 5 and "deselected" in final)
        print(f"[{'bien' if bien else 'FALLA'}] {nombre} · {final}")
        if not bien:
            fallos += f"\n$ {nombre}\n" + (r.stdout + r.stderr)[-6000:]
    return fallos


def terminar(tarea: dict, tareas: list[dict]) -> None:
    if tarea["status"] != "in_progress":
        salir(f"{tarea['id']} no está en curso.")
    if fallos := comprobar([*tarea["verify"], TODOS]):
        salir(f"{fallos}\n{tarea['id']} sigue en curso.")
    tarea["status"] = "done"
    guardar(tareas)
    print(f"{tarea['id']} hecha.")


def main(args: list[str]) -> None:
    tareas = json.loads(FICHERO.read_text(encoding="utf-8"))
    por_id = {t["id"]: t for t in tareas}
    orden, valor = (args + ["", ""])[:2]
    if orden == "list":
        return listar(tareas)
    if orden == "next":
        if valor and not any(t["epic"].startswith(valor) for t in tareas):
            salir(f"No existe la guía {valor}.")
        return siguiente(tareas, por_id, valor)
    if orden == "tests":
        return salir(fallos) if (fallos := comprobar([TODOS])) else None
    if orden not in ("show", "start", "done"):
        salir(__doc__)
    if valor not in por_id:
        salir(f"No existe la tarea {valor!r}.")
    if orden == "show":
        mostrar(por_id[valor], por_id)
    elif orden == "start":
        empezar(por_id[valor], tareas, por_id)
    else:
        terminar(por_id[valor], tareas)


if __name__ == "__main__":
    main(sys.argv[1:])
