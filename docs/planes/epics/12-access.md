# 12 · Access, cron y mail

Tres comandos pequeños para tres problemas de cada semana: entrar en el sitio, tareas que no se ejecutan y correos que no llegan.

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

## `wie access`

| Comando | Qué hace |
|---|---|
| `wie access list` | Administradores: usuario y fecha de alta |
| `wie access add` | Crea uno, o cambia la clave si ya existe |
| `wie access remove --user X` | Lo quita y pasa su contenido a otro |

- `list`: `wpx user list --role=administrator --fields=ID,user_login,user_registered --format=json --skip-plugins --skip-themes`. Sin correos.
- `add`: `_pedir_admin()` y `_crear_admin(remoto, plan)` (`wie/importar.py:800` y `:1192`). `_crear_admin` solo usa `admin_login`, `admin_email` y `admin_password`: cámbiale la firma para que acepte cualquier objeto con esos tres campos. La clave entra por stdin (`--prompt=user_pass`), comprobado con WP-CLI 2.12.0 y 3.0.1.
- `remove`: `wpx user delete ID --reassign=OTRO --yes`. Antes: que no sea el único administrador; que exista el que hereda; cuántas entradas tiene (`wpx post list --author=ID --format=count --post_type=any`). Copia de `users`, `usermeta`, `posts`, `links` y `comments`. Cierra antes sus sesiones: `wpx user session destroy ID --all`.

No hay enlaces de acceso sin clave: serían una puerta abierta.

## `wie cron`

| Comando | Qué hace |
|---|---|
| `wie cron status` | Tareas atrasadas y quién las lanza |
| `wie cron run` | Ejecuta las atrasadas ahora |
| `wie cron system` | Las pasa al cron del sistema. `--off` lo deshace |

- `status`: `wpx cron event list --fields=hook,next_run_gmt,recurrence --format=json`, `DISABLE_WP_CRON` y, si existe `/etc/cron.d/wie-<dominio>`, que está. `wpx cron test` dice si WordPress puede llamarse a sí mismo; con error de conexión, el código es 1.
- Si `DISABLE_WP_CRON` es verdadero y no hay ninguna tarea del sistema que llame a `wp-cron.php` o a `wp cron`, hallazgo alto: no se ejecuta nada. Busca en `/etc/cron.d`, `/etc/crontab` y `crontab -l` del dueño.
- `run`: `wpx cron event run --due-now`, con plugins. Tarda: tiempo límite de 600 segundos. Puede enviar correos atrasados: dilo antes de preguntar.
- `system`, como root:

```
# Creado por wie. Para quitarlo: wie cron system ejemplo.com --off
*/5 * * * * www-data cd /var/www/ejemplo.com/htdocs && flock -n /tmp/wie-cron-ejemplo.com.lock /usr/local/bin/wp cron event run --due-now --quiet >/dev/null 2>&1
```

  - Fichero `/etc/cron.d/wie-<dominio con guiones en vez de puntos>`: `cron` **ignora los nombres con punto**. Permisos 644, de root, y acaba en salto de línea.
  - En `/etc/cron.d`, `%` es especial: rechaza rutas que lo lleven.
  - Primero el fichero; después, `wpx config set DISABLE_WP_CRON true --raw`. Al revés, el sitio se quedaría sin cron si algo falla.
  - `copia.fichero` de los dos. `--off`: primero `wpx config delete DISABLE_WP_CRON`, y luego borra el fichero.
  - Si `DISABLE_WP_CRON` ya existía, dilo y no lo quites con `--off`.

## `wie mail`

`wie mail test [servidor] [sitio] --to tu@correo`

1. Quién envía: plugin SMTP activo o PHP. Si es PHP, comprueba si existe el programa de `sendmail_path`: sin él no sale nada.
2. Envía, con plugins:

```php
<?php
$fallo = '';
add_action('wp_mail_failed', function ($e) use (&$fallo) { $fallo = $e->get_error_message(); });
$codigo = 'wie-' . wp_generate_password(6, false);
$ok = wp_mail($args[0], "Prueba de correo ($codigo)", "Si lees esto, tu sitio puede enviar correo.\n\n" . home_url());
echo 'WIE_JSON ' . wp_json_encode([
    'aceptado' => (bool) $ok, 'fallo' => $fallo, 'codigo' => $codigo,
    'remitente' => apply_filters('wp_mail_from', 'wordpress@' . wp_parse_url(home_url(), PHP_URL_HOST)),
]) . "\n";
```

3. DNS del dominio **del remitente**, con `wie/domain.py`: MX, SPF, DMARC, y DKIM en los nombres habituales (`default`, `google`, `selector1`, `selector2`, `k1`, `s1`, `s2`, `mail`). DKIM no encontrado es «desconocido»: puede usar otro nombre.
4. Puertos de salida del VPS: `timeout 5 bash -c ': </dev/tcp/smtp.gmail.com/587'` para 25, 465 y 587. Muchos proveedores bloquean el 25.

| Resultado | Qué dice |
|---|---|
| `aceptado` falso | «No se pudo enviar: motivo» y código 1 |
| `aceptado` y sin plugin SMTP | «PHP lo aceptó, pero sin SMTP suele acabar en spam. Instala un plugin SMTP» |
| `aceptado` con SMTP | «Enviado. Búscalo con el código wie-ab12cd, también en spam» |

**`wp_mail` verdadero no significa que haya llegado.** No lo digas nunca. El motivo del fallo puede llevar el usuario SMTP: pásalo por `limpio` y tapa los correos que no sean el de `--to`.

## Errores que no debes cometer

- Poner la clave de un usuario en la línea de comandos.
- Dejar el sitio sin ningún administrador.
- Guardar el destinatario de la prueba en `history.jsonl`.
- Crear el fichero de cron con un punto en el nombre.

## Tareas

### E12-T1 · Administradores
**Depende de:** E1-T8 · **Prioridad:** p1 · **Etiqueta:** `step-71-acceso`
**Ficheros:** `wie/access.py`, `wie/importar.py`, `wie/cli.py`, `tests/test_access.py`, `tests/test_importar.py`

**Terminado cuando**
1. CUANDO solo hay un administrador EL SISTEMA DEBE negarse a quitarlo.
2. CUANDO se crea uno EL SISTEMA DEBE enviar la clave solo por stdin.
3. CUANDO se listan EL SISTEMA DEBE no mostrar correos.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_access.py tests/test_importar.py
```

### E12-T2 · Tareas programadas
**Depende de:** E1-T8, E1-T5 · **Prioridad:** p1 · **Etiqueta:** `step-72-cron`
**Ficheros:** `wie/cron.py`, `wie/cli.py`, `tests/test_cron.py`

**Terminado cuando**
1. CUANDO el dominio es `ejemplo.com` EL SISTEMA DEBE crear `/etc/cron.d/wie-ejemplo-com`.
2. CUANDO falla la creación del fichero EL SISTEMA DEBE no tocar `DISABLE_WP_CRON`.
3. CUANDO `DISABLE_WP_CRON` está activo y nadie lanza el cron EL SISTEMA DEBE dar riesgo alto.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_cron.py
```

### E12-T3 · Prueba de correo y documentación
**Depende de:** E1-T4, E1-T5 · **Prioridad:** p1 · **Etiqueta:** `step-73-correo`
**Ficheros:** `wie/mail.py`, `wie/domain.py`, `wie/cli.py`, `README.md`, `tests/test_mail.py`

`wie mail test` envía un correo real: pide confirmación.

**Terminado cuando**
1. CUANDO `wp_mail` devuelve verdadero EL SISTEMA DEBE no afirmar que el correo llegó.
2. CUANDO no se encuentra DKIM EL SISTEMA DEBE dar «desconocido».
3. CUANDO el motivo lleva un correo distinto al de `--to` EL SISTEMA DEBE taparlo.
4. CUANDO se usa `--json` EL SISTEMA DEBE dar DNS y puertos sin enviar nada.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_mail.py
grep -q "wie access" README.md
grep -q "wie cron" README.md
grep -q "wie mail" README.md
```

## Fuera de alcance

Configurar SMTP, crear registros DNS de correo, otros roles que no sean administrador y quitar tareas de plugins.
