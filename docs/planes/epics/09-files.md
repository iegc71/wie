# 09 · Files

Comprueba los ficheros de un sitio, repone los oficiales, corrige permisos y ayuda tras un hackeo.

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

## Comandos

| Comando | Qué hace |
|---|---|
| `wie files verify` | Ficheros alterados o que sobran, y código en uploads. Solo lectura |
| `wie files reinstall` | Repone WordPress y plugins oficiales **de la misma versión** |
| `wie files quarantine --path <ruta>` | Aparta ficheros fuera de la web |
| `wie files permissions` | Dueño y permisos correctos |
| `wie files after-hack` | Cierra sesiones, cambia claves y revisa administradores |
| `wie files media` | Imágenes que faltan y miniaturas |

Todos con `[servidor] [sitio]`. En `quarantine`, cada ruta es un `--path wp-content/uploads/x.php` repetible: solo hay dos argumentos.

## Hechos comprobados (2026-12-23, WP-CLI 2.12.0 y 3.0.1)

- `wpx core verify-checksums`: código 1 si algo falla. En stderr: `Warning: File doesn't verify against checksum: wp-login.php` y `Warning: File should not exist: wp-admin/raro.php`.
- Mira `wp-admin`, `wp-includes` y los ficheros `wp-*.php`. Con `--include-root` mira toda la raíz y marca también lo legítimo (`.user.ini`, `google*.html`).
- `wpx plugin verify-checksums --all --strict --format=json` imprime en stdout `[{"plugin_name":"akismet","file":"extra.php","message":"File was added"},{…,"message":"Checksum does not match"}]`. Sin fallos imprime una frase. Los plugins de pago se saltan con un aviso en stderr.
- Los **temas no tienen** sumas oficiales.
- `wpx core download --version=V --locale=L --skip-content --force` repone los ficheros alterados, pero **no borra los que sobran**. `plugin install --force` sí sustituye la carpeta entera.
- Las órdenes de comprobación de WP-CLI no cargan plugins si se añade `--skip-plugins --skip-themes`.

## `verify`

Las dos órdenes de arriba, más:

```sh
find "$R/wp-content/uploads" -type f \( -iname '*.php' -o -iname '*.phtml' -o -iname '*.phar' -o -iname '.htaccess' \) -size +0c 2>/dev/null | head -n 200
find "$R/wp-content/mu-plugins" -maxdepth 1 -type f -name '*.php' 2>/dev/null
find "$R" -maxdepth 1 -type f -name '*.php' ! -name 'wp-*.php' ! -name index.php ! -name xmlrpc.php 2>/dev/null
find "$R/wp-content/themes" "$R/wp-content/plugins" -type f -name '*.php' -mtime -7 2>/dev/null | head -n 100
grep -rlE --include='*.php' 'eval[[:space:]]*\([[:space:]]*(base64_decode|gzinflate|str_rot13|gzuncompress)|(assert|create_function)[[:space:]]*\([[:space:]]*\$_(POST|GET|REQUEST|COOKIE)' "$R/wp-content" 2>/dev/null | head -n 100
```

| Qué | Confianza | Riesgo |
|---|---|---|
| Fichero oficial alterado, o que sobra en `wp-admin` o `wp-includes` | confirmado | alto |
| PHP en uploads que casa con el patrón sospechoso | probable | alto |
| Otro PHP en uploads | coincidencia | medio |
| Patrón sospechoso en tema o plugin de pago | coincidencia | medio: hay código legítimo así |
| PHP suelto en la raíz | desconocido | medio |
| Modificado hace menos de 7 días | desconocido | info: puede ser una actualización |

Solo rutas y fechas. **No muestres el contenido** ni lo ejecutes. Termina con: «Esto no demuestra que el sitio esté limpio».

## `reinstall`

1. Lista: WordPress y los plugins con `wporg_status: active` que tengan fallos, o todos con `--all`. Los de pago se listan aparte: hay que subirlos a mano.
2. Copia de cada carpeta; de WordPress, `wp-admin`, `wp-includes` y los `*.php` de la raíz menos `wp-config.php`.
3. `wpx core download --version=<actual> --locale=<wpx language core list --status=active --field=language> --skip-content --force`; `wpx plugin install X --version=<actual> --force`.
4. Los ficheros que `verify` marcó como sobrantes pasan por `copia.mover`.
5. Foto, `verify` otra vez, y `anotar`.

## `quarantine`

`Copia.mover(ruta)`: mueve el fichero a la carpeta de la copia, fuera de la web, y lo guarda como `{"tipo": "movido", "ruta", "copia"}`. Permisos 600. `wie undo` lo devuelve.

Cada ruta es relativa a la raíz: rechaza las que empiecen por `/`, contengan `..`, o cuya ruta real (`readlink -f`) quede fuera de `$R`. Nunca `wp-config.php`, `wp-content`, `wp-admin`, `wp-includes` ni una carpeta de plugin entera.

## `permissions`

Muestra cuántos están mal antes de preguntar. Guarda antes la lista con dueño y modo (`find … -printf '%U:%G %m %P\0' | gzip`) en la copia.

```sh
find "$R" \( ! -user "$OWNER" -o ! -group "$GROUP" \) -exec chown -h "$OWNER:$GROUP" {} +
find "$R" -type d ! -perm 755 -exec chmod 755 {} +
find "$R" -type f ! -perm 644 ! -name wp-config.php -exec chmod 644 {} +
chmod 640 "$CFG"
```

El `chown` necesita root. `$OWNER` es el dueño de la raíz; si es `root`, para y pregunta cuál es el correcto (en WordOps, `www-data`). Con `640`, el usuario de PHP debe ser el dueño o estar en el grupo: la foto lo confirma.

## `after-hack`

Una lista de pasos; cada uno se explica y se pregunta. Avisa primero: «Haz antes una salva: `wie backup now`».

1. `verify`, y ofrecer `reinstall`.
2. Administradores: `wpx user list --role=administrator --fields=ID,user_login,user_registered`. Ofrece quitar los que no reconozcas (`wpx user delete ID --reassign=<otro admin>`).
3. `wpx config shuffle-salts`: cierra todas las sesiones. Copia antes `wp-config.php`.
4. Cambiar la clave de los administradores: `_crear_admin` ya lo hace para uno; clave por stdin.
5. Contraseñas de aplicación: `wpx user application-password list <id>` y `delete <id> --all`.
6. Tareas de cron desconocidas: lista los `hook` que no sean de WordPress ni de un plugin activo. Solo lista.
7. Lo que `wie` no hace, para que lo hagas tú: cambiar la clave de la base de datos, las claves SSH, el FTP y las del panel; revisar Search Console.

## `media`

Con `s.php`, recorre los adjuntos de 500 en 500: comprueba que `get_attached_file($id)` existe. Da el número y los primeros 20. Ofrece `wpx media regenerate --only-missing --yes` (carga el servidor: avisa).

**No ofrece borrar imágenes «sin usar».** No se puede saber con seguridad: los maquetadores las guardan de muchas formas.

## Errores que no debes cometer

- Reinstalar a la última versión: eso es `wie update`.
- Decir «limpio» porque las sumas cuadran.
- Borrar en vez de mover.
- Seguir enlaces simbólicos con `chown` (falta `-h`) o salirse de `$R`.
- Tocar `wp-content/uploads` en `reinstall`.

## Tareas

### E9-T1 · Verificar los ficheros
**Depende de:** E1-T4, E1-T5 · **Prioridad:** p0 · **Etiqueta:** `step-55-files-verificar`
**Ficheros:** `wie/files.py`, `wie/cli.py`, `tests/test_files.py`

**Terminado cuando**
1. CUANDO las sumas de plugins imprimen una frase en vez de JSON EL SISTEMA DEBE entender que no hay fallos.
2. CUANDO un plugin es de pago EL SISTEMA DEBE decir que no se pudo comprobar.
3. CUANDO encuentra un fichero sospechoso EL SISTEMA DEBE no incluir su contenido en la salida ni en el JSON.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_files.py
```

### E9-T2 · Apartar ficheros
**Depende de:** E9-T1, E1-T8 · **Prioridad:** p0 · **Etiqueta:** `step-56-files-cuarentena`
**Ficheros:** `wie/files.py`, `wie/undo.py`, `tests/test_files.py`, `tests/test_undo.py`

**Terminado cuando**
1. CUANDO la ruta contiene `..`, es absoluta o sale de la raíz por un enlace EL SISTEMA DEBE rechazarla.
2. CUANDO se pide `wp-config.php` o `wp-content` EL SISTEMA DEBE rechazarlo.
3. CUANDO se ejecuta `wie undo` EL SISTEMA DEBE devolver el fichero a su sitio.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_files.py tests/test_undo.py
```

### E9-T3 · Reponer los ficheros oficiales
**Depende de:** E9-T2, E2-T2 · **Prioridad:** p0 · **Etiqueta:** `step-57-files-reponer`
**Ficheros:** `wie/files.py`, `tests/test_files.py`

**Terminado cuando**
1. CUANDO se reinstala EL SISTEMA DEBE usar la misma versión que había.
2. CUANDO hay ficheros sobrantes en `wp-includes` EL SISTEMA DEBE apartarlos.
3. CUANDO la foto empeora EL SISTEMA DEBE ofrecer restaurar.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_files.py
```

### E9-T4 · Corregir permisos
**Depende de:** E1-T8 · **Prioridad:** p1 · **Etiqueta:** `step-58-files-permisos`
**Ficheros:** `wie/files.py`, `tests/test_files.py`

**Terminado cuando**
1. CUANDO todo está bien EL SISTEMA DEBE decirlo y no ejecutar ningún cambio.
2. CUANDO el dueño de la raíz es `root` EL SISTEMA DEBE parar y preguntar.
3. CUANDO se ejecuta EL SISTEMA DEBE usar `chown -h`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_files.py
```

### E9-T5 · Pasos tras un hackeo
**Depende de:** E9-T3 · **Prioridad:** p1 · **Etiqueta:** `step-59-files-tras-hackeo`
**Ficheros:** `wie/files.py`, `tests/test_files.py`

**Terminado cuando**
1. CUANDO solo queda un administrador EL SISTEMA DEBE no ofrecer borrarlo.
2. CUANDO se responde `n` a un paso EL SISTEMA DEBE seguir con el siguiente.
3. CUANDO termina EL SISTEMA DEBE mostrar lo que queda por hacer a mano.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_files.py
```

### E9-T6 · Imágenes que faltan y documentación
**Depende de:** E1-T8 · **Prioridad:** p2 · **Etiqueta:** `step-60-files-medios`
**Ficheros:** `wie/files.py`, `README.md`, `tests/test_files.py`

**Terminado cuando**
1. CUANDO faltan ficheros EL SISTEMA DEBE dar el total y como máximo 20 rutas.
2. CUANDO se ejecuta `media` EL SISTEMA DEBE no ofrecer borrar nada.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_files.py
grep -q "wie files" README.md
```

## Fuera de alcance

Antivirus, firmas de malware, limpiar código infectado dentro de un fichero y vigilar cambios de forma continua.
