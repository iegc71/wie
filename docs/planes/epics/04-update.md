# 04 · Update

Actualiza plugins, temas y WordPress **uno a uno**, comprobando la web tras cada uno. Si uno la rompe, repone su versión anterior y sigue.

## Lo que ya existe (de las guías 01 y 02; no lo reescribas)

```python
# wie/session.py
WieError                                  # el mensaje dice qué pasó y qué hacer
SERVIDOR, SITIO, IDENTIDAD, PUERTO, JSON  # argumentos y opciones comunes de Typer
abrir_sitio(servidor, sitio, identity, port, *, comando, as_json, escribe=False)  # with … as s
emitir(comando, **datos)                  # imprime el JSON: {"command": …, **datos}
anotar(s, comando, resumen)               # apunta un cambio hecho en ~/.wie/history.jsonl
class Sitio:
    remoto; servidor; dominio; info; permisos
    wordops: bool                         # hay `wo` en el servidor
    root: bool                            # se puede actuar como root
    ip: str | None
    def php(self, codigo, *args, plugins=False)   # ejecuta PHP con WP-CLI y devuelve su JSON

# wie/importar.py — class _Remoto (es s.remoto)
run(script, *, entrada=None, como_dueno=True, sitio=True, timeout=None)  # CompletedProcess con texto
ok(script, accion, **igual) -> str        # como run, pero lanza WieError si falla
como_root(script, *, entrada=None, timeout=None)   # sin cabecera: no hay $R ni wpx
# En los scripts de run y ok ya están definidos: $R (raíz del sitio), $CFG, $WPBIN, $OWNER, $GROUP y wpx (WP-CLI)
_parse_claves(salida) -> dict             # lee líneas  WIE<tab>clave<tab>valor
_detalle(resultado) -> str                # motivo de un fallo, para mensajes
_si(pregunta, default="n") -> bool        # pregunta [s/n]
_humano(bytes) -> str
_WP_RAPIDO = "--skip-plugins --skip-themes"

# wie/finding.py
Hallazgo(recurso, tipo, evidencia, confianza, riesgo, recomendacion, orden="")
mostrar(hallazgos); codigo(hallazgos) -> int       # 2 si hay alguno de riesgo alto o medio

# wie/undo.py
copia = Copia.crear(s, "update")          # la carpeta, fuera de la web, nace al guardar el primer elemento
copia.carpeta("wp-content/plugins/x"); copia.tablas(["wp_options"]); copia.fichero("/ruta", root=True)
copia.tablas(None)                        # todas las tablas con el prefijo del sitio
copia.restaurar(); copia.ruta             # restaurar guarda antes lo que hay ahora

# wie/snapshot.py
foto = tomar(s); comparar(antes, despues) -> list[str]   # qué ha empeorado; [] = igual o mejor

# wie/cache.py
vaciar(s, poner_prefijo=False) -> dict    # vacía solo las cachés de ese sitio

# wie/cli.py
_texto_echo _secundario_echo _aviso_echo _exito_echo _error_echo _preguntar
```

**Orden de todo comando que cambia algo:** mirar → resumen → una pregunta `[s/n]` (por defecto `n`) → `tomar` → `Copia` → cambiar → `vaciar` → `tomar` y `comparar` → si empeora, ofrecer `copia.restaurar()` (por defecto `s`) → `anotar`. Con `--json` se para en el resumen: no pregunta ni escribe.

`poner_prefijo=True` cuando se han cambiado tablas por debajo de WordPress (`search-replace` o `copia.restaurar()` con tablas): si Redis no tiene prefijo no se puede vaciar sin afectar a otros sitios, y así deja de servir datos viejos. Dilo en el resumen.

**Tests:** `RemotoFalso` y `sitio_falso(reglas)` de `tests/falsos.py`. Cada regla es `(texto que aparece en el script, código, salida)`.

## Comando

`wie update [servidor] [sitio]`

| Opción | Efecto |
|---|---|
| `--only a,b` | Solo esos plugins o temas (`core` para WordPress) |
| `--minor` | Solo versiones menores (5.3.1 → 5.3.4) |
| `--version V` | Versión exacta de un único `--only`; también para bajar |
| `--json` | Lista lo pendiente, sin cambiar nada |

```
$ wie update ejemplo.com
 #  Qué                Ahora    Nueva
 1  contact-form-7     6.1.0    6.1.2
 2  elementor          4.0.1    4.1.0
 3  slider-pro         3.2      4.0    de pago: sin paquete, se salta
 4  WordPress          7.1.3    7.2
¿Cuáles? (números, «todos» o vacío para salir) todos
Copia: 3 carpetas y la base de datos (84 MB).
¿Actualizar? [s/n] s
✓ contact-form-7 6.1.2
✗ elementor 4.1.0: /tienda responde 500 (antes 200). Repuesta la 4.0.1.
✓ WordPress 7.2
Hechos 2, repuestos 1. Volver atrás: wie undo ejemplo.com
```

## Hechos comprobados (2026-12-23, WP-CLI 2.12.0 y 3.0.1)

- `wpx plugin update X --format=json` da `[{"name","old_version","new_version","status":"Updated|Error"}]`. Igual con `theme`.
- Con `--dry-run --format=json` y nada pendiente la salida es **vacía**, no `[]`.
- `plugin list` da `update` con `available`, `none` o `unavailable`. De pago sin licencia: `available` sin paquete; al actualizar da `Error`.
- WP-CLI 3 se salta los plugins y temas con `.git`, `.svn` o `.hg` **en su carpeta o en cualquiera superior**, y con `--format=json` lo hace sin decir nada: salida vacía y código 1. `--include-vcs` lo evita, pero la 2.12.0 no conoce esa opción y falla.
- Salida vacía con código distinto de 0: trátala como `Error`.
- WP-CLI 3 ya no fuerza `memory_limit=-1`: si hay `Allowed memory size`, repite con `php -d memory_limit=512M "$WPBIN" --path="$R" …`.
- `wpx plugin install X --version=V --force` instala una versión concreta del directorio oficial y conserva si estaba activo.
- `wpx core update --version=V --force`, `core update --minor`, `core update-db`.
- Elementor: `wpx elementor update db`. WooCommerce: `wpx wc update`. Los dos exigen cargar plugins.

## Funcionamiento

1. **Listar.** `plugin list` y `theme list` con `--fields=name,title,status,version,update,update_version,requires_php --format=json --skip-plugins --skip-themes`, y `core check-update --format=json`. La versión de PHP del sitio, con el inspector `php` si existe; si no, sin ese aviso.
2. **Marcar los que se saltan**, con su motivo: exige un PHP mayor; su propia carpeta tiene `.git`, `.svn` o `.hg`; `update` = `unavailable`. Si el control de versiones está en una carpeta superior, no se salta: avisa de que quedarán cambios sin guardar en git y añade `--include-vcs` cuando la versión de WP-CLI sea 3 o mayor (`wpx cli version`).
3. **Elegir y confirmar.** El número de MB sale de medir las carpetas y la base de datos.
4. **Foto y copia única:** `Copia.crear(s, "update")` y `copia.tablas(None)`. La carpeta de cada plugin se guarda justo antes de tocarlo.
5. **Cada elemento**, en este orden: plugins inactivos, plugins activos, temas, WordPress.
   - `copia.carpeta(...)` → actualizar → `comparar(antes, tomar(s, mismas_urls))`.
   - Si empeora o el estado es `Error`: `copia.restaurar_uno(elemento)`, que repone solo esa carpeta; vuelve a mirar. Si sigue mal, para y ofrece `copia.restaurar()`.
   - Si va bien, `antes` pasa a ser la foto nueva.
6. **WordPress:** sin copia de carpeta. Para volver atrás: `core update --version=<anterior> --force` (reinstala los ficheros oficiales). Después, `core update-db`.
7. **Final:** `elementor update db` y `wc update` solo si se actualizó ese plugin; `vaciar(s)`; foto; `anotar`.

**Base de datos.** Reponer una carpeta no deshace los cambios que el plugin hizo en la base de datos. Suele funcionar; dilo. Restaurar las tablas es otra pregunta, con este aviso: «Se perderán los pedidos, comentarios y cambios desde las HH:MM». Por defecto, `n`.

Un corte de conexión o Ctrl+C deja la copia en `en curso`: `wie undo` la muestra. Al terminar o fallar, si existe `$R/.maintenance` y es de esta ejecución, se borra.

## Errores que no debes cometer

- `plugin update --all`: no se sabría cuál rompió la web.
- Comparar con la foto del principio: un fallo ya repuesto contaría dos veces.
- Restaurar la base de datos sin preguntar.
- Dar por bueno el código de salida de WP-CLI: decide la foto.
- Actualizar bases de datos de Elementor o WooCommerce si no se tocaron.

## Tareas

### E4-T1 · Listar lo pendiente
**Depende de:** E1-T4 · **Prioridad:** p0 · **Etiqueta:** `step-26-update-listar`
**Ficheros:** `wie/update.py`, `wie/cli.py`, `tests/test_update.py`

`pendientes(s) -> list[Pendiente]` con `tipo` (`plugin`, `theme`, `core`), `slug`, `titulo`, `ahora`, `nueva` y `salta`. Tabla y `--json`.

**Terminado cuando**
1. CUANDO WP-CLI da salida vacía EL SISTEMA DEBE decir «todo al día» y salir con código 0.
2. CUANDO un plugin exige un PHP mayor EL SISTEMA DEBE marcarlo con el motivo.
3. CUANDO se usa `--json` EL SISTEMA DEBE no ejecutar ninguna orden `update` sin `--dry-run`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_update.py
```

### E4-T2 · Actualizar uno con vuelta atrás
**Depende de:** E4-T1, E1-T6, E1-T7 · **Prioridad:** p0 · **Etiqueta:** `step-27-update-uno`
**Ficheros:** `wie/update.py`, `wie/undo.py`, `tests/test_update.py`, `tests/test_undo.py`

`actualizar_uno(s, copia, pendiente, antes) -> Resultado(estado, foto, motivo)` y `Copia.restaurar_uno(elemento)`.

**Terminado cuando**
1. CUANDO la foto empeora EL SISTEMA DEBE reponer solo esa carpeta y dar estado `repuesto`.
2. CUANDO WP-CLI dice `Updated` pero la portada da 500 EL SISTEMA DEBE tratarlo como fallo.
3. CUANDO tras reponer sigue mal EL SISTEMA DEBE dar estado `grave`.
4. CUANDO WP-CLI es 3.x y hay `.git` en una carpeta superior EL SISTEMA DEBE usar `--include-vcs`; con 2.12.0, no.
5. CUANDO la salida está vacía y el código es 1 EL SISTEMA DEBE dar estado `repuesto`, no `hecho`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_update.py tests/test_undo.py
```

### E4-T3 · Recorrer todos los elegidos
**Depende de:** E4-T2, E2-T2, E1-T8 · **Prioridad:** p0 · **Etiqueta:** `step-28-update-todos`
**Ficheros:** `wie/update.py`, `tests/test_update.py`

Selección, confirmación, copia, bucle, resumen y `anotar`.

**Terminado cuando**
1. CUANDO el segundo de tres falla EL SISTEMA DEBE reponerlo, actualizar el tercero y salir con código 2.
2. CUANDO uno queda `grave` EL SISTEMA DEBE parar y ofrecer `copia.restaurar()`.
3. CUANDO se responde `n` EL SISTEMA DEBE no crear copia ni cambiar nada.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_update.py
```

### E4-T4 · WordPress y bases de datos de plugins
**Depende de:** E4-T3 · **Prioridad:** p0 · **Etiqueta:** `step-29-update-core`
**Ficheros:** `wie/update.py`, `tests/test_update.py`

**Terminado cuando**
1. CUANDO WordPress y plugins están elegidos EL SISTEMA DEBE actualizar WordPress el último.
2. CUANDO WordPress rompe la web EL SISTEMA DEBE reinstalar la versión anterior con `--version` y `--force`.
3. CUANDO Elementor no se actualizó EL SISTEMA DEBE no ejecutar `elementor update db`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_update.py
```

### E4-T5 · Opciones, prueba real y documentación
**Depende de:** E4-T4, E1-T9 · **Prioridad:** p1 · **Etiqueta:** `step-30-update-opciones`
**Ficheros:** `wie/update.py`, `tests/test_update.py`, `tests/e2e/linux.sh`, `README.md`

`--only`, `--minor` y `--version`. En CI: instala `contact-form-7 --version=6.0`, actualízalo con `wie update` y comprueba la versión y que `wie undo` la devuelve.

**Terminado cuando**
1. CUANDO se usa `--version` sin exactamente un `--only` EL SISTEMA DEBE salir con código 1.
2. CUANDO se usa `--minor` EL SISTEMA DEBE dejar fuera 5.3 → 6.0 y aceptar 5.3 → 5.3.4.
3. CUANDO `--only` nombra algo que no está instalado EL SISTEMA DEBE decirlo y no cambiar nada.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_update.py
bash -n tests/e2e/linux.sh
grep -q "wie update" README.md
```

## Fuera de alcance

Actualizar varios sitios a la vez, licencias de plugins de pago, traducciones y programar actualizaciones.
