# Planes de `wie`

Guías para programar las funciones que faltan. Están escritas para un modelo de IA que no conoce el proyecto: cada una trae sus decisiones, sus órdenes ya probadas y sus tareas.

- [tasks.json](tasks.json): lista de tareas. **Único sitio donde se guarda el estado.**
- [epics/](epics): una guía por función. La carpeta se llama así porque es donde la busca `/the-architect:architect-next docs/planes`.

**Idea central:** `wie check` dice qué está mal y con qué comando se arregla. Cada arreglo guarda una copia, pregunta una vez, cambia, comprueba la web y, si empeora, ofrece volver atrás.

## Orden

| Tanda | Guía | Para qué |
|---|---|---|
| 1 | [01 base](epics/01-base.md) | Comandos en inglés, abrir un sitio, copias, `wie undo`, `wie sites` |
| 1 | [02 cache](epics/02-cache.md) | Vaciar las cachés de un solo sitio |
| 1 | [03 check](epics/03-check.md) | Revisar servidor, PHP, WordPress, seguridad y caducidades |
| 1 | [04 update](epics/04-update.md) | Actualizar uno a uno, con vuelta atrás |
| 1 | [05 db](epics/05-db.md) | Limpiar, reparar y reemplazar en la base de datos |
| 1 | [06 ssl](epics/06-ssl.md) | Dominio y certificado: poner en marcha y reparar |
| 1 | [07 php](epics/07-php.md) | Cambiar de versión con ensayo, y límites |
| 2 | [08 rescue](epics/08-rescue.md) | Sitio caído |
| 2 | [09 files](epics/09-files.md) | Ficheros alterados, permisos y pasos tras un hackeo |
| 3 | [10 local](epics/10-local.md) | Copia de producción en Local |
| 3 | [11 backup](epics/11-backup.md) | Salvas fuera del VPS y descarga |
| 3 | [12 access](epics/12-access.md) | Administradores, cron y correo |
| 3 | [13 report](epics/13-report.md) | Informe para el cliente |

01 y 02 van primero: las demás las usan. Después, una guía se puede adelantar si las tareas de las que depende están hechas; `07`, `08` y `13` necesitan alguna de la `03`.

**Cada comando se usa en un sitio real antes de empezar la guía siguiente.** Esa prueba la hace el usuario.

## Reglas para quien programe

1. Lee `AGENTS.md`, esta página y la guía entera de tu tarea.
2. **Una tarea cada vez**: la que esté `in_progress`; si no hay, la primera `pending` cuyas dependencias estén en `done`. Márcala `in_progress` antes de tocar código.
3. Primero los tests. Ejecuta todos los comandos de su `verify` y después `uv run --no-project pytest -q`.
4. Si todo pasa: márcala `done` y haz un commit pequeño en español con la etiqueta de `checkpoint` en el mensaje. Una etiqueta de git local es opcional. **Sin push.**
5. No cambies un comando de `verify` para que pase.
6. **No te conectes a servidores reales.** Los tests simulan SSH.
7. Sin dependencias nuevas. Biblioteca estándar, Typer, Rich y prompt_toolkit.
8. Comandos, opciones y ficheros nuevos en inglés. Código interno, mensajes y ayuda en español.
9. Solo dos argumentos, `[servidor] [sitio]`; lo demás, opciones.
10. `--json` nunca pregunta ni escribe. Códigos: 0 bien, 1 error, 2 algo que atender o cancelado.
11. Todo valor que entra en un script de shell pasa por `shlex.quote`. Todo lo que llega del servidor pasa por `limpio` antes de mostrarse.
12. Si la guía no coincide con el código, o falta un dato, **para y pregunta**. Los números de línea son del commit `f1e2703`: si no cuadran, busca por nombre.

## Decisiones tomadas al programar

Completan las guías. Si una guía dice otra cosa, manda esto.

- **Qué sitio se abre.** `abrir_sitio` nunca acepta sin preguntar un dominio parecido ni repetido. La lista solo admite un número o una ruta completa. Si la ruta no revela el dominio (cPanel), manda el `home` de WordPress. Usa siempre `s.dominio`, no lo que escribió el usuario.
- **Dominio guardado más otro `[sitio]`:** error antes de conectar.
- **`sites.json`:** si está dañado, se avisa y no se toca. Una entrada no válida se conserva hasta `wie sites forget`.
- **`--json`:** no pregunta nada, tampoco si falla la conexión. Los avisos van por stderr.
- **`limpio` se aplica al mostrar**, no al crear el `Hallazgo`: un comando con `--json` debe limpiar también los campos.
- **`anotar` escribe el resumen tal cual:** quien la llama no le pasa claves, correos ni nombres de usuarios.
- **`WIE_JSON `** se busca en cualquier punto de la línea: usa `Sitio.php`, no lo leas a mano.
- **Constantes con `wp config get`:** una verdadera da `1` en WP-CLI 2.12 y `true` en 3.0.1; una falsa, una línea vacía o `false`.
- **Multisitio:** si WordPress no responde, se mira la constante `MULTISITE`. Si no se puede saber, los comandos que escriben se niegan.
- **Nada del sitio se ejecuta como root.** WP-CLI carga `wp-config.php`, `object-cache.php` y los plugins, que un sitio hackeado puede escribir. `abrir_sitio` actúa siempre como el dueño, con `sudo` o `runuser`, y se niega si el dueño es root: no abras un sitio por otro camino, no añadas `--allow-root` ni hagas `chown` después. Para lo del servidor está `como_root`, sin tocar con él la carpeta del sitio.
- **Copias (`wie/undo.py`).** El usuario web puede escribir en la carpeta de la copia, así que nada de lo que hay ahí decide qué hace root:
  - Un `fichero` con `root=True` se guarda en `/var/backups/wie/<dominio>/<carpeta>/`, solo de root. El manifiesto del sitio lleva su `id`, no su ruta.
  - No admite enlaces ni carpetas: pasa la ruta real (en `sites-enabled` suele haber un enlace).
  - `wp-config.php` se copia sin root, también si está fuera de la raíz: `copia.fichero(s.remoto.cfg)`.
  - Los manifiestos llevan la raíz del sitio, y una copia solo vale para esa raíz.
  - Una entrada de root nace pendiente y se confirma después de escribir el manifiesto del sitio. Un error de SSH no significa que no se escribiera: no la quites.
- **Volcados:** valen si `db export` sale con 0 y la última línea **empieza** por `-- Dump completed`.
- **Fotos (`wie/snapshot.py`).** `antes = tomar(s)` y, tras el cambio, `comparar(antes, tomar(s, [p.url for p in antes.paginas]))`:
  - La de antes lanza `WieError` si no termina: tómala antes de tocar nada. La de después nunca lanza.
  - Una página que antes no daba 2xx ni 3xx no se compara. Si la portada no se ve, `tomar` avisa por stderr.
  - `Pagina.via` dice si respondió este servidor o solo se llegó por DNS; pasar a DNS es un empeoramiento.
  - Cada orden tiene límite de tiempo, en local y en el servidor. Pon también límite a cualquier otra orden que cargue los plugins.
- **Importaciones:** cada módulo nuevo y cada fichero de tests debe poder cargarse el primero. Importa el módulo (`from wie import salva`), no sus nombres, cuando haya un ciclo.

## Con subagentes

En Claude Code, `/wie-build` sigue estas reglas con dos subagentes. Acepta una guía (`/wie-build 01`), una tarea (`/wie-build E1-T3`) un número de tareas (`/wie-build 3`) o `todo`, que no para entre guías.

| Quién | Hace |
|---|---|
| Sesión principal | Elige la tarea, cambia su estado y hace el commit (reglas 2 y 4) |
| [`wie-programador`](../../.claude/agents/wie-programador.md) | Tests y código de una tarea |
| [`wie-revisor`](../../.claude/agents/wie-revisor.md) | Compara los cambios con la guía y las reglas de seguridad, sin modificar nada |

Va de una en una porque las tareas comparten ficheros, y para al terminar cada guía para que el usuario la pruebe. [`tarea.py`](../../.claude/skills/wie-build/tarea.py) solo marca `done` si pasan `verify` y todos los tests. Un [hook](../../.claude/hooks/solo_local.py) bloquea en los subagentes `ssh`, `wie` contra un sitio y los cambios de git.

## Qué servidores

| Función | Dónde |
|---|---|
| WordPress: `cache`, `update`, `db`, `files`, `access`, `cron`, `mail` | Cualquier hosting con SSH y WP-CLI 2.12 o 3.x |
| Servidor: servicios, `php`, `ssl`, caché de nginx | WordOps, y Debian o Ubuntu con nginx |
| cPanel, Plesk, Apache | Solo diagnóstico |
| Multisitio | Se detecta; `wie` no lo modifica |

## Más adelante

Ayuda y mensajes en inglés (`--lang en`), staging en el VPS, crear un sitio desde cero, subir un tema de local a producción, rendimiento por plugin, análisis de bots, actualizar todos los sitios de una vez y publicar en PyPI.

## Descartado

| Qué | Por qué |
|---|---|
| Monitorización propia | Basta con `--ping-url` y un servicio gratuito |
| Borrar imágenes «sin usar» | No se puede saber con seguridad |
| Interfaz web, plugin de WordPress, Docker | Regla de `AGENTS.md` |
| Multisitio | Duplica los casos de cada comando |
| API de Wordfence | Exige clave; WPVulnerability no |

## Fuentes

Comprobadas el 2026-12-23: [WordOps 3.23.1](https://github.com/WordOps/WordOps/tree/v3.23.1/wo) · [WP-CLI 3.0](https://make.wordpress.org/cli/2026/12/01/wp-cli-v3-0-0-release-notes/) · [versiones de PHP](https://www.php.net/supported-versions.php) y [endoflife.date](https://endoflife.date/php) · [Redis Object Cache](https://github.com/rhubarbgroup/redis-cache) · [Action Scheduler](https://github.com/woocommerce/action-scheduler) · [WPVulnerability](https://www.wpvulnerability.com/) · [RDAP de IANA](https://data.iana.org/rdap/dns.json) · restic: [copiar repositorios](https://restic.readthedocs.io/en/stable/045_working_with_repos.html) y [B2](https://restic.readthedocs.io/en/stable/030_preparing_a_new_repo.html) · [Local](https://localwp.com/help-docs/how-to-import-a-wordpress-site-into-local/)
