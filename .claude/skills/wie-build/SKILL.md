---
name: wie-build
description: Programa las funciones pendientes de wie (docs/planes) con subagentes, tarea a tarea, con revisión, comprobación y commit. Úsala cuando el usuario pida programar, continuar o avanzar la hoja de ruta, una guía o una tarea como E1-T3.
argument-hint: "[guía | tarea | número de tareas | todo]"
---

# Programar la hoja de ruta con subagentes

Tú coordinas: no programas ni lees las guías enteras. Así tu contexto aguanta muchas tareas. El estado vive solo en `docs/planes/tasks.json`, y solo lo cambia `tarea.py`.

Petición: `$ARGUMENTS`

| Petición | Alcance |
|---|---|
| vacía | Lo que quede de la guía en curso |
| `03` o `03-check` | Esa guía |
| `E3-T2` | Solo esa tarea |
| `3` (sin cero delante) | Las 3 tareas siguientes |
| `todo` | Todas las guías, en modo autónomo |

Salvo con `todo`, nunca pases de una guía a otra en la misma petición.

**Modo autónomo.** Solo si el usuario lo pide. Cambia esto:

- No esperas la prueba en un sitio real entre guías: la apuntas como pendiente.
- Ante una duda de la guía eliges la opción que menos puede dañar un sitio y la apuntas en `.context/wie-build-dudas.md` con la tarea, la duda y lo decidido.
- Si una tarea no se aprueba tras tres rondas, para: las siguientes dependen de ella.
- Al terminar cada guía subes la rama de trabajo y miras el CI. Nunca fusionas a `main`.
- Siguen prohibidos los servidores reales y debilitar tests o `verify`.

`python3 .claude/skills/wie-build/tarea.py <orden>`:

| Orden | Hace |
|---|---|
| `list` | Avance por guía |
| `next [guía]` | La tarea en curso o, si no hay, la primera que se puede hacer |
| `show ID` | Criterios, ficheros y `verify` |
| `start ID` | La marca `in_progress` |
| `tests` | Toda la suite, repartida en 4 procesos |
| `done ID` | Ejecuta `verify` y todos los tests; solo si pasan, la marca `done` |

## Antes de empezar

- `git status --short` limpio. Si hay cambios y ninguna tarea `in_progress`, para y pregunta de quién son.
- Rama distinta de `main`. Si no, para y pregunta.
- Si `next` da la primera tarea de una guía, la anterior tiene que estar probada en un sitio real. Pregúntalo una vez, salvo que el usuario ya lo haya dicho.

## Por cada tarea, de una en una

Si la sesión no encuentra los agentes `wie-*` (se crearon después de abrirla), usa `general-purpose` con el mismo modelo y pídele que siga `.claude/agents/<agente>.md`. El hook no le afecta: repite en el encargo que no use `ssh`, ni `wie` contra un sitio, ni cambie git.

Las tareas comparten ficheros (`wie/cli.py`, `wie/undo.py`…): no lances dos programadores a la vez.

1. `next` y `start`. Si ya estaba `in_progress`, es una sesión interrumpida: sigue con ella y avisa al programador.
2. Lanza `wie-programador` con el identificador y, si las hay, las respuestas del usuario a dudas anteriores. No le resumas la guía: la lee él.
3. Si vuelve `BLOQUEADA`, pregunta al usuario y para hasta tener respuesta. No decidas por él ni cambies la guía sin su permiso.
4. Lanza un `wie-revisor` nuevo con el identificador y los ficheros que el programador tocó fuera de la lista. No le pases la opinión del programador.
5. Si pide `CAMBIOS`, envía los hallazgos al mismo programador con `SendMessage` y repite el paso 4. Tras dos rondas de cambios sin aprobar, para y explica qué queda.
6. `done ID`. Si falla, devuelve la salida al programador; cuenta como ronda. Al corregir, vuelve al paso 4.
7. Commit con los ficheros de la tarea y `tasks.json`, añadidos por su nombre. Mensaje en español: qué hace, y la etiqueta de `checkpoint` en el cuerpo. **Sin push.** Pedir esta skill autoriza estos commits.
8. Una línea al usuario: tarea, resultado y commit. Pasa a la siguiente.

## Cuándo parar

- Al terminar lo pedido o la guía.
- Ante una duda que la guía no resuelve, o un cambio en el repositorio que no hiciste.
- Cuando no hay ninguna tarea que se pueda hacer: di cuáles esperan a cuáles.

Mensaje final: tareas hechas con su commit, lo que quedó **sin comprobar**, dudas de la guía y lo que toca al usuario: probar los comandos nuevos en un sitio real (di cuáles) y, si se tocó `tests/e2e/linux.sh` o el CI, subir la rama y mirar `linux-real`.
