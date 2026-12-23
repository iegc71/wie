# 10 · Local

Copia un sitio de producción a un sitio de **Local** (la aplicación de WP Engine) en tu equipo, protegido para que no envíe correos ni cobre a nadie.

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

## Decisiones

- El sitio de Local lo crea el usuario en la aplicación, con cualquier nombre. `wie` lo llena.
- Solo macOS por ahora. En Linux y Windows: mensaje claro y código 1. No se han comprobado sus rutas.
- Nada va de local a producción.

## Comandos

| Comando | Qué hace |
|---|---|
| `wie local list` | Sitios de Local, su estado y su dirección |
| `wie local pull [servidor] [sitio] --into <nombre>` | Descarga y monta |
| `wie local pull --from copia.zip --into <nombre>` | Monta un zip de `wie export` o `wie backup download` |

```
$ wie local pull ejemplo.com --into ejemplo
Sitio de Local: ejemplo (http://ejemplo.local, PHP 8.4, encendido)
Se sustituirá su contenido. La copia lleva datos personales de clientes.
¿Seguir? [s/n] s
✓ Descargado  ✓ Montado  ✓ URL cambiadas: 4.210
✓ Protegido: sin correo, sin cron, sin pagos, sin indexar
Ábrelo: http://ejemplo.local
```

## Hechos comprobados (Local 10.2.0 en macOS, 2026-12-23)

- Datos en `~/Library/Application Support/Local/`:
  - `sites.json`: objeto por id, con `id`, `name`, `path` (empieza por `~`), `domain`, `services` (`php`, `mysql` o `mariadb`, `nginx`, `mailpit`; cada uno con `version`), `mysql` (`database`, `user`, `password`) y `multiSite`.
  - `site-statuses.json`: `{"<id>": "running" | "halted"}`.
  - `router.json`: `{"mode": "localhost"}` o por dominio. Con `localhost`, la dirección es `http://localhost:<puerto>`, **no** `http://nombre.local`.
- Raíz web: `<path>/app/public`. `wp-config.php` está dentro.
- La base de datos solo responde con el sitio encendido.
- Entorno que Local da a su terminal (`ssh-entry/<id>.sh`). Ese fichero solo existe si alguna vez se abrió el terminal del sitio: no dependas de él, constrúyelo:

```sh
A="$HOME/Library/Application Support/Local"
X=/Applications/Local.app/Contents/Resources/extraResources
export MYSQL_HOME="$A/run/ID/conf/mysql" PHPRC="$A/run/ID/conf/php"
export WP_CLI_CONFIG_PATH="$X/bin/wp-cli/config.yaml" WP_CLI_DISABLE_AUTO_CHECK_UPDATE=1
export PATH="$X/bin/wp-cli/posix:$PHPBIN:$MYSQLBIN:$PATH"
```

- **WP-CLI 3.0.1 falla con espacios en la ruta** de `mysqldump` y `mysql` (`env: …/Library/Application: No such file or directory`); la 2.12.0 no. Local guarda ahí sus programas: crea en una carpeta temporal un enlace a `MYSQLBIN`, pon el enlace en `PATH` y bórralo al terminar. Probado.
- `PHPBIN` y `MYSQLBIN` son `<lightning-services>/php-8.1.29+0/bin/darwin-arm64/bin`. Búscalos en `$A/lightning-services` y en `$X/lightning-services`, con `php-<versión>+*` y carpeta `darwin-arm64` o `darwin`; si hay varios, el `+N` mayor.
- Mailpit captura el correo que envía PHP, pero **no** el de plugins SMTP, que hablan directamente con su servidor.
- El `tar` de macOS admite `--no-same-owner`. `stat -c` no existe: `_PERMISOS_SCRIPT` no sirve aquí.

**Sin verificar:** no se ha hecho ninguna importación en Local.

## Funcionamiento

```python
class _Local(_Remoto):
    """Un sitio de Local: mismas órdenes, sin SSH."""
    def __init__(self, sitio: SitioLocal): ...      # modo "directo", root, cfg, owner = tu usuario
    def _comando(self, script, como_dueno):
        return ["sh", "-c", self.entorno() + script]   # las variables de arriba, con shlex.quote
```

1. Localiza el sitio por nombre o dominio. Si está apagado: «Enciéndelo en Local y repite el comando».
2. `_INFO_SCRIPT` con ese `_Local`. **Lee y guarda su `home` actual**: es la dirección local buena, sea cual sea el modo del router.
3. Si no está limpio (`Plan.limpio`), segunda confirmación. No te niegues: actualizar una copia local es lo normal.
4. Descarga: `_download_pieces` (`wie/cli.py:1194`) a una carpeta temporal, que se borra en un `finally`. Con `--from`, se usa ese zip.
5. `_verificar_respaldo` y `_aplicar` con un `Plan` de `wo=False`, `sudo_root=False`, `redis=False`, `ip=None` y **`domain` igual al dominio de origen**: así `_aplicar` no cambia las URL y lo hace el paso 6.
6. URL, con `_reemplazar_url`. `O` es el dominio de origen sin `www`; `L`, el `home` local:

   | De | A |
   |---|---|
   | `https://www.O`, `http://www.O`, `https://O`, `http://O` | `L` |
   | los mismos con `\/` | `L` con `\/` |

   Después, `wpx option update home L` y `siteurl L`.
7. Protecciones.
8. Comprueba con `_probar_web` o, si `L` lleva puerto, pidiendo `L` con `curl`.

`wp-content-initial` del sitio de Local se ofrece borrar al final, como hace `wie import`.

## Protecciones

Se aplican siempre, sin preguntar, y se listan al terminar. Con `--skip-plugins --skip-themes`:

```sh
rm -f "$R/wp-content/object-cache.php" "$R/wp-content/advanced-cache.php"
wpx config set WP_ENVIRONMENT_TYPE local
wpx config set DISABLE_WP_CRON true --raw
wpx config set WP_CACHE false --raw
wpx option update blog_public 0
```

Los dos drop-ins se quitan **antes** de que nada cargue WordPress, justo después de subir `wp-content`. Para eso, `_aplicar` gana un parámetro opcional `tras_subir: Callable | None = None`, que se llama en ese punto.

Plugins que se desactivan si están activos (`wpx plugin deactivate … --skip-plugins --skip-themes`):

```python
DESACTIVAR = {
    "correo": ["wp-mail-smtp", "wp-mail-smtp-pro", "fluent-smtp", "post-smtp", "easy-wp-smtp", "mailgun", "sendgrid-email-delivery-simplified"],
    "caché": ["wp-rocket", "litespeed-cache", "w3-total-cache", "wp-super-cache", "wp-fastest-cache", "cache-enabler",
              "breeze", "sg-cachepress", "nginx-helper", "redis-cache", "autoptimize", "cloudflare"],
    "seguridad": ["wordfence", "better-wp-security", "sucuri-scanner", "all-in-one-wp-security-and-firewall", "really-simple-ssl"],
    "copias": ["updraftplus", "backwpup", "duplicator", "duplicator-pro", "all-in-one-wp-migration"],
}
```

Con WooCommerce: desactiva las pasarelas y los avisos a otros sistemas.

```php
<?php
global $wpdb;
$n = 0;
foreach ($wpdb->get_col("SELECT option_name FROM {$wpdb->options} WHERE option_name LIKE 'woocommerce\_%\_settings'") as $o) {
    $v = get_option($o);
    if (is_array($v) && ($v['enabled'] ?? '') === 'yes' && isset($v['title']) && !in_array($o, ['woocommerce_bacs_settings', 'woocommerce_cheque_settings', 'woocommerce_cod_settings'], true)) {
        $v['enabled'] = 'no'; update_option($o, $v); $n++;
    }
}
$w = 0;
if ($wpdb->get_var("SHOW TABLES LIKE '{$wpdb->prefix}wc_webhooks'")) {
    $w = (int) $wpdb->query("UPDATE {$wpdb->prefix}wc_webhooks SET status = 'disabled' WHERE status = 'active'");
}
echo 'WIE_JSON ' . wp_json_encode(['pasarelas' => $n, 'webhooks' => $w]) . "\n";
```

Aviso final fijo: «Los plugins pueden guardar claves reales de otros servicios. No hagas pedidos de prueba con tarjetas reales».

## Errores que no debes cometer

- Suponer `http://<nombre>.local`: usa el `home` que tenía el sitio.
- Cambiar `//ejemplo.com` sin el esquema: quedarían enlaces `https` a un sitio que solo tiene `http`.
- Tocar un sitio de Local que no sea el elegido, o `sites.json`.
- Dejar el zip temporal: lleva contraseñas y datos de clientes.
- Escribir nada en el servidor de producción.

## Tareas

### E10-T1 · Encontrar los sitios de Local
**Depende de:** E1-T3 · **Prioridad:** p0 · **Etiqueta:** `step-61-local-listar`
**Ficheros:** `wie/local.py`, `wie/cli.py`, `tests/test_local.py`

Los tests crean una carpeta falsa con `sites.json` y `lightning-services` en `tmp_path`.

**Terminado cuando**
1. CUANDO no está Local o el sistema no es macOS EL SISTEMA DEBE explicarlo y salir con código 1.
2. CUANDO hay `php-8.1.29+0` y `php-8.1.29+2` EL SISTEMA DEBE elegir el `+2`.
3. CUANDO se usa `--json` EL SISTEMA DEBE no incluir la clave de la base de datos.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_local.py
```

### E10-T2 · Ejecutar órdenes en un sitio de Local
**Depende de:** E10-T1 · **Prioridad:** p0 · **Etiqueta:** `step-62-local-ejecutar`
**Ficheros:** `wie/local.py`, `tests/test_local.py`

**Terminado cuando**
1. CUANDO la ruta tiene espacios EL SISTEMA DEBE ejecutar la orden sin romperse (test real con `sh`; se omite en Windows).
2. CUANDO el sitio está apagado EL SISTEMA DEBE pedir que se encienda, sin intentar conectar con la base de datos.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_local.py
```

### E10-T3 · Montar un zip en Local
**Depende de:** E10-T2 · **Prioridad:** p0 · **Etiqueta:** `step-63-local-montar`
**Ficheros:** `wie/local.py`, `wie/importar.py`, `tests/test_local.py`, `tests/test_importar.py`

**Terminado cuando**
1. CUANDO el `home` local es `http://localhost:10004` EL SISTEMA DEBE cambiar a esa dirección todas las formas de la tabla.
2. CUANDO se llama a `_aplicar` sin `tras_subir` EL SISTEMA DEBE comportarse como antes.
3. CUANDO algo falla EL SISTEMA DEBE ofrecer volver al contenido anterior con `_revertir`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_local.py tests/test_importar.py
```

### E10-T4 · Protecciones
**Depende de:** E10-T3 · **Prioridad:** p0 · **Etiqueta:** `step-64-local-proteger`
**Ficheros:** `wie/local.py`, `tests/test_local.py`

**Terminado cuando**
1. CUANDO hay un plugin SMTP activo EL SISTEMA DEBE desactivarlo.
2. CUANDO falla una protección EL SISTEMA DEBE decir cuál en rojo y salir con código 1.
3. CUANDO no hay WooCommerce EL SISTEMA DEBE no fallar.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_local.py
```

### E10-T5 · Todo seguido desde el servidor
**Depende de:** E10-T4 · **Prioridad:** p1 · **Etiqueta:** `step-65-local-pull`
**Ficheros:** `wie/local.py`, `README.md`, `tests/test_local.py`

**Terminado cuando**
1. CUANDO termina o se cancela con Ctrl+C EL SISTEMA DEBE borrar el zip temporal.
2. CUANDO se lee del servidor EL SISTEMA DEBE no enviar ninguna orden que escriba en él.
3. CUANDO se usa `--from` EL SISTEMA DEBE no conectarse a ningún servidor.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_local.py
grep -q "wie local" README.md
```

## Fuera de alcance

Crear el sitio en Local, subir cambios a producción, anonimizar clientes, staging en el VPS y otras aplicaciones (DevKinsta, MAMP).
