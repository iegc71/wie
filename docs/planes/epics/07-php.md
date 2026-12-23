# 07 · PHP

Dice qué PHP usa un sitio, lo cambia probándolo antes, y ajusta sus límites.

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
| `wie php status [servidor] [sitio]` | Versión, fin de soporte, límites e instaladas. Solo lectura |
| `wie php switch [servidor] [sitio] --to 8.4` | Cambia la versión |
| `wie php limits [servidor] [sitio] --upload 256M --memory 512M --time 300` | Sube los límites |

```
$ wie php switch ejemplo.com --to 8.4
Ensayo con PHP 8.4, sin tocar el sitio... ✓ WordPress carga con sus 23 plugins
Aviso: slider-pro se probó por su autor solo hasta PHP 8.1
¿Cambiar ejemplo.com de PHP 8.2 a 8.4? [s/n] s
✓ PHP 8.4. Las 8 páginas probadas siguen igual.
```

## Hechos comprobados (WordOps 3.23.1, leído en su código)

- `wo site update D --php84` ejecuta `nginx -t`, guarda copia en `/var/www/D/backup/<fecha>/`, instala los paquetes que falten, regenera el vhost y recarga. Admite 7.4 y 8.0 a 8.5. **No** 8.6.
- Regenera `/etc/nginx/sites-available/D`: se pierden los cambios hechos a mano ahí. Lo propio va en `/var/www/D/conf/nginx/*.conf`, que se incluye dentro del bloque `server` y no se toca.
- Todos los sitios con la misma versión comparten pool (`www-php84`): los límites del pool afectan a todos.
- `upload_max_filesize` es 100M; nginx, `client_max_body_size 100m` y `fastcgi_read_timeout 300`.
- nginx de WordOps ya niega los ficheros ocultos, así que `.user.ini` no se ve desde fuera.
- PHP relee `.user.ini` cada 300 segundos (`user_ini.cache_ttl`).

**Sin verificar:** el cambio en Debian sin WordOps y `client_max_body_size` repetido dentro del `server` no se han probado en un servidor real. `nginx -t` decide.

## `status`

El inspector `php` de la guía 03 (`wie/inspectors/php.py`): versión del vhost, fin de soporte y límites. Si no existe, créalo como dice su tarea. Versiones instaladas:

```sh
for f in /usr/sbin/php-fpm[0-9]*; do [ -x "$f" ] && printf 'WIE\tfpm.%s\tyes\n' "${f##*/php-fpm}"; done
for f in /usr/bin/php[0-9].[0-9]; do [ -x "$f" ] && printf 'WIE\tcli.%s\tyes\n' "${f##*/php}"; done
```

## `switch`

1. Valida `--to` con `^\d\.\d$`. Si ya es esa, lo dice y sale con 0. Si es menor, avisa y sigue.
2. Con WordOps y versión no instalada: `wo stack install --php84` (con su propia pregunta: afecta al servidor). Sin WordOps y no instalada, dice el paquete (`php8.4-fpm`) y para.
3. **Ensayo**, como dueño del sitio, con plugins y tema:

```sh
WPPHAR=$(readlink -f "$WPBIN")
php8.4 -d display_errors=1 "$WPPHAR" --path="$R" $ALLOWROOT eval 'echo "WIE_CARGA_OK";' 2>&1
```

   Si no aparece `WIE_CARGA_OK`, muestra el error (con la ruta del plugin) y para: no se ha cambiado nada. Compara también las extensiones: `php8.2 -m` y `php8.4 -m`; las que falten se listan. Si falta `mysqli`, para.
4. Avisos: plugins cuyo `requires_php` es mayor que `--to`.
5. Pregunta → foto → cambio → `vaciar` → foto.
   - WordOps: `wo site update D --php84 </dev/null`.
   - Sin WordOps: abajo.
6. Si empeora, ofrece volver con la misma orden y la versión anterior.

El ensayo no garantiza todo: la consola carga WordPress, pero no pinta cada página. Por eso decide la foto.

**Sin WordOps.** Vhost `F` y versión actual salen del inspector. Copia con `copia.fichero(F, root=True)`, y como root:

```sh
set -e
S=/run/php/php8.4-fpm.sock
[ -S "$S" ] || { echo "wie: no existe $S" >&2; exit 3; }
sed -i 's#php8\.2-fpm\.sock#php8.4-fpm.sock#g' "$F"
nginx -t || exit 4
systemctl reload nginx
```

Si sale con error, restaura el fichero y ejecuta `nginx -t`. Si el vhost no usa un socket con ese nombre, para y explica qué línea habría que cambiar. Apache y paneles: solo diagnóstico.

## `limits`

- Valores: `^\d{1,4}M$` y segundos `^\d{1,4}$`. Nada más llega a los ficheros.
- `$R/.user.ini`, como dueño. Conserva las líneas que no sean suyas; las suyas van entre marcas:

```ini
; wie-inicio
upload_max_filesize = 256M
post_max_size = 264M
memory_limit = 512M
max_execution_time = 300
; wie-fin
```

- WordOps, como root: `/var/www/D/conf/nginx/wie-limites.conf` con `client_max_body_size 264m;`. Después `nginx -t && systemctl reload nginx`; si falla, se deshace.
- `memory_limit` no basta si `WP_MEMORY_LIMIT` es menor: `wpx config get WP_MEMORY_LIMIT`; ofrece `wpx config set WP_MEMORY_LIMIT 512M` (copia antes `wp-config.php`).
- Comprueba que `https://D/.user.ini` da 403 o 404. Si da 200, deshaz: enseñaría la configuración.
- Dilo: «tarda hasta 5 minutos en notarse».

## Errores que no debes cometer

- Editar `/etc/nginx/sites-available/D` en WordOps, o `php.ini` y el pool: afectan a todos o se pierden.
- Cambiar sin ensayo.
- Recargar nginx sin `nginx -t`.
- Cambiar el PHP de la consola (`update-alternatives`).

## Tareas

### E7-T1 · Estado de PHP
**Depende de:** E3-T3 · **Prioridad:** p0 · **Etiqueta:** `step-45-php-estado`
**Ficheros:** `wie/php.py`, `wie/cli.py`, `tests/test_php.py`

**Terminado cuando**
1. CUANDO hay varias versiones instaladas EL SISTEMA DEBE listarlas y señalar la del sitio.
2. CUANDO el sitio usa una versión sin soporte EL SISTEMA DEBE proponer `wie php switch` con la mayor instalada que tenga soporte.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_php.py
```

### E7-T2 · Ensayo con la versión nueva
**Depende de:** E7-T1 · **Prioridad:** p0 · **Etiqueta:** `step-46-php-ensayo`
**Ficheros:** `wie/php.py`, `tests/test_php.py`

**Terminado cuando**
1. CUANDO el ensayo no imprime `WIE_CARGA_OK` EL SISTEMA DEBE salir con código 1 sin ejecutar ningún cambio.
2. CUANDO falta una extensión EL SISTEMA DEBE nombrarla.
3. CUANDO `--to` vale `8.4; rm` EL SISTEMA DEBE rechazarlo.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_php.py
```

### E7-T3 · Cambiar de versión en WordOps
**Depende de:** E7-T2, E1-T8, E2-T2 · **Prioridad:** p0 · **Etiqueta:** `step-47-php-wordops`
**Ficheros:** `wie/php.py`, `tests/test_php.py`

**Terminado cuando**
1. CUANDO la foto empeora EL SISTEMA DEBE ofrecer volver y, con `s`, ejecutar `wo site update` con la versión anterior.
2. CUANDO `--to` es 8.6 en WordOps EL SISTEMA DEBE decir que WordOps no la admite.
3. CUANDO se usa `--json` EL SISTEMA DEBE dar el ensayo y no cambiar nada.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_php.py
```

### E7-T4 · Cambiar de versión sin WordOps
**Depende de:** E7-T3 · **Prioridad:** p2 · **Etiqueta:** `step-48-php-debian`
**Ficheros:** `wie/php.py`, `tests/test_php.py`

**Terminado cuando**
1. CUANDO `nginx -t` falla EL SISTEMA DEBE restaurar el vhost y salir con código 1.
2. CUANDO el vhost no usa un socket reconocible EL SISTEMA DEBE no editarlo.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_php.py
```

### E7-T5 · Límites y documentación
**Depende de:** E7-T1, E1-T8 · **Prioridad:** p1 · **Etiqueta:** `step-49-php-limites`
**Ficheros:** `wie/php.py`, `README.md`, `tests/test_php.py`

**Terminado cuando**
1. CUANDO `.user.ini` ya tiene otras líneas EL SISTEMA DEBE conservarlas.
2. CUANDO se repite el comando EL SISTEMA DEBE sustituir su bloque, no añadir otro.
3. CUANDO `.user.ini` se ve desde fuera EL SISTEMA DEBE deshacer y avisar.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_php.py
grep -q "wie php" README.md
```

## Fuera de alcance

Ajustar pools de PHP-FPM, instalar PHP sin WordOps, Apache, paneles y quitar versiones viejas.
