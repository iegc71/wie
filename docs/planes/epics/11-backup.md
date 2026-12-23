# 11 · Backup fuera del VPS

Hoy las salvas están dentro del VPS: si lo pierdes, las pierdes. Esta guía añade descargar una salva, replicarlas en un almacenamiento externo y avisar si un día fallan.

Amplía `wie/salva.py` (tu equipo) y `wie/servidor/wie_salva.py` (el programa que corre como root en el VPS).

## Lo que ya existe

- `wie/servidor/wie_salva.py`: solo biblioteca estándar, Python 3.10. Se instala en `/usr/local/sbin/wie-salva`. Cada orden imprime **un JSON en stdout** y el progreso en stderr. Funciones: `restic(repo, *args)`, `restic_ok(repo, accion, *args)`, `repo_de`, `salvas_de`, `buscar_salva`, `manifiesto_de`, `sobran`, `rotar`, `programada`, `configurar`, `leer_config`, `escribir_json`, `anotar`, `estado_general`, `motivo`, `log`, `Fallo`, `Bloqueo`.
- `wie/salva.py`: `_sesion` (conecta y convierte errores), `_Vps.programa(*args, entrada=…)`, `_Vps.ssh`, `_elegir_numero`, `_guardar_en_llavero`, `_leer_del_llavero`, `_json`. Las opciones comunes son `_SERVIDOR`, `_SITIO`, `_IDENTIDAD`, `_PUERTO` y `_JSON`.
- `/etc/wie/salvas.json` (configuración) y `/etc/wie/salvas.key` (clave de cifrado), solo de root.
- Tests en `tests/test_salva.py`, con `_SshFalso`.

## Comandos

| Comando | Qué hace |
|---|---|
| `wie backup download [servidor] [sitio] --to ~/Downloads` | Baja una salva como zip de `wie import` |
| `wie backup replicate [servidor]` | Configura la réplica externa |
| `wie backup replicate --off` | La quita; no borra lo replicado |
| `wie backup replicate --ping-url URL` | Llama a esa dirección cuando la salva sale bien |

```
$ wie backup replicate mi-vps
Dirección S3 (p. ej. s3:https://s3.us-west-004.backblazeb2.com/mi-bucket/wie): …
Key ID: …
Application key: (no se ve)
✓ Acceso correcto
Se copiarán 3 sitios cada noche, tras la salva. La primera vez sube todo: 14,2 GB.
¿Configurar? [s/n] s
```

## Hechos comprobados (2026-12-23)

Probado en local con un repositorio de restic de prueba:

- `restic dump ID:<raíz> /wp-content` escribe un tar con rutas `wp-content/…`, como el de `wie export`.
- `restic dump ID <ruta de wp-config.php>` y `restic dump ID <ruta de database.sql>` escriben el fichero.
- `restic -r NUEVO init --from-repo VIEJO --copy-chunker-params`, una sola vez, y `restic -r NUEVO copy --from-repo VIEJO` copia lo que falta. Repetirlo no duplica. Se conservan la **fecha** y las **etiquetas**; cambia el id.
- Las claves del repositorio de origen van en `RESTIC_FROM_PASSWORD_FILE`.
- `restic cat config` en un repositorio que no existe sale con código 10.

De la documentación de restic 0.20: para Backblaze B2 recomiendan la API compatible con S3 (`s3:https://…`), no `b2:`. Variables `AWS_ACCESS_KEY_ID` y `AWS_SECRET_ACCESS_KEY`. En el bucket de B2 hay que activar «Keep only the last version of the file»; si no, lo borrado sigue ocupando.

**Sin verificar:** no se ha probado contra un B2 real.

## Descargar

Orden nueva del programa: `volcar --sitio D --salva ID --pieza contenido|bd|config`. Es la única que **no** imprime JSON: escribe los datos en stdout, y los errores en stderr con código 1.

| Pieza | Sale de | Formato |
|---|---|---|
| `contenido` | `restic dump ID:<manifiesto.raiz> /wp-content` | tar pasado por `gzip -1` |
| `bd` | `restic dump ID <manifiesto.bd>` | pasado por `gzip -1` |
| `config` | `restic dump ID <manifiesto.config>` | tal cual |

- En el programa: `Popen` de restic con su stdout en el stdin de `gzip -1`, y el de gzip en `sys.stdout.buffer`. Comprueba **los dos** códigos de salida.
- `main` imprime siempre un JSON al final: sal antes para esta orden.
- Usa `--no-lock`, para no chocar con la salva nocturna, y no toma `Bloqueo`.
- `manifiesto.raiz` puede llevar `:`: no pasa en rutas de WordPress; si pasa, error.

En tu equipo: `wp-content.tar.gz`, `respaldo.sql.gz` y `wp-config.php` dentro de `<sitio>-<fecha>.zip`, sin recomprimir (`ZIP_STORED`), igual que `wie export` (`_stream_wp_content_targz_to_zip`, `_add_to_site_zip`). Se escribe en `<nombre>.zip.parcial` y se renombra al terminar; si falla o se cancela, se borra. Después, `_verificar_respaldo(zip)`: si no pasa, se dice y se sale con 1.

Permisos 600. Aviso: lleva contraseñas y datos personales.

## Réplica

`/etc/wie/replica.json`, permisos 600, **aparte** de `salvas.json` para que ningún JSON de estado la incluya:

```json
{"url": "s3:https://s3.us-west-004.backblazeb2.com/mi-bucket/wie", "id": "…", "clave": "…"}
```

Repositorio de cada sitio: `<url>/<sitio>`. Misma clave de cifrado (`salvas.key`).

```python
def leer_replica() -> dict | None
def restic_replica(config, nombre, *args)   # RESTIC_REPOSITORY=<url>/<nombre>, AWS_*, RESTIC_FROM_*
def replicar(config, nombre) -> dict:
    # 1. cat config: 0 existe; 10 → init --copy-chunker-params; otro código → Fallo
    # 2. copy --from-repo <local> --tag salva
    # 3. forget --prune de sobran(salvas remotas, ahora), solo si 2 fue bien
    # 4. anotar(nombre, replica_ok=…, replica_error="")
```

- `configurar-replica` recibe la configuración por stdin, prueba el acceso (`cat config` en `<url>/<primer sitio>`: vale 0 o 10) y solo entonces la guarda.
- La URL debe cumplir `^s3:https://[A-Za-z0-9.-]+(:\d+)?/[A-Za-z0-9._/-]+$`.
- `programada` llama a `replicar` por cada sitio **después** de salvarlos todos. Un fallo de réplica se anota y no estropea la salva local; el servicio acaba con código 1.
- `sobran` y `salvas_de` ya trabajan con listas: haz que `salvas_de` acepte la función que ejecuta restic.
- `estado`: añade `replica: {"activa", "ultima", "error"}` por sitio. Nunca `id` ni `clave`.
- Verificación semanal: `check` sin `--read-data` en la réplica; leer datos cuesta dinero.
- `--off` borra `replica.json`.

Recomienda al usuario una clave limitada a ese bucket. Quien entre como root en el VPS podría borrar la réplica: para evitarlo, Object Lock o versiones en el bucket. Dilo en el README.

## Aviso si falla

`ping_url` en `salvas.json`. Si **todo** fue bien, `programada` hace un `GET` con 10 segundos de límite; si algo falló, llama a `<url>/fail`. Un fallo del aviso no afecta a la salva. Servicios que funcionan así: Healthchecks.io y compatibles. Solo `https://`; no se envía ningún dato del sitio.

## Recuperar en un VPS nuevo

Sección del README, con estos pasos:

1. VPS nuevo con un WordPress limpio (`sudo wo site create ejemplo.com --wp`).
2. La clave de las salvas está en el llavero de tu equipo, o donde la guardaste.
3. En tu equipo, con restic instalado: `restic -r s3:…/ejemplo.com snapshots`.
4. `wie backup download --from-replica s3:… --site ejemplo.com` baja el zip sin pasar por el VPS perdido. Necesita `restic` en tu equipo; si no está, dice cómo instalarlo.
5. `wie import ejemplo.com-<fecha>.zip usuario@IP-nueva -d ejemplo.com`.

## Errores que no debes cometer

- Poner las claves en argumentos: se ven en la lista de procesos. Van por stdin y por el entorno del proceso.
- Imprimir algo en stdout en la orden `volcar`: rompe el tar.
- Rotar la réplica si la copia falló.
- Usar `print` del JSON de configuración para depurar.
- Subir la versión de restic: su suma SHA-256 está fijada en el programa.

## Tareas

### E11-T1 · Volcar una salva por SSH
**Depende de:** E1-T10 · **Prioridad:** p0 · **Etiqueta:** `step-66-salva-volcar`
**Ficheros:** `wie/servidor/wie_salva.py`, `tests/test_salva.py`

**Terminado cuando**
1. CUANDO se ejecuta `volcar` EL SISTEMA DEBE escribir solo los datos en stdout, sin JSON.
2. CUANDO restic falla a mitad EL SISTEMA DEBE salir con código distinto de 0.
3. CUANDO la salva no tiene manifiesto EL SISTEMA DEBE dar un error claro en stderr.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_salva.py
```

### E11-T2 · Descargar una salva como zip
**Depende de:** E11-T1 · **Prioridad:** p0 · **Etiqueta:** `step-67-salva-descargar`
**Ficheros:** `wie/salva.py`, `tests/test_salva.py`, `tests/e2e/linux.sh`

En CI, tras las salvas: descarga una e impórtala en `destino.test`, o comprueba el zip con `_verificar_respaldo`.

**Terminado cuando**
1. CUANDO termina EL SISTEMA DEBE dejar un zip que `_verificar_respaldo` acepta.
2. CUANDO se corta la conexión EL SISTEMA DEBE borrar el fichero parcial y salir con código 1.
3. CUANDO el zip ya existe EL SISTEMA DEBE preguntar antes de sobrescribirlo.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_salva.py
bash -n tests/e2e/linux.sh
```

### E11-T3 · Réplica en el programa del VPS
**Depende de:** E1-T10 · **Prioridad:** p0 · **Etiqueta:** `step-68-salva-replica`
**Ficheros:** `wie/servidor/wie_salva.py`, `tests/test_salva.py`

**Terminado cuando**
1. CUANDO el repositorio externo no existe (código 10) EL SISTEMA DEBE crearlo con `--copy-chunker-params`.
2. CUANDO `cat config` falla con otro código EL SISTEMA DEBE no intentar crearlo.
3. CUANDO la copia falla EL SISTEMA DEBE no borrar ninguna salva externa y conservar la salva local como correcta.
4. CUANDO se piden `estado`, `info` o cualquier error EL SISTEMA DEBE no mostrar las claves.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_salva.py
```

### E11-T4 · Comando `wie backup replicate`
**Depende de:** E11-T3 · **Prioridad:** p0 · **Etiqueta:** `step-69-salva-replicate`
**Ficheros:** `wie/salva.py`, `tests/test_salva.py`

Instala antes la versión nueva del programa si la del VPS es distinta. `wie backup status` muestra la réplica.

**Terminado cuando**
1. CUANDO el acceso falla EL SISTEMA DEBE no guardar nada y decir el motivo sin las claves.
2. CUANDO se envían las claves EL SISTEMA DEBE hacerlo solo por stdin.
3. CUANDO la URL no es `s3:https://` EL SISTEMA DEBE rechazarla.
4. CUANDO se usa `--json` EL SISTEMA DEBE no cambiar nada.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_salva.py
```

### E11-T5 · Aviso y guía de recuperación
**Depende de:** E11-T2, E11-T4 · **Prioridad:** p1 · **Etiqueta:** `step-70-salva-aviso`
**Ficheros:** `wie/servidor/wie_salva.py`, `wie/salva.py`, `README.md`, `tests/test_salva.py`

`--ping-url`, `--from-replica` y la sección «Recuperar en un VPS nuevo». Quita del README el aviso «Lo que no protege todavía» y explica Object Lock.

**Terminado cuando**
1. CUANDO falla un sitio EL SISTEMA DEBE llamar a `/fail` y no a la dirección normal.
2. CUANDO el aviso no responde EL SISTEMA DEBE dar la salva por buena.
3. CUANDO falta `restic` en el equipo EL SISTEMA DEBE decir cómo instalarlo.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_salva.py
grep -qi "VPS nuevo" README.md
```

## Fuera de alcance

SFTP, Google Drive, Dropbox, salvar aplicaciones en Docker y crear el bucket.
