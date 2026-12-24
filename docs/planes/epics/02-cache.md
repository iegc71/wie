# 02 · Cache

Vacía las cachés de **un** sitio. Hoy `wie import` y `wie backup restore` usan `wo clean --all`, que vacía Redis entero: afecta a todos los sitios y a cualquier otra aplicación del servidor.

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
| `wie cache status [servidor] [sitio]` | Qué capas hay. Solo lectura |
| `wie cache flush [servidor] [sitio]` | Vacía las de ese sitio |
| `wie cache flush --whole-server` | Usa `wo clean --all`, avisando de lo que arrastra |
| `wie cache redis-enable`, `redis-disable` | Activa o quita la caché de objetos |

```
$ wie cache flush ejemplo.com
Cachés de ejemplo.com: WP Rocket, Elementor, Redis (solo este sitio), nginx
¿Vaciarlas? [s/n] s
✓ WP Rocket  ✓ Elementor  ✓ Redis  ✓ nginx: 214 páginas
La portada responde 200.
```

`wie/cache.py` es un grupo de Typer (`cache_app`), como `salva_app`.

## Hechos comprobados (2026-12-23)

- `wo clean --all` (WordOps 3.23.1): borra `/var/run/nginx-cache/*`, reinicia nginx, ejecuta `redis-cli flushall` y vacía OPcache de todos los PHP.
- WordOps crea los sitios con la misma base 0 de Redis y `WP_REDIS_PREFIX='dominio:'`.
- Redis Object Cache: `wp cache flush` ejecuta `FLUSHDB`, que vacía la base entera, salvo que haya prefijo **y** `WP_REDIS_SELECTIVE_FLUSH`. Esa constante también se lee del entorno: no hay que tocar `wp-config.php`.
- La caché FastCGI de nginx es una sola zona para todos los sitios, con clave `$scheme$request_method$host$request_uri`. Cada fichero lleva una línea `KEY: httpsGETejemplo.com/…`.
- En sitios `--wpredis`, las páginas están en Redis, en claves `nginx-cache:<esquema><método><host><uri>`.
- OPcache se refresca solo cada 5 segundos: no hace falta vaciarla.
- **No uses** la acción `rt_nginx_helper_purge_all` (plugin Nginx Helper): vacía la zona de todos los sitios.

**Sin verificar:** la purga de nginx se probó con ficheros simulados, no en un servidor real.

## Órdenes, de dentro afuera

### 1. Plugins de caché y maquetadores

`s.php(_PURGAR_PHP, plugins=True)`, con `export WP_REDIS_SELECTIVE_FLUSH=1` delante de la orden.

**Varias de estas purgas llaman a `wp_cache_flush()`** (WP-Optimize, Breeze, SG Optimizer), y Redis Object Cache entonces vacía la base entera salvo que haya prefijo y vaciado selectivo. Por eso, antes de llamar a nada, el PHP mira si el Redis quedaría compartido (`_COMPARTIDO_PHP` en `wie/cache.py`): si `object-cache.php` es de Redis Object Cache y falta el prefijo (con `trim`) o la constante, no se purga **ningún** plugin (Elementor también dispara la purga de Breeze), se avisa y se sigue con las demás capas. Con la caché de objetos de otro plugin, se purga igualmente.

El bloque de abajo es la parte de purga, que va después de esa comprobación:

```php
<?php
// Cada purga se llama solo si existe. Un fallo en una no impide las demás.
remove_all_actions('rt_nginx_helper_purge_all');   // vaciaría la zona de nginx de todos los sitios
$hecho = []; $mal = [];
$probar = function ($nombre, $hay, $hacer) use (&$hecho, &$mal) {
    if (!$hay) { return; }
    try { $hacer(); $hecho[] = $nombre; } catch (\Throwable $e) { $mal[$nombre] = $e->getMessage(); }
};
$probar('wp-rocket', function_exists('rocket_clean_domain'), fn() => rocket_clean_domain());
$probar('wp-super-cache', function_exists('wp_cache_clear_cache'), fn() => wp_cache_clear_cache());
$probar('w3-total-cache', function_exists('w3tc_flush_all'), fn() => w3tc_flush_all());
$probar('litespeed-cache', has_action('litespeed_purge_all'), fn() => do_action('litespeed_purge_all'));
$probar('wp-fastest-cache', function_exists('wpfc_clear_all_cache'), fn() => wpfc_clear_all_cache(true));
$probar('cache-enabler', has_action('cache_enabler_clear_complete_cache'), fn() => do_action('cache_enabler_clear_complete_cache'));
$probar('sg-cachepress', function_exists('sg_cachepress_purge_everything'), fn() => sg_cachepress_purge_everything());
$probar('breeze', has_action('breeze_clear_all_cache'), fn() => do_action('breeze_clear_all_cache'));
$probar('wp-optimize', function_exists('wpo_cache_flush'), fn() => wpo_cache_flush());
$probar('hummingbird', has_action('wphb_clear_page_cache'), fn() => do_action('wphb_clear_page_cache'));
$probar('autoptimize', class_exists('autoptimizeCache'), fn() => autoptimizeCache::clearall(false));   // sin false propaga a la caché de página
$probar('elementor', class_exists('\Elementor\Plugin'), fn() => \Elementor\Plugin::$instance->files_manager->clear_cache());
echo 'WIE_JSON ' . wp_json_encode(['hecho' => $hecho, 'fallos' => (object) $mal]) . "\n";
```

Si WordPress no carga con plugins, avisa y sigue con lo demás: la caché hay que vaciarla sobre todo cuando algo falla.

### 2. Divi, caché de objetos y transients

```sh
[ -d "$R/wp-content/et-cache" ] && find "$R/wp-content/et-cache" -mindepth 1 -delete
wpx transient delete --all --skip-plugins --skip-themes
```

La caché de objetos, **siempre** con `_vaciar_objetos(s.remoto, s.dominio, poner_prefijo)` de `wie/importar.py` (guía 01, ya hecha): mira si es de Redis Object Cache y si tiene prefijo, y solo entonces vacía. Devuelve `sin_persistente`, `vaciada`, `prefijo_nuevo`, `sin_prefijo`, `ajena` o `fallo`; las tres últimas van a `avisos`. No ejecutes `wpx cache flush` por tu cuenta.

Para `status`, el PHP devuelve además el tipo de `object-cache.php` visto en `WP_CONTENT_DIR` (`no`, `redis` o `ajena`; ver `_OBJETOS_PHP` en `wie/cache.py`): la carpeta puede no ser `$R/wp-content`. El tipo mirado en disco solo vale si WordPress no responde. Si hay prefijo sale de:

```php
<?php
echo 'WIE_JSON ' . wp_json_encode([
    'objetos' => (bool) wp_using_ext_object_cache(),
    'prefijo' => defined('WP_REDIS_PREFIX') && trim((string) WP_REDIS_PREFIX) !== '',   // solo sí o no: puede salir de una clave secreta
]) . "\n";
```

### 3. Páginas de nginx de ese dominio (como root)

```sh
D=ejemplo.com; Z=/var/run/nginx-cache
[ -d "$Z" ] || { printf 'WIE\tnginx\tno\n'; exit 0; }
E=$(printf %s "$D" | sed 's/\./\\./g')
n=$(find "$Z" -type f -exec grep -alE -m1 "^KEY: https?(GET|HEAD)(www\.)?$E/" {} + 2>/dev/null \
  | while IFS= read -r f; do rm -f -- "$f" && echo x; done | wc -l | tr -d ' ')
printf 'WIE\tnginx\t%s\n' "$n"
```

`D` ya pasó `_DOMINIO_RE`. La `/` final evita borrar `ejemplo.com.mx`.

Páginas en Redis (sitios `--wpredis`), en el mismo script. El vhost de WordOps es `/etc/nginx/sites-available/<dominio>`:

```sh
grep -q 'include common/redis-php' /etc/nginx/sites-available/ejemplo.com 2>/dev/null || exit 0
redis-cli --scan --pattern "nginx-cache:http*ejemplo.com/*" | grep -E '^nginx-cache:https?(GET|HEAD)(www\.)?ejemplo\.com/' \
  | while IFS= read -r k; do redis-cli unlink "$k" </dev/null; done | wc -l
```

Sin root, avisa de que nginx no se ha vaciado y muestra el comando.

### 4. Final

Pide la portada una vez (`tomar(s, [home])`) para calentarla y decir su código. Si `wie/cloudflare.py` existe y hay token guardado para el dominio, purga también Cloudflare: `POST /zones/{id}/purge_cache` con `{"hosts": ["ejemplo.com", "www.ejemplo.com"]}`. Necesita el permiso Cache Purge; si responde 401 o 403, solo avisa.

## Redis

**No uses `wp redis enable`, `wp redis disable` ni `wp plugin deactivate redis-cache` cargando el plugin.** En redis-cache 3.1.2 las tres llaman a `Predis->flush()`, que ejecuta `flushdb()` sin mirar el prefijo ni `WP_REDIS_SELECTIVE_FLUSH`: vacían el Redis de todos los sitios. El plugin se instala y se desactiva siempre con `--skip-plugins --skip-themes`, y el drop-in (`WP_CONTENT_DIR/object-cache.php`) lo pone y lo quita `wie`, como el dueño.

`redis-enable`:
1. Exige `permisos["redis"] == "yes"`. Si no hay Redis, dice cómo instalarlo (`sudo wo stack install --redis`) y para.
2. Si `object-cache.php` es de otro plugin, para y dice de quién es (`_DROPINS_SCRIPT`).
3. Si no hay drop-in y su ruta cae fuera de la raíz del sitio, para antes de cambiar nada: no cabría en la copia y `wie undo` dejaría Redis activo sin prefijo.
4. `Copia` de `wp-config.php` y del drop-in (también si no existía).
5. Si la caché estaba activa sin prefijo, quita el drop-in antes de cambiar nada.
6. Si faltan: `wpx config set WP_REDIS_PREFIX 'ejemplo.com-a1b2:'` (4 caracteres hexadecimales de un hash de la ruta del sitio: dos WordPress con el mismo dominio no deben compartir claves; un prefijo que ya exista no se toca) y `wpx config set WP_REDIS_SELECTIVE_FLUSH true --raw`.
7. `wpx plugin install redis-cache --activate`, copia `includes/object-cache.php` del plugin como drop-in y vacía las claves de este sitio con `_vaciar_objetos`.
8. `_probar_redis(s.remoto)`: solo «persistente» es éxito. Si no, se quita el drop-in, se desactiva el plugin si lo activó `wie` y se restaura la copia.

`redis-disable`: vacía las claves de este sitio con `_vaciar_objetos`, borra el drop-in y desactiva el plugin. No borra las constantes. El drop-in solo entra en la copia si las claves se pudieron vaciar: si no, `wie undo` lo repondría con datos viejos, y se avisa. Al volver atrás sin copia se pone antes el prefijo, para no leer claves viejas.

`wie undo` repone ficheros, no reactiva el plugin: dilo en el resumen. Si WordPress no carga, el prefijo y el estado del plugin no se conocen: no afirmes que no hay, ni escribas el prefijo.

Si una vuelta atrás no se completa, no se apunta como hecha y el comando sale con 1.

### Pendiente de E2-T5 (tercera revisión)

El código ya está en la rama, sin aprobar. Falta corregir en `wie/cache.py`, con tests:

1. Si falla `wp plugin deactivate`, los avisos dicen «desactívalo desde WordPress». Desde el panel el plugin está cargado y su `on_deactivation` hace `flushdb()`: vacía el Redis de todos. Recomienda `wie cache redis-disable` (funciona con el plugin activo y sin drop-in) y avisa de que no se desactive desde el panel.
2. `redis-enable` con una caché activa con prefijo: un Ctrl+C durante la prueba borra `object-cache.php` sin copia, y un fallo de la prueba también. No quites al interrumpir un drop-in que ya estaba; cópialo antes de borrarlo y, si la prueba falla, quítalo después de `copia.restaurar()` para que la copia no lo reactive.
3. Si falla `copia.terminar()`, el cambio queda hecho y no se dice. Captúralo, di cómo ha quedado Redis y sigue con `_tras_cambiar`.

Dudas abiertas: el resumen de `wie undo` tras `redis-enable` no dice que el plugin sigue activo; la guía no explica que también se para con la caché activa sin prefijo y la carpeta fuera de la raíz.

En las pruebas sueltas usa un `HOME` temporal: fuera de `conftest.py` se escribe en el `~/.wie` real.

## Errores que no debes cometer

- Ejecutar `redis-cli flushall` o `flushdb`.
- Mostrar `WP_REDIS_PREFIX` o `WP_CACHE_KEY_SALT`: el segundo es una clave de `wp-config.php`, y el plugin lo usa de prefijo si falta el primero.
- Vaciar la caché de objetos sin prefijo, o llamar a `cache flush` sin pasar por `_vaciar_objetos`.
- Cargar los plugins para el paso 2: si uno está roto, no se vaciaría nada.
- Dar error si falla una capa: se anota y se sigue. Código 1 solo si no se vació ninguna.

## Tareas

### E2-T1 · Detectar las capas de caché
**Depende de:** E1-T4 · **Prioridad:** p0 · **Etiqueta:** `step-11-capas-de-cache`
**Ficheros:** `wie/cache.py`, `wie/cli.py`, `tests/test_cache.py`

`cache_app` y `wie cache status`, con `--json`. Para saber si un plugin está, usa las mismas condiciones del PHP del punto 1, sin llamar a nada.

**Terminado cuando**
1. CUANDO hay Redis sin prefijo EL SISTEMA DEBE decirlo en `status` como aviso.
2. CUANDO se ejecuta `status` EL SISTEMA DEBE no enviar ninguna orden de vaciado.
3. CUANDO WordPress no carga con plugins EL SISTEMA DEBE mostrar las demás capas igualmente.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_cache.py
```

### E2-T2 · Vaciar las cachés de WordPress
**Depende de:** E2-T1, E1-T7 · **Prioridad:** p0 · **Etiqueta:** `step-12-vaciar-wordpress`
**Ficheros:** `wie/cache.py`, `tests/test_cache.py`

`vaciar(s, poner_prefijo=False)` con los puntos 1, 2 y 4, y el comando `flush`. `vaciar` no pregunta ni imprime: devuelve `{"hecho": [...], "avisos": [...]}`. Pregunta el comando.

**Terminado cuando**
1. CUANDO `_vaciar_objetos` devuelve `sin_prefijo`, `ajena` o `fallo` EL SISTEMA DEBE ponerlo en `avisos` y seguir.
2. CUANDO no se pide `poner_prefijo` EL SISTEMA DEBE no cambiar `wp-config.php`.
3. CUANDO un plugin falla al purgar EL SISTEMA DEBE anotarlo y seguir.
4. CUANDO se responde `n` o se usa `--json` EL SISTEMA DEBE no vaciar nada.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_cache.py
```

### E2-T3 · Vaciar las páginas de nginx y Redis de un dominio
**Depende de:** E2-T2 · **Prioridad:** p0 · **Etiqueta:** `step-13-vaciar-nginx`
**Ficheros:** `wie/cache.py`, `tests/test_cache.py`

El punto 3 y `--whole-server`, cuyo aviso dice: «vacía Redis y nginx de TODOS los sitios y aplicaciones de este servidor».

**Terminado cuando**
1. CUANDO la carpeta tiene páginas de `ejemplo.com`, `www.ejemplo.com`, `ejemplo.com.mx` y `otro-ejemplo.com` EL SISTEMA DEBE borrar solo las dos primeras (test que ejecuta el script con `sh` sobre una carpeta temporal; se omite en Windows).
2. CUANDO no hay root EL SISTEMA DEBE vaciar el resto y mostrar el comando para nginx.
3. CUANDO no se usa `--whole-server` EL SISTEMA DEBE no ejecutar nunca `wo clean`.
4. CUANDO el vhost no incluye `common/redis-php` EL SISTEMA DEBE no llamar a `redis-cli`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_cache.py
```

### E2-T4 · Dejar de vaciar todo el servidor al importar y restaurar
**Depende de:** E2-T3, E1-T8 · **Prioridad:** p0 · **Etiqueta:** `step-14-quitar-wo-clean`
**Ficheros:** `wie/importar.py`, `wie/servidor/wie_salva.py`, `wie/undo.py`, `tests/test_importar.py`, `tests/test_salva.py`

**`_caches_y_redis`** (`wie/importar.py`): sustituye `cache flush` por `_vaciar_objetos(remoto, plan.domain, poner_prefijo=True)`, y `wo clean --all` por el script del punto 3 completo: páginas de nginx **y** páginas en Redis. Ese script pasa a `wie/importar.py`, y `wie/cache.py` lo importa de ahí. Si `_vaciar_objetos` no pudo vaciar, avisa al terminar.

**`vaciar_caches`** (`wie/servidor/wie_salva.py`) corre en el VPS solo con la biblioteca estándar y no puede importar nada de `wie`. Escribe lo mismo en Python:

1. El drop-in es `WP_CONTENT_DIR/object-cache.php` (pregúntalo con `wp eval`), no siempre `wp-content/`. Si no está y se sabe cuál es la carpeta: `wp(sitio, "cache", "flush")`. Si no se sabe cuál es y tampoco está en `wp-content/`: no vacía; `log` con el motivo.
2. Si el fichero no contiene `Redis Object Cache`: no vacía; `log` con el motivo.
3. Si lo contiene: el mismo `eval` de `_vaciar_objetos`, con `trim` sobre el prefijo. Con `WIE_P=si`, vacía; con `WIE_P=no`, `config set WP_REDIS_PREFIX <dominio>: --type=constant`; con otra cosa, no vacía y lo apunta.
4. Páginas de nginx: recorre la carpeta, lee los primeros 2.000 bytes de cada fichero y compara con la misma expresión.
5. Páginas en Redis, solo si el vhost incluye `common/redis-php`: `redis-cli --scan --pattern …`, filtra con la expresión y `unlink`.

Las órdenes 1 y 3 necesitan `WP_REDIS_SELECTIVE_FLUSH=1`. `sudo` limpia el entorno: añade a `wp()` un parámetro que ponga `env WP_REDIS_SELECTIVE_FLUSH=1` delante de WP-CLI, **después** de `sudo -n -u dueño -H`. El dominio es el nombre del sitio; mira cómo lo obtiene quien llama y pásalo como argumento. Sube `VERSION` a `"2"`.

**`wie undo`** pasa a usar `vaciar(s, poner_prefijo=<si había tablas>)`.

**Terminado cuando**
1. CUANDO se busca `wo clean` en `wie/importar.py` y `wie/servidor/wie_salva.py` EL SISTEMA DEBE no encontrar ninguna llamada.
2. CUANDO `vaciar_caches` corre con páginas de dos dominios EL SISTEMA DEBE borrar solo las del suyo.
3. CUANDO se importa un sitio EL SISTEMA DEBE seguir probando Redis como antes.
4. CUANDO `object-cache.php` es de Redis Object Cache y no hay prefijo EL SISTEMA DEBE no ejecutar `cache flush`, tampoco en `wie_salva.py`.
5. CUANDO el sitio guarda sus páginas en Redis EL SISTEMA DEBE borrar solo las claves de su dominio.

**Comprobar**
```bash
status=0; grep -n '"clean"\|wo clean' wie/importar.py wie/servidor/wie_salva.py || status=$?; test "$status" -eq 1
uv run --no-project pytest -q tests/test_importar.py tests/test_salva.py tests/test_undo.py
```

### E2-T5 · Activar y quitar Redis
**Depende de:** E2-T2, E1-T6 · **Prioridad:** p2 · **Etiqueta:** `step-15-redis`
**Ficheros:** `wie/cache.py`, `README.md`, `tests/test_cache.py`

La sección «Redis». Documenta `wie cache` en el README.

**Terminado cuando**
1. CUANDO la prueba real no es «persistente» EL SISTEMA DEBE desactivar Redis, restaurar `wp-config.php` y salir con código 1.
2. CUANDO hay un `object-cache.php` de otro plugin EL SISTEMA DEBE parar sin cambiar nada.
3. CUANDO no hay Redis en el servidor EL SISTEMA DEBE decir cómo instalarlo.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_cache.py
grep -q "wie cache" README.md
```

## Fuera de alcance

Instalar Redis, Varnish, Memcached y configurar plugins de caché.
