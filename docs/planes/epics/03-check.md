# 03 · Check

`wie check` dice qué está mal en un sitio y su servidor, y con qué comando se arregla. Solo lectura.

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

`wie check [servidor] [sitio]` · `--only errors,ssl` · `--all` (todos los sitios del servidor, una línea por sitio) · `--json`

```
$ wie check ejemplo.com
Servidor   nginx, PHP 8.2, MariaDB y Redis en marcha · disco 71 %
WordPress  7.2 · 23 plugins

● ALTO   plugin formularios-x 2.1: fallo de seguridad conocido (CVSS 9,8), corregido en 2.1.4
         → wie update ejemplo.com --only formularios-x
● MEDIO  PHP 8.2 deja de recibir parches el 31-12-2026
         → wie php switch ejemplo.com --to 8.4
● BAJO   1.800 metadatos huérfanos
         → wie db clean ejemplo.com

1 alto, 1 medio, 1 bajo.
```

JSON: `{"command": "check", "sitio", "fecha", "datos": {inspector: {...}}, "hallazgos": [...]}`. Código 2 si hay hallazgos altos o medios.

## Cómo se construye

Cada inspector es un fichero de `wie/inspectors/` con dos partes separadas:

```python
NOMBRE = "server"
def recoger(s) -> dict                       # ejecuta scripts; devuelve texto y números, sin opinar
def interpretar(datos: dict, hoy: date) -> list[Hallazgo]   # función pura: se prueba sin servidor
```

`wie/inspectors/__init__.py` tiene la lista `INSPECTORES` en orden. `wie/check.py` los recorre: si uno falla, añade un hallazgo `info` «no se pudo revisar: motivo» y sigue.

Si WordPress no carga, los inspectores que lo necesitan se saltan y aparece un hallazgo alto con orden `wie rescue`.

## Qué mira cada inspector

### `server` (como root; sin root, lo que se pueda)

```sh
D=ejemplo.com
for u in nginx apache2 httpd mariadb mysql mysqld redis-server redis valkey-server; do
  e=$(systemctl is-active "$u" 2>/dev/null); f=$(systemctl is-enabled "$u" 2>/dev/null)
  case "$f" in enabled|enabled-runtime|static|alias) printf 'WIE\tservicio.%s\t%s\n' "$u" "$e";; esac
done
systemctl list-units --type=service --all --no-legend --plain 'php*-fpm.service' 2>/dev/null \
  | awk '{printf "WIE\tservicio.%s\t%s\n", $1, $3}'
df -Pk / "$R" 2>/dev/null | awk 'NR>1{printf "WIE\tdisco.%s\t%s %s\n", $6, $5, $4}'
df -Pi "$R" 2>/dev/null | awk 'NR==2{printf "WIE\tinodos\t%s\n", $5}'
awk '/^MemTotal|^MemAvailable|^SwapTotal|^SwapFree/{gsub(":","",$1); printf "WIE\tmem.%s\t%s\n",$1,$2}' /proc/meminfo
printf 'WIE\tcarga\t%s %s\n' "$(cut -d' ' -f1-3 /proc/loadavg)" "$(nproc)"
[ -f /var/run/reboot-required ] && printf 'WIE\treinicio\tyes\n'
command -v nginx >/dev/null && { nginx -t >/dev/null 2>&1 && printf 'WIE\tnginx_t\tok\n' || printf 'WIE\tnginx_t\tmal\n'; }
printf 'WIE\toom\t%s\n' "$(journalctl -k --since '-7 days' --no-pager 2>/dev/null | grep -c 'Out of memory')"
```

Se ejecuta con `como_root`, que no define `$R`: antepón `R=<raíz con shlex.quote>`.

| Dato | Riesgo |
|---|---|
| Servicio habilitado que no está `active` | alto → `wie rescue` |
| Disco ≥ 95 % · ≥ 85 % | alto · medio |
| Inodos ≥ 90 % | alto |
| `nginx -t` mal | alto: el próximo reinicio fallará |
| Procesos muertos por falta de memoria en 7 días | medio |
| Memoria disponible < 5 % | medio |
| Reinicio pendiente | bajo |

### `php`

La versión del sitio **no** es la de la consola. Se lee de nginx, como root:

```sh
D=ejemplo.com; E=$(printf %s "$D" | sed 's/\./\\./g')
F=$(grep -rlE "server_name[^;]*[[:space:]]$E([[:space:];]|$)" /etc/nginx/sites-enabled /etc/nginx/conf.d 2>/dev/null | head -n 1)
[ -n "$F" ] || exit 0
V=$(grep -vE '^[[:space:]]*#' "$F" | grep -oE 'php[0-9]\.?[0-9]' | head -n 1 | tr -d 'php.')
printf 'WIE\tvhost\t%s\nWIE\tversion\t%s\n' "$F" "$V"
P=$(printf %s "$V" | sed 's/^\(.\)/\1./')
command -v "php-fpm$P" >/dev/null && "php-fpm$P" -i 2>/dev/null \
  | awk -F' => ' '/^(memory_limit|upload_max_filesize|post_max_size|max_execution_time|max_input_vars) /{printf "WIE\t%s\t%s\n",$1,$2}'
grep -h 'reached pm.max_children' /var/log/php$P-fpm.log /var/log/php/$P/*.log 2>/dev/null | wc -l | awk '{printf "WIE\tmax_children\t%s\n",$1}'
```

`84` y `8.4` son la misma versión: normaliza a `8.4`. Los valores de `php-fpm -i` no incluyen lo que cambie `.user.ini`: léelo también si existe (solo esas cinco claves).

Fin de soporte (comprobado en php.net el 2026-12-23):

```python
FIN_PHP = {"7.4": "2022-11-28", "8.0": "2023-11-26", "8.1": "2025-12-31", "8.2": "2026-12-31",
           "8.3": "2027-12-31", "8.4": "2028-12-31", "8.5": "2029-12-31", "8.6": "2030-12-31"}
```

Intenta actualizarla con `https://endoflife.date/api/v1/products/php/` (`result.releases[]`: `name`, `eolFrom`), con 5 segundos de límite. Si falla, usa la tabla.

| Dato | Riesgo |
|---|---|
| Versión sin soporte | alto → `wie php switch` |
| Termina en menos de 90 días | medio |
| `max_children` alcanzado | medio: hay peticiones esperando |
| `memory_limit` < 128M o `max_input_vars` < 1000 | bajo → `wie php limits` |

### `wordpress`

- `wpx core check-update --format=json`, `wpx plugin list --fields=name,title,status,version,update,update_version,requires_php,wporg_status --format=json` y lo mismo con `theme list`, con `--skip-plugins --skip-themes`.
- Sin actualizaciones, `core check-update` puede dar salida vacía: trátala como `[]`.
- `wpx core verify-checksums` escribe los ficheros malos en stderr: `Warning: File doesn't verify against checksum: ruta` y `Warning: File should not exist: ruta`.
- `wpx plugin verify-checksums --all --strict --format=json`: si todo está bien imprime una **frase**, no JSON. Si hay fallos, JSON con `plugin_name`, `file` y `message`.
- PHP en uploads: `find "$R/wp-content/uploads" -type f \( -iname '*.php' -o -iname '*.phtml' -o -iname '*.phar' \) ! -size 0 | head -n 50`. Un `index.php` de menos de 100 bytes no cuenta.
- Con `wpx eval`: `blog_public`, `WP_DEBUG`, `WP_DEBUG_DISPLAY`, número de administradores. Nunca nombres ni correos.

**Vulnerabilidades**, desde tu equipo: `GET https://www.wpvulnerability.net/plugin/<slug>/` y `/theme/<slug>/`. Sin clave. Campos comprobados:

```json
{"error": 0, "data": {"name": "...", "latest": "1764720000", "closed": 0, "closed_reason": "unknown",
 "vulnerability": [{"name": "...", "operator": {"min_version": null, "min_operator": null,
   "max_version": "5.3.2", "max_operator": "lt", "unfixed": "0"},
   "impact": {"cvss": {"score": "9.8"}}, "source": [{"name": "CVE-…", "link": "…"}]}]}}
```

- `vulnerability` es `null` si no hay ninguna o no conoce el slug. `closed` es 0 o 1: **decide él**, no `closed_reason`, que puede decir `unknown` en plugins activos. `latest` es la fecha Unix de la última versión, y puede faltar.
- `impact` puede ser lista vacía o faltar. Los números llegan a veces como texto.
- Hasta 4 peticiones a la vez, 10 segundos de límite, `User-Agent: wie`. Guarda cada respuesta 24 horas en `~/.wie/cache/vuln/`.
- El slug pasa por `^[a-z0-9-]+$` antes de ir en la URL. **Solo se envía el slug.**

```python
def afectada(version: str, op: dict) -> bool
    # Cumple el mínimo y el máximo que haya: lt <, le <=, gt >, ge >=, eq =.
    # Sin mínimo ni máximo: afectada solo si unfixed == "1".
def comparar_versiones(a: str, b: str) -> int
    # Trozos numéricos por número, rellenando con ceros (5.3 == 5.3.0).
    # Un trozo con letras (beta, rc) es menor que un número.
```

| Dato | Riesgo |
|---|---|
| Vulnerable, CVSS ≥ 7 o sin nota · < 7 | alto · medio → `wie update --only slug` |
| Vulnerable sin arreglo (`unfixed`) | alto: desactivarlo o cambiarlo |
| Retirado del directorio (`closed` = 1 o `wporg_status: closed`) | medio |
| Sin versión nueva en 2 años | bajo |
| Fichero oficial alterado o que sobra | alto → `wie files verify` |
| PHP en uploads | alto, confianza «probable» → `wie files verify` |
| `blog_public` = 0 | alto: Google no indexa el sitio |
| `WP_DEBUG_DISPLAY` activo con `WP_DEBUG` | medio |
| Actualizaciones pendientes | bajo, una sola línea con el total → `wie update` |

### `database`

Solo lo rápido; el detalle es de `wie db check`: tamaño (`wpx db size --size_format=b`), bytes que cargan solos y tablas dañadas (`wpx db check`, que sale con código distinto de 0).

```php
<?php
global $wpdb;
echo 'WIE_JSON ' . wp_json_encode(['autoload' => (int) $wpdb->get_var(
    "SELECT COALESCE(SUM(LENGTH(option_value)),0) FROM {$wpdb->options} WHERE autoload IN ('yes','on','auto-on','auto')")]) . "\n";
```

Más de 800.000 bytes: medio → `wie db check`. Es el límite de «Salud del sitio». Tabla dañada: alto → `wie db repair`.

### `cron`

`wpx cron event list --fields=hook,next_run_gmt,recurrence --format=json` y `DISABLE_WP_CRON`. Eventos con más de 1 hora de retraso: medio → `wie cron run`. Si existe la tabla `actionscheduler_actions`, cuenta `failed` y `pending` vencidas hace más de 1 hora.

### `errors`

Como root, las últimas 5.000 líneas de `/var/log/nginx/D.error.log`; como dueño, las 2.000 últimas de `wp-content/debug.log`. Sin WordOps, la ruta del `error_log` del vhost.

`agrupar(lineas) -> list[dict]`: busca `PHP (Fatal error|Parse error|Warning)` y la ruta `wp-content/(plugins|themes|mu-plugins)/<nombre>/…:línea` o `on line N`. Agrupa por tipo, componente, fichero y línea; cuenta y guarda la última fecha. Fatal o Parse en 24 horas: alto. Warning: bajo, y solo los tres más repetidos.

**No muestres la línea entera:** lleva IP de visitantes, URL y a veces datos personales. Solo tipo, componente, fichero, línea, número de veces y fecha.

### `ssl`

- Certificado que ve el público en `https://D` y `https://www.D`, con `ssl` y `socket` de Python (ver `certificado_servido` en la guía 06; si `wie/certificate.py` aún no existe, escribe ahí esa función). No válido: alto. Caduca en menos de 14 días: alto. En menos de 25: medio.
- A dónde apunta el dominio: `_evaluar_dns(dominio, s.ip)`.
- Caducidad del dominio con RDAP, en `wie/domain.py`:

```python
def caducidad_dominio(dominio) -> date | None
    # 1. https://data.iana.org/rdap/dns.json → services: [[tlds], [urls]]
    # 2. GET <url>domain/<dominio> → events[] con eventAction == "expiration" → eventDate
    # 3. Si es subdominio, quita la primera etiqueta y repite mientras queden dos.
```

  Hay RDAP para `.com .net .org .ec .ar .br .fr .uk .info`; no para `.es .mx .co .cl .pe .io .eu .us .uy`: en esos, hallazgo `info` con confianza «desconocido». Menos de 30 días: alto.
- Correo: registros MX, SPF (`TXT` que empieza por `v=spf1`) y DMARC (`_dmarc.D`). Con MX y sin SPF: medio. Sin DMARC: bajo.

### `backups`

Si existe `/usr/local/sbin/wie-salva`: `sudo -n /usr/bin/python3 /usr/local/sbin/wie-salva estado`. Sin salva correcta en 48 horas o con error: alto. Sitio no incluido o programa sin instalar: medio → `wie backup schedule`; pero si hay un plugin de copias activo (`updraftplus`, `duplicator`, `backwpup`, `all-in-one-wp-migration`), bajo.

### `web`

`tomar(s)`: página con error: alto → `wie rescue`. Además, tiempo de la portada con `curl -w '%{time_starttransfer}'`: más de 2 segundos, medio.

## Errores que no debes cometer

- Usar `php -v` como versión del sitio: es la de la consola.
- Decir «sin vulnerabilidades» si la API falló: es «desconocido».
- Mostrar IP, correos, usuarios o líneas de registro completas.
- Dar por parado un servicio que no está instalado: solo cuentan los habilitados.
- Leer `wp-config.php`: las constantes se piden con `wpx eval` o `wpx config get NOMBRE`, y nunca las de contraseñas.

## Tareas

### E3-T1 · Esqueleto de check con el inspector web
**Depende de:** E1-T4, E1-T5, E1-T7 · **Prioridad:** p0 · **Etiqueta:** `step-16-check-esqueleto`
**Ficheros:** `wie/check.py`, `wie/inspectors/__init__.py`, `wie/inspectors/web.py`, `wie/cli.py`, `tests/test_check.py`

**Terminado cuando**
1. CUANDO un inspector lanza un error EL SISTEMA DEBE seguir con los demás y añadir un hallazgo `info`.
2. CUANDO se usa `--only` con un nombre que no existe EL SISTEMA DEBE decir los válidos y salir con código 1.
3. CUANDO hay un hallazgo alto EL SISTEMA DEBE salir con código 2, también con `--json`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_check.py
```

### E3-T2 · Inspector del servidor
**Depende de:** E3-T1 · **Prioridad:** p0 · **Etiqueta:** `step-17-check-servidor`
**Ficheros:** `wie/inspectors/__init__.py`, `wie/inspectors/server.py`, `tests/test_inspector_server.py`

**Terminado cuando**
1. CUANDO se da cada fila de la tabla EL SISTEMA DEBE devolver ese riesgo.
2. CUANDO un servicio no está instalado EL SISTEMA DEBE no mencionarlo.
3. CUANDO no hay root EL SISTEMA DEBE dar los datos disponibles y un `info` que lo explique.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_inspector_server.py
```

### E3-T3 · Inspector de PHP
**Depende de:** E3-T1 · **Prioridad:** p0 · **Etiqueta:** `step-18-check-php`
**Ficheros:** `wie/inspectors/__init__.py`, `wie/inspectors/php.py`, `tests/test_inspector_php.py`

**Terminado cuando**
1. CUANDO el vhost incluye `common/wpfc-php84.conf` o `php8.4-fpm.sock` EL SISTEMA DEBE dar `8.4`.
2. CUANDO hoy es 2026-12-23 y la versión es 8.2 EL SISTEMA DEBE dar riesgo medio; el 2027-01-01, alto.
3. CUANDO endoflife.date no responde EL SISTEMA DEBE usar la tabla.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_inspector_php.py
```

### E3-T4 · Inspector de WordPress
**Depende de:** E3-T1 · **Prioridad:** p0 · **Etiqueta:** `step-19-check-wordpress`
**Ficheros:** `wie/inspectors/__init__.py`, `wie/inspectors/wordpress.py`, `tests/test_inspector_wordpress.py`

Todo menos las vulnerabilidades.

**Terminado cuando**
1. CUANDO `verify-checksums` imprime una frase en vez de JSON EL SISTEMA DEBE entender que no hay fallos.
2. CUANDO en uploads solo hay un `index.php` de 30 bytes EL SISTEMA DEBE no avisar.
3. CUANDO `blog_public` es 0 EL SISTEMA DEBE dar riesgo alto.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_inspector_wordpress.py
```

### E3-T5 · Vulnerabilidades
**Depende de:** E3-T4 · **Prioridad:** p0 · **Etiqueta:** `step-20-check-vulnerabilidades`
**Ficheros:** `wie/vulnerabilities.py`, `wie/inspectors/wordpress.py`, `tests/test_vulnerabilities.py`

**Terminado cuando**
1. CUANDO la versión es 5.3.1 y el máximo es `lt 5.3.2` EL SISTEMA DEBE marcarla; con 5.3.2, no.
2. CUANDO la API falla EL SISTEMA DEBE dar «desconocido», no «sin fallos».
3. CUANDO hay una respuesta guardada de hace menos de 24 horas EL SISTEMA DEBE no volver a pedirla.
4. CUANDO se hace la petición EL SISTEMA DEBE no incluir ni el sitio ni la versión.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_vulnerabilities.py
```

### E3-T6 · Inspectores de base de datos y cron
**Depende de:** E3-T1 · **Prioridad:** p1 · **Etiqueta:** `step-21-check-bd-cron`
**Ficheros:** `wie/inspectors/__init__.py`, `wie/inspectors/database.py`, `wie/inspectors/cron.py`, `tests/test_inspector_db_cron.py`

**Terminado cuando**
1. CUANDO cargan solos más de 800.000 bytes EL SISTEMA DEBE dar riesgo medio.
2. CUANDO un evento lleva 61 minutos de retraso EL SISTEMA DEBE avisar; con 59, no.
3. CUANDO no existe la tabla de Action Scheduler EL SISTEMA DEBE no fallar.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_inspector_db_cron.py
```

### E3-T7 · Inspector de errores
**Depende de:** E3-T1 · **Prioridad:** p1 · **Etiqueta:** `step-22-check-errores`
**Ficheros:** `wie/inspectors/__init__.py`, `wie/inspectors/errors.py`, `tests/test_inspector_errors.py`

**Terminado cuando**
1. CUANDO el mismo fallo aparece 40 veces EL SISTEMA DEBE dar una sola línea con «40 veces».
2. CUANDO la línea lleva una IP, un correo o una URL EL SISTEMA DEBE no mostrarlos ni incluirlos en el JSON.
3. CUANDO el fallo está en un plugin EL SISTEMA DEBE decir su carpeta.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_inspector_errors.py
```

### E3-T8 · Inspector de SSL, dominio y correo
**Depende de:** E3-T1, E1-T2 · **Prioridad:** p1 · **Etiqueta:** `step-23-check-ssl`
**Ficheros:** `wie/domain.py`, `wie/certificate.py`, `wie/inspectors/__init__.py`, `wie/inspectors/ssl_dns.py`, `tests/test_inspector_ssl.py`

**Terminado cuando**
1. CUANDO la extensión no tiene RDAP EL SISTEMA DEBE dar «desconocido» sin fallar.
2. CUANDO el dominio caduca en 29 días EL SISTEMA DEBE dar riesgo alto.
3. CUANDO hay MX y no hay SPF EL SISTEMA DEBE dar riesgo medio; si la consulta falló, «desconocido».

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_inspector_ssl.py
```

### E3-T9 · Inspector de salvas
**Depende de:** E3-T1 · **Prioridad:** p1 · **Etiqueta:** `step-24-check-salvas`
**Ficheros:** `wie/inspectors/__init__.py`, `wie/inspectors/backups.py`, `tests/test_inspector_backups.py`

**Terminado cuando**
1. CUANDO la última salva tiene 49 horas EL SISTEMA DEBE dar riesgo alto; con 47, no.
2. CUANDO no hay salvas de `wie` pero sí un plugin de copias activo EL SISTEMA DEBE dar riesgo bajo.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_inspector_backups.py
```

### E3-T10 · Todos los sitios y documentación
**Depende de:** E3-T2, E3-T3, E3-T5, E3-T6, E3-T7, E3-T8, E3-T9 · **Prioridad:** p1 · **Etiqueta:** `step-25-check-todos`
**Ficheros:** `wie/check.py`, `README.md`, `AGENTS.md`, `tests/test_check.py`

`--all`: `server` una vez; el resto, por sitio. Una línea: dominio, altos, medios y lo más grave. Un sitio que falla no detiene a los demás. Documenta `wie check` en el README.

**Terminado cuando**
1. CUANDO hay tres sitios y uno falla EL SISTEMA DEBE mostrar los tres y salir con código 2.
2. CUANDO se usa `--all --json` EL SISTEMA DEBE dar `{"command": "check", "sitios": [...]}`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_check.py
grep -q "wie check" README.md
```

## Fuera de alcance

Cambiar nada, repetirlo de forma programada, enviar avisos, analizar tráfico y medir el rendimiento de cada plugin.
