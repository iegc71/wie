# 01 · Base

Piezas que usan todos los comandos nuevos: abrir un sitio, guardar una copia, comprobar la web antes y después, y volver atrás. También pasa los comandos actuales a inglés.

## Decisiones

- **Comandos, opciones y ficheros nuevos en inglés. Mensajes, ayuda y código interno en español.** No hay opción de idioma.
- Las claves de `--json` no cambian de nombre, tampoco el valor de `"command"` de los comandos actuales.
- `wie-salva`, el programa que corre en el VPS, no cambia: ni su nombre, ni sus órdenes, ni sus rutas (`/etc/wie`, `wie-salva.timer`).
- El código que ya funciona no se mueve sin necesidad: los módulos nuevos lo importan de `wie/importar.py`.
- Multisitio: los comandos que escriben se niegan.

## Comandos en inglés

| Hoy | Nuevo |
|---|---|
| `wie exportar` | `wie export` |
| `wie importar` | `wie import` |
| `wie como-migrar` | `wie migration-guide` |
| `wie salva` | `wie backup` |
| `salva programar`, `ahora`, `lista`, `estado` | `backup schedule`, `now`, `list`, `status` |
| `salva probar`, `restaurar`, `recuperar`, `quitar` | `backup test`, `restore`, `recover`, `remove` |

| Opción hoy | Nueva |
|---|---|
| `--dominio` | `--domain` (y sigue `-d`) |
| `--sitio`, `--destino`, `--hora` | `--site`, `--dest`, `--time` |

Los nombres viejos siguen funcionando. Un comando se registra dos veces, el viejo oculto:

```python
@app.command("exportar", hidden=True)
@app.command("export")
def exportar_command(...):
```

Las opciones admiten varios nombres: `typer.Option(None, "-d", "--domain", "--dominio", ...)`. El grupo se añade dos veces: `app.add_typer(salva_app, name="backup")` y `app.add_typer(salva_app, name="salva", hidden=True)`.

## `wie/session.py`

```python
from wie.importar import _ImportarError as WieError   # una sola clase de error

@dataclass
class Sitio:
    remoto: _Remoto
    servidor: str
    dominio: str
    info: dict[str, str]        # de _INFO_SCRIPT: wp_version, home, home_dir, free_kb…
    permisos: dict[str, str]    # de _PERMISOS_SCRIPT: owner, me, sudo_root, wo, redis
    ip: str | None
    wordops: bool               # permisos["wo"] == "yes"
    root: bool                  # permisos["sudo_root"] == "yes": también lo es si se entra como root

@contextmanager
def abrir_sitio(servidor, sitio, identity, port, *, comando, as_json, escribe=False) -> Iterator[Sitio]
```

Pasos de `abrir_sitio`:

1. Si `servidor` no lleva `@` y es un dominio de `~/.wie/sites.json`, toma de ahí servidor, clave y puerto, y `sitio` pasa a ser ese dominio. Lo escrito con `-i` y `-p` manda sobre lo guardado.
2. Pregunta lo que falte, valida y conecta igual que `_sesion` (`wie/salva.py:133`): mismo `_SSH_TARGET_RE`, mismo cierre con `_close_control_master` en un `finally`.
3. `_localizar_sitio(remoto, sitio, as_json, exigir_escritura=escribe, verbo="Trabajar")`.
4. Multisitio: `wpx core is-installed --network --skip-plugins --skip-themes` sale con 0 si lo es. Con `escribe=True`, error: «wie no modifica instalaciones multisitio». Sin `escribe`, sigue y avisa.
5. Guarda el sitio en `sites.json`. Con `--json` también: no es un cambio en el servidor.
6. Los errores `WieError` salen como texto rojo o como `{"command", "error"}`, con código 1. `typer.Abort` es código 2.

`Sitio.php` envía el código por stdin:

```python
def php(self, codigo: str, *args: str, plugins: bool = False):
    opciones = "" if plugins else _WP_RAPIDO
    orden = f"wpx eval-file - {shlex.join(args)} {opciones}"
    r = self.remoto.run(orden, entrada=codigo.encode())
    for linea in reversed(r.stdout.splitlines()):   # los plugins pueden imprimir otras cosas
        if linea.startswith("WIE_JSON "):
            return json.loads(linea[9:])
    raise WieError(f"WordPress no respondió como se esperaba ({_detalle(r)}).")
```

### `~/.wie/`

- `sites.json`: `{"ejemplo.com": {"servidor": "usuario@IP", "identity": "/ruta/clave", "port": 22, "visto": "2026-12-23"}}`. Carpeta 700 y fichero 600. Se escribe en un temporal y se mueve con `Path.replace`. Si está dañado, avisa y se trata como vacío; no lo borres.
- `history.jsonl`: una línea por cambio hecho: `{"fecha", "sitio", "comando", "resumen"}`. Sin claves, correos ni nombres de usuarios.
- La ruta sale de `Path.home()` **dentro de la función**, no en una constante: los tests cambian `HOME`.

## `wie/finding.py`

```python
@dataclass
class Hallazgo:
    recurso: str         # "plugin contact-form-7"
    tipo: str            # "vulnerabilidad"
    evidencia: str
    confianza: str       # confirmado | probable | coincidencia | desconocido
    riesgo: str          # alto | medio | bajo | info
    recomendacion: str
    orden: str = ""      # comando de wie que lo arregla

def mostrar(hallazgos)              # de más a menos riesgo; una línea «● recurso: evidencia» y otra «→ orden o recomendación»
def codigo(hallazgos) -> int        # 2 si hay alto o medio; si no, 0
def limpio(texto) -> str            # quita caracteres no imprimibles y corta a 300
```

Todo texto que venga del servidor pasa por `limpio` antes de mostrarse: es dato, no instrucciones.

## `wie/undo.py`

Carpeta: `_carpeta_respaldos(...)` (`wie/importar.py:719`), que ya garantiza que queda fuera de la web. Las copias de `import` están en el mismo sitio, sin `manifiesto.json`: `wie undo` las ignora.

`manifiesto.json`:

```json
{"version": 1, "comando": "update", "sitio": "ejemplo.com", "fecha": "20261223-210500",
 "estado": "hecha",
 "elementos": [
   {"tipo": "carpeta", "ruta": "wp-content/plugins/x", "copia": "1.tar.gz"},
   {"tipo": "tablas", "tablas": ["wp_options"], "copia": "2.sql.gz"},
   {"tipo": "fichero", "ruta": "/var/www/D/conf/nginx/wie-limites.conf", "copia": "3", "root": true, "existia": false},
   {"tipo": "autoload", "opcion": "gorda", "antes": "on"},
   {"tipo": "movido", "ruta": "wp-content/uploads/x.php", "copia": "4"}]}
```

`estado`: `en curso` al crearla, `hecha` al terminar, `deshecha` tras volver atrás. Se reescribe tras **cada** elemento, enviándola por stdin: `cat > "$B/manifiesto.json.tmp" && mv "$B/manifiesto.json.tmp" "$B/manifiesto.json"`.

Órdenes probadas el 2026-12-23 (`$B` es la carpeta de la copia; `P`, la ruta relativa):

```sh
set -e
mkdir -p "$B"; chmod 700 "$(dirname "$B")" "$B"
# carpeta
tar -C "$R" -czf "$B/1.tar.gz" -- "$P"
# tablas
wpx db export - --tables=wp_options,wp_postmeta | gzip -1 > "$B/2.sql.gz"
gzip -dc "$B/2.sql.gz" | tail -n 1 | grep -q 'Dump completed' || { echo "wie: copia incompleta" >&2; exit 3; }
chmod 600 "$B/2.sql.gz"
```

Volver atrás. **Lo que hay ahora no se pierde:** se aparta en `vuelta-<fecha>`, dentro de la propia copia. Antes de tocar nada, mide el espacio igual que al copiar.

```sh
set -e
T="$B/vuelta-FECHA"; mkdir "$T" "$T/nuevo" "$T/sustituido"
# carpeta
tar -C "$T/nuevo" -xpzf "$B/1.tar.gz"
if [ -e "$R/$P" ]; then mkdir -p "$T/sustituido/$(dirname "$P")"; mv "$R/$P" "$T/sustituido/$P"; fi
mkdir -p "$R/$(dirname "$P")"; mv "$T/nuevo/$P" "$R/$P"
# tablas: primero se guarda cómo están ahora; si falla, no se importa nada
wpx db export - --tables=wp_options,wp_postmeta --skip-plugins --skip-themes | gzip -1 > "$T/2.sql.gz"
gzip -dc "$T/2.sql.gz" | tail -n 1 | grep -q 'Dump completed' || { echo "wie: no pude guardar las tablas actuales" >&2; exit 3; }
chmod 600 "$T/2.sql.gz"; gzip -t "$B/2.sql.gz"
gzip -dc "$B/2.sql.gz" | wpx db import - --skip-plugins --skip-themes
```

| Tipo | Guardar | Volver atrás |
|---|---|---|
| `fichero` | Si existe, `cp -p "$F" "$B/3"`; si no, solo `existia: false` | Si existe, `cp -p "$F" "$T/sustituido/3"`; después, si `existia`, `cp -p "$B/3" "$F"`, y si no, `rm "$F"` |
| `movido` | `mv "$R/$P" "$B/4"` y `chmod 600 "$B/4"` | Si `"$R/$P"` existe, apártalo; después `mv "$B/4" "$R/$P"` y `chmod 644` |
| `autoload` | Nada en disco: el valor va en el manifiesto | El PHP de abajo. `wpx option set-autoload` no sirve: solo acepta `on`, `off`, `yes` y `no`, y el valor puede ser `auto` o `auto-on` |

```php
<?php
// $args[0] = JSON {"opcion": "valor de autoload anterior"}, en base64.
global $wpdb;
$mal = [];
foreach (json_decode(base64_decode($args[0]), true) as $opcion => $antes) {
    if (!in_array($antes, ['yes', 'no', 'on', 'off', 'auto', 'auto-on', 'auto-off'], true)) { $mal[] = $opcion; continue; }
    $r = $wpdb->update($wpdb->options, ['autoload' => $antes], ['option_name' => $opcion]);
    if ($r === false) { $mal[] = $opcion; }
    wp_cache_delete($opcion, 'options');
}
wp_cache_delete('alloptions', 'options');
wp_cache_delete('notoptions', 'options');
echo 'WIE_JSON ' . wp_json_encode(['fallos' => $mal]) . "\n";
```

- `fichero` con `root: true` va por `como_root`, que no define `$B`: antepón `B=…`, `T=…` y `F=…` con `shlex.quote`. Si `F` está en una carpeta `nginx`, termina con `nginx -t && systemctl reload nginx`; si `nginx -t` falla, repón lo apartado.
- Con `remoto.modo == "root"`, tras extraer: `chown -R "$OWNER:$GROUP"`.
- Los elementos se restauran del último al primero. Si uno falla, para, no marques `deshecha` y muestra la carpeta `vuelta-<fecha>`.
- **Espacio:** `Copia.crear` no toca el servidor. Cada método mide lo suyo antes de escribir (`du -sk`; tablas, `data_length` de `information_schema`) y exige 1,5 veces ese espacio libre. El primero que cabe crea la carpeta y el manifiesto.
- **`tablas(None)`** guarda las tablas **con el prefijo del sitio**, no la base entera: puede estar compartida con otro sitio. La lista sale de `wpx db tables --all-tables-with-prefix --format=csv --skip-plugins --skip-themes`, la misma que usa `search-replace`.

`wie undo [servidor] [sitio]`: tabla numerada (fecha, comando, qué guarda, tamaño, estado) → número → aviso → `[s/n]` → restaura → `vaciar(s, poner_prefijo=<si había tablas>)` y `tomar`. Si guarda tablas, el aviso dice: «Se perderá lo que se haya escrito en esas tablas desde el 23-12 a las 21:05: pedidos, comentarios y ajustes. Queda guardado en `<vuelta>`, pero `wie` no lo repone solo». `--delete` borra la copia elegida, tras confirmar. `--json` solo lista.

## `wie/snapshot.py`

```python
@dataclass
class Pagina: url: str; codigo: str; bytes: int; noindex: bool; error: str
@dataclass
class Foto: paginas: list[Pagina]; carga: str      # carga: '' o el motivo del fallo

def direcciones(s) -> list[str]
def tomar(s, urls=None) -> Foto
def comparar(antes, despues) -> list[str]
```

`direcciones`: `home`; `<home>/wp-login.php`; `<home>/index.php?rest_route=/`; tres páginas publicadas (`wpx post list --post_type=page,post --post_status=publish --posts_per_page=3 --field=url`); y, si existe la función `wc_get_page_permalink`, `cart` y `checkout`. A cada una se le añade `wie=<azar>` (con `?` o `&`) para no ver la copia en caché. La foto de después usa las mismas páginas.

Script probado. Las URL entran por stdin, una por línea:

```sh
command -v curl >/dev/null 2>&1 || { printf 'WIE\tcurl\tno\n'; exit 0; }
while IFS= read -r U; do
  [ -n "$U" ] || continue
  H=${U#*://}; H=${H%%/*}; PU=443; case $U in http://*) PU=80;; esac
  case $H in *:*) PU=${H##*:}; H=${H%%:*};; esac
  O=$(curl -ksS --max-time 30 --resolve "$H:$PU:127.0.0.1" -A 'Mozilla/5.0 (wie)' -w '\n%{http_code}' -- "$U" 2>/dev/null </dev/null)
  C=$(printf %s "$O" | tail -n 1)
  if [ "$C" = 000 ]; then
    O=$(curl -ksS --max-time 30 -A 'Mozilla/5.0 (wie)' -w '\n%{http_code}' -- "$U" 2>/dev/null </dev/null)
    C=$(printf %s "$O" | tail -n 1)
  fi
  N=$(printf %s "$O" | wc -c | tr -d ' ')
  F=$(printf %s "$O" | grep -aoE -m1 'Error establishing a database connection|Error al establecer una conexi|There has been a critical error|Ha habido un error cr|Fatal error|Parse error|Briefly unavailable|Brevemente no disponible' | head -n 1)
  I=no; printf %s "$O" | grep -aqiE '<meta[^>]+name=.robots.[^>]+noindex' && I=yes
  printf 'WIE\turl\t%s\t%s\t%s\t%s\t%s\n' "${C:-000}" "$N" "$I" "$F" "$U"
done
```

`carga`: `wpx eval 'echo "WIE_CARGA_OK";'` **sin** `--skip-plugins`. Si la salida no lo contiene, el motivo es `_detalle(r)`.

`comparar` devuelve una frase por cada empeoramiento, y solo por estos:

| Antes | Después | Frase |
|---|---|---|
| `carga` vacía | con motivo | «WordPress ya no carga: …» |
| código 2xx o 3xx | 4xx, 5xx o 000 | «/tienda responde 500 (antes 200)» |
| sin texto de error | con él | «/ muestra "Fatal error"» |
| más de 1.000 bytes | menos del 20 % | «/ ha quedado casi vacía» |

Lo que ya estaba mal antes no cuenta. Sin `curl`, solo se compara `carga`, y se avisa.

## Extracciones en `wie/importar.py` (sin cambiar el comportamiento)

| Qué | De dónde |
|---|---|
| `_localizar_sitio(remoto, dominio, as_json, exigir_escritura=True, verbo="Importar") -> tuple[str, dict, dict] \| None`: buscar, elegir, dominio, permisos, modo e información. Devuelve `(dominio, permisos, info)` | `_preparar_plan`, de «Buscando WordPress» a la lectura de `_INFO_SCRIPT` y sus comprobaciones |
| `_reemplazar_url(remoto, pares, *, ensayo=False) -> int` | el bucle de `_pares_url` en `_aplicar`. Con `ensayo=True` solo suma lo que da `--dry-run` y no cambia nada |
| `_vaciar_objetos(remoto, dominio, poner_prefijo=False) -> str` | nuevo; está abajo. Nadie lo usa hasta E1-T8 |
| `_Remoto.como_root(script, *, entrada=None, timeout=None)`: si `modo == "root"`, directo; si no, `sudo -n sh -c <script>`. Usa `self.run(..., como_dueno=False, sitio=False)` | nuevo |
| `wie/domain.py`: `_CLOUDFLARE_V4`, `_resolver_https`, `_resolver`, `_es_cloudflare`, `_evaluar_dns`, `_explicar_dns` | se mueven; `importar.py` los importa |

Con `exigir_escritura=False` no se exige `tar`, ni poder escribir en la raíz o en `wp-config.php`. El texto «¿Importar en …?» de `_elegir_sitio` usa `verbo`.

### `_vaciar_objetos`

`wp cache flush` puede vaciar el Redis de **todos** los sitios. Este script solo vacía cuando es seguro. Va precedido de `D=<dominio>` y `PONER=yes` o `no`. Probado con WP-CLI 2.12.0 y 3.0.1 y un `object-cache.php` simulado; la búsqueda por `WP_CONTENT_DIR` y el `trim` se añadieron después y solo se han probado con un `wp` de mentira:

El drop-in se busca en `WP_CONTENT_DIR`, que puede no ser `$R/wp-content`: si no se sabe cuál es y ahí no hay ninguno, no se vacía. El prefijo se mira con `trim`, como hace Redis Object Cache.

```sh
export WP_REDIS_SELECTIVE_FLUSH=1
C=$(wpx eval 'echo "\nWIE_C=", WP_CONTENT_DIR, "\n";' --skip-plugins --skip-themes 2>/dev/null | sed -n 's/^WIE_C=//p' | tail -n 1)
F="${C:-$R/wp-content}/object-cache.php"
if [ ! -f "$F" ]; then
  if [ -n "$C" ]; then wpx cache flush --skip-plugins --skip-themes >/dev/null 2>&1; E=sin_persistente
  else E=fallo; fi
elif ! grep -q 'Redis Object Cache' "$F"; then
  E=ajena
else
  P=$(wpx eval '$p = defined("WP_REDIS_PREFIX") && trim((string) WP_REDIS_PREFIX) !== ""; $s = defined("WP_REDIS_SELECTIVE_FLUSH") && WP_REDIS_SELECTIVE_FLUSH; echo "WIE_P=", $p ? ($s ? "si" : "total") : "no", "\n";' --skip-plugins --skip-themes 2>/dev/null | grep '^WIE_P=')
  case "$P" in
    WIE_P=si) wpx cache flush --skip-plugins --skip-themes >/dev/null 2>&1 && E=vaciada || E=fallo;;
    WIE_P=no) E=sin_prefijo
      if [ "$PONER" = yes ]; then wpx config set WP_REDIS_PREFIX "$D:" --type=constant --skip-plugins --skip-themes >/dev/null 2>&1 && E=prefijo_nuevo || E=fallo; fi;;
    *) E=fallo;;
  esac
fi
printf 'WIE\tobjetos\t%s\n' "$E"
```

| Devuelve | Significa | Qué se dice |
|---|---|---|
| `sin_persistente`, `vaciada` | Hecho | Nada |
| `prefijo_nuevo` | Se añadió `WP_REDIS_PREFIX`: el sitio estrena claves y lo viejo ya no se lee | «Redis: añadido el prefijo ejemplo.com:» |
| `sin_prefijo` | No se vació | «Redis no tiene prefijo: `wie cache redis-enable`» |
| `ajena` | La caché de objetos es de otro plugin. No se vació | «Vacíala desde ese plugin» |
| `fallo` | No se sabe | «No pude vaciar la caché de objetos» |

`poner_prefijo=True` solo cuando se han cambiado tablas por debajo de WordPress (`undo`, `db replace`, `import` y `backup restore`): si no, seguiría sirviendo datos viejos. Dilo en el resumen, antes de preguntar. Nunca muestres el prefijo que ya había: puede salir de una clave secreta.

## Errores que no debes cometer

- Hacer una segunda clase de error o copiar `_Remoto`: se importan.
- Leer JSON de toda la salida de WP-CLI: los plugins imprimen avisos. Busca la línea `WIE_JSON `.
- Meter rutas, dominios u opciones en un script sin `shlex.quote`.
- Dar por buena una copia sin comprobar `Dump completed`.
- Borrar lo sustituido al deshacer, o importar tablas sin guardar antes las actuales.
- Ejecutar `wpx cache flush` fuera de `_vaciar_objetos`.
- Llamar a `ssh` sin `stdin`: se traga las respuestas del usuario. `_Remoto.run` ya lo evita.

## Tareas

### E1-T1 · Pasar export, import y migration-guide a inglés
**Depende de:** nada · **Prioridad:** p0 · **Etiqueta:** `step-01-comandos-en-ingles`
**Ficheros:** `wie/cli.py`, `wie/importar.py`, `README.md`, `tests/test_cli.py`, `tests/test_importar.py`

Aplica las dos tablas de «Comandos en inglés» a estos tres comandos. Cambia `COMMANDS`, los ejemplos, los mensajes que los mencionan (`grep -n "wie importar\|wie exportar\|como-migrar" wie/*.py`) y el README. No toques los valores de `"command"` en JSON.

Los tests que hay **siguen llamando a los comandos con su nombre viejo**. Solo cambia el texto esperado donde exigen el nombre viejo en la ayuda o en un mensaje: `tests/test_cli.py:45`, `:46`, `:831-833` y `:842`, y `tests/test_importar.py:350`.

**Terminado cuando**
1. CUANDO se ejecuta `wie --help` EL SISTEMA DEBE mostrar `export`, `import` y `migration-guide`, y no mostrar `exportar`, `importar` ni `como-migrar`.
2. CUANDO se ejecuta un comando con su nombre viejo EL SISTEMA DEBE comportarse igual que con el nuevo.
3. CUANDO se usa `--dominio` o `--destino` EL SISTEMA DEBE aceptarlas igual que `--domain` y `--dest`.
4. CUANDO se ejecutan los tests anteriores EL SISTEMA DEBE pasarlos sin cambiar los comandos que lanzan.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_cli.py tests/test_importar.py
uv run --no-project pytest -q
```

### E1-T10 · Pasar salva a backup
**Depende de:** E1-T1 · **Prioridad:** p0 · **Etiqueta:** `step-02-backup-en-ingles`
**Ficheros:** `wie/cli.py`, `wie/salva.py`, `README.md`, `tests/test_salva.py`

Lo mismo con `wie salva`, sus ocho órdenes y las opciones `--sitio` y `--hora`. Mensajes: `grep -n "wie salva" wie/cli.py wie/salva.py`. No toques `wie/servidor/wie_salva.py`. En los tests solo cambia la ayuda esperada, en `tests/test_salva.py:220-223`.

**Terminado cuando**
1. CUANDO se ejecuta `wie --help` EL SISTEMA DEBE mostrar `backup` como comando y no `salva`.
2. CUANDO se ejecuta `wie backup --help` EL SISTEMA DEBE mostrar las ocho órdenes en inglés y ninguna en español.
3. CUANDO se ejecuta `wie salva programar` EL SISTEMA DEBE comportarse igual que `wie backup schedule`.
4. CUANDO se usa `--sitio` u `--hora` EL SISTEMA DEBE aceptarlas igual que `--site` y `--time`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_salva.py tests/test_cli.py
uv run --no-project pytest -q
```

### E1-T2 · Extraer las piezas comunes de importar
**Depende de:** nada · **Prioridad:** p0 · **Etiqueta:** `step-03-extraer-piezas`
**Ficheros:** `wie/importar.py`, `wie/domain.py`, `tests/falsos.py`, `tests/test_importar.py`, `tests/test_domain.py`

Haz las extracciones de la tabla y añade `_vaciar_objetos`. Mueve `_RemotoFalso` y `_respuestas` de `tests/test_importar.py` a `tests/falsos.py` como `RemotoFalso` y `respuestas`, y añade a `RemotoFalso` un `como_root` que registre el script sin envolver.

**Cuidado con los tests que simulan:** `im._resolver` e `im._preguntar` dejan de tener efecto sobre lo que se mueve a `wie/domain.py`. Donde se prueben `_evaluar_dns` o `_explicar_dns`, sustituye `wie.domain._resolver`; y `respuestas` debe cambiar `_preguntar` en los **dos** módulos con la misma cola. Si no, los tests consultan el DNS real o se quedan esperando una respuesta.

**Terminado cuando**
1. CUANDO se ejecutan los tests de antes EL SISTEMA DEBE pasarlos cambiando solo los nombres movidos.
2. CUANDO `modo` es `sudo` EL SISTEMA DEBE ejecutar `como_root` con `sudo -n sh -c`.
3. CUANDO se llama a `_localizar_sitio` con `exigir_escritura=False` sobre un sitio sin permiso de escritura EL SISTEMA DEBE devolver los datos sin error.
4. CUANDO se llama a `_reemplazar_url` con `ensayo=True` EL SISTEMA DEBE enviar solo órdenes con `--dry-run`.
5. CUANDO se ejecutan los tests de DNS sin red EL SISTEMA DEBE pasarlos.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_importar.py tests/test_domain.py
uv run --no-project pytest -q
```

### E1-T3 · Abrir un sitio con una sola función
**Depende de:** E1-T2 · **Prioridad:** p0 · **Etiqueta:** `step-04-abrir-sitio`
**Ficheros:** `wie/session.py`, `tests/falsos.py`, `tests/test_session.py`

Escribe `Sitio`, `abrir_sitio`, `emitir` y los argumentos comunes, reutilizando los `typer.Option` de `wie/salva.py:365`. Deja `sites.json` y `anotar` para E1-T4. Añade `sitio_falso(reglas)` a `tests/falsos.py`: un `Sitio` con `RemotoFalso`, raíz `/var/www/ejemplo.com/htdocs` y modo `sudo`.

**Terminado cuando**
1. CUANDO el sitio es multisitio y `escribe=True` EL SISTEMA DEBE salir con código 1 sin ejecutar nada más.
2. CUANDO hay un `WieError` y `as_json` EL SISTEMA DEBE imprimir un JSON con `command` y `error`, y salir con código 1.
3. CUANDO la salida de WP-CLI trae avisos antes de `WIE_JSON` EL SISTEMA DEBE devolver el JSON correcto desde `Sitio.php`.
4. CUANDO falla el bloque `with` EL SISTEMA DEBE cerrar la conexión SSH.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_session.py
```

### E1-T4 · Recordar sitios y apuntar cambios
**Depende de:** E1-T3 · **Prioridad:** p1 · **Etiqueta:** `step-05-recordar-sitios`
**Ficheros:** `wie/session.py`, `wie/sites.py`, `wie/cli.py`, `tests/test_sites.py`

`sites.json`, `history.jsonl`, `anotar`, y los comandos `wie sites list` y `wie sites forget <dominio>`. Registra el módulo al final de `wie/cli.py` y en `COMMANDS`.

**Terminado cuando**
1. CUANDO el primer argumento es un dominio guardado EL SISTEMA DEBE usar su servidor, clave y puerto.
2. CUANDO se escribe `-i` o `-p` EL SISTEMA DEBE preferirlos a lo guardado.
3. CUANDO `sites.json` está dañado EL SISTEMA DEBE avisar y seguir, sin borrarlo.
4. CUANDO se crea `sites.json` en macOS o Linux EL SISTEMA DEBE dejarlo con permisos 600.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_sites.py tests/test_session.py
```

### E1-T5 · Modelo de hallazgo
**Depende de:** nada · **Prioridad:** p0 · **Etiqueta:** `step-06-hallazgo`
**Ficheros:** `wie/finding.py`, `tests/test_finding.py`

**Terminado cuando**
1. CUANDO hay un hallazgo de riesgo alto o medio EL SISTEMA DEBE devolver 2 en `codigo`; en otro caso, 0.
2. CUANDO `riesgo` o `confianza` no son valores válidos EL SISTEMA DEBE lanzar `ValueError`.
3. CUANDO la evidencia lleva secuencias de escape del terminal EL SISTEMA DEBE mostrarla sin ellas.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_finding.py
```

### E1-T6 · Guardar y restaurar una copia
**Depende de:** E1-T3 · **Prioridad:** p0 · **Etiqueta:** `step-07-copia`
**Ficheros:** `wie/undo.py`, `tests/test_undo.py`

La clase `Copia`, con `crear`, `carpeta`, `tablas`, `fichero`, `autoload`, `mover`, `terminar`, `restaurar`, `listar(s)` y `borrar`. Sin comando todavía.

**Terminado cuando**
1. CUANDO no hay 1,5 veces el espacio que pide un elemento EL SISTEMA DEBE lanzar `WieError` sin escribir ese elemento.
2. CUANDO el volcado no termina en `Dump completed` EL SISTEMA DEBE lanzar `WieError`.
3. CUANDO se restaura EL SISTEMA DEBE recorrer los elementos del último al primero y marcar `deshecha`.
4. CUANDO se restaura una carpeta EL SISTEMA DEBE apartar la actual en `sustituido/`, sin borrarla.
5. CUANDO se restauran tablas y falla el volcado de las actuales EL SISTEMA DEBE no importar nada.
6. CUANDO se llama a `tablas(None)` EL SISTEMA DEBE pasar en `--tables` solo las que tienen el prefijo del sitio.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_undo.py
```

### E1-T7 · Foto de la web antes y después
**Depende de:** E1-T3 · **Prioridad:** p0 · **Etiqueta:** `step-08-foto`
**Ficheros:** `wie/snapshot.py`, `wie/importar.py`, `tests/test_snapshot.py`

Además, añade a `_FALLOS_WEB` de `wie/importar.py` `"Ha habido un error crítico".encode()`, como ya hace `wie_salva.py`.

**Terminado cuando**
1. CUANDO se da cada caso de la tabla de `comparar` EL SISTEMA DEBE devolver su frase.
2. CUANDO una página ya fallaba antes EL SISTEMA DEBE no contarla.
3. CUANDO el servidor no tiene `curl` EL SISTEMA DEBE comparar solo `carga`.
4. CUANDO una URL ya lleva `?` EL SISTEMA DEBE añadir el parámetro con `&`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_snapshot.py tests/test_importar.py
```

### E1-T8 · Comando `wie undo`
**Depende de:** E1-T4, E1-T6, E1-T7 · **Prioridad:** p0 · **Etiqueta:** `step-09-comando-undo`
**Ficheros:** `wie/undo.py`, `wie/cli.py`, `tests/test_undo.py`

`vaciar` llega en la guía 02: mientras no exista, tras restaurar llama a `_vaciar_objetos(s.remoto, s.dominio, poner_prefijo=<si había tablas>)`.

**Terminado cuando**
1. CUANDO la copia guarda tablas EL SISTEMA DEBE avisar de lo que se perderá, con la fecha, antes de preguntar.
2. CUANDO se responde `n` o se usa `--json` EL SISTEMA DEBE no ejecutar ninguna orden que escriba.
3. CUANDO no hay copias con manifiesto EL SISTEMA DEBE decirlo y salir con código 2.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_undo.py
```

### E1-T9 · Probar la base contra un WordPress real en CI
**Depende de:** E1-T10, E1-T8 · **Prioridad:** p0 · **Etiqueta:** `step-10-base-en-ci`
**Ficheros:** `tests/e2e/linux.sh`, `.github/workflows/tests.yml`, `wie/cli.py`, `tests/test_cli.py`

1. `WPCLI_VERSION=${WPCLI_VERSION:-3.0.1}` en `linux.sh`, y el trabajo `linux-real` con una matriz de `2.12.0` y `3.0.1`.
2. Un paso que use `python` del entorno de `wie` para crear una `Copia` de un plugin y `wp_options`, los cambie, ejecute `wie undo` y compruebe que vuelven.
   Ese paso solo corre en GitHub y aquí no se hace push: no puedes comprobarlo. Dilo al terminar y pide al usuario que suba la rama y mire el trabajo `linux-real`.
3. Corrige en `MIGRAR_PASOS`, `MIGRAR_AVISOS` y `next_command` los textos que hablan de `--into`, `--apply` y «pendiente de crear»: el comando real es `wie import <zip> <servidor> -d <dominio>`.

**Terminado cuando**
1. CUANDO se ejecuta `wie migration-guide` EL SISTEMA DEBE no mencionar `--into` ni `--apply`.
2. CUANDO se lee el fichero de CI EL SISTEMA DEBE tener las dos versiones de WP-CLI en la matriz.

**Comprobar**
```bash
bash -n tests/e2e/linux.sh
grep -q "2.12.0" .github/workflows/tests.yml
grep -q "3.0.1" .github/workflows/tests.yml
uv run --no-project pytest -q
```

## Fuera de alcance

Editar `sites.json` desde `wie`, traducir los mensajes, borrar copias viejas de forma automática y renombrar `importar.py` o `salva.py`.
