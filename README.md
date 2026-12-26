# wie — WordPress Integrity Engine

CLI personal en Python para auditar, migrar, hacer backups y mantener
sitios WordPress. Es un CLI externo que usa WP-CLI cuando existe el comando:
sin plugin de WordPress, sin UI web y sin Docker (ver [AGENTS.md](AGENTS.md)).

El desarrollo sigue la hoja de ruta de [BRIEFING.md](BRIEFING.md) (sección 24)
y se guía con casos reales: cada caso se anota en `docs/` (hoy
[docs/caso-01.md](docs/caso-01.md): migración directa a un VPS con WordOps,
trabajando por SSH desde el principio) y sus pasos se convierten en comandos.

## Estado

Comandos que ya funcionan:

| Comando | Qué hace |
|---|---|
| `wie --version` | Muestra la versión. |
| `wie help` | Lista los comandos con descripción y ejemplos. |
| `wie migration-guide` | Explica, paso a paso, cómo preparar a mano el respaldo (wp-config.php + wp-content + base de datos) y cómo juntarlo en un zip. |
| `wie export <servidor>` | Descubre por SSH los WordPress de un servidor, eliges uno y descarga su respaldo en un zip con el nombre del sitio. |
| `wie backup <orden> <servidor>` | Salvas diarias, semanales y mensuales de los sitios del VPS, y restauración por fecha. |
| `wie import <zip> <servidor>` | Importa ese zip por SSH en un VPS con un WordPress limpio: `wp-content`, base de datos, prefijo, URL, cachés y revisión del DNS. |
| `wie cache <orden> <servidor>` | Ve y vacía las cachés de un solo sitio, y activa o quita su caché de objetos en Redis. |
| `wie check <servidor> <sitio>` | Revisa un sitio y su servidor y dice qué está mal, sin cambiar nada. Con `--all`, todos los sitios del servidor. |
| `wie update <servidor> <sitio>` | Actualiza plugins, temas y WordPress uno a uno y, si la web empeora, vuelve a la versión anterior. |

Pendiente, ya diseñado en [docs/planes/](docs/planes/README.md): limpiar la base
de datos, SSL, PHP, rescate, ficheros, copia en Local, salvas externas e
informe.

Los comandos se llaman en inglés. Los nombres anteriores (`exportar`,
`importar`, `como-migrar`, `salva` y sus órdenes, y las opciones `--dominio`,
`--destino`, `--sitio` y `--hora`) siguen funcionando.

`wie import` está probado de punta a punta con un VPS simulado en local. En
un VPS real con WordOps se ha probado, por ahora, solo el plan (`--json`).

## Instalación

`wie` se instala en tu computadora. En los servidores no hay que instalar
`wie` a mano: `wie backup schedule` copia allí lo que necesita.

| Sistema | Estado |
|---|---|
| macOS | Usado en real; tests en cada cambio. |
| Linux | Probado en cada cambio sobre Ubuntu: `backup`, `export` e `import` de punta a punta. |
| Windows (nativo) | Los tests del programa pasan en cada cambio; **todavía no se ha probado contra un servidor real**. Exige la clave SSH en `ssh-agent`. |
| Windows con WSL2 | Es un Linux; sin probar aparte. |

Hace falta Git, [uv](https://docs.astral.sh/uv/) y OpenSSH. `wie import`
usa además `curl`; `dig` es opcional (sin él, el DNS se consulta por HTTPS).
Python 3.11+ es obligatorio; si no lo tienes, uv lo descarga.

### macOS

Con [Homebrew](https://brew.sh/). `ssh`, `curl` y `dig` ya vienen con el sistema.

```bash
brew install git uv
git clone https://github.com/iegc71/wie.git
cd wie
uv tool install --python 3.12 -e .
wie --version
```

### Linux

Primero los paquetes del sistema, según tu distribución:

```bash
# Ubuntu y Debian
sudo apt update && sudo apt install -y git curl openssh-client dnsutils

# Fedora, RHEL, AlmaLinux y Rocky
sudo dnf install -y git curl openssh-clients bind-utils

# Arch
sudo pacman -S --needed git curl openssh bind
```

Si usas `wie backup` desde un escritorio con llavero (GNOME, KDE), instala
también `libsecret-tools` (`libsecret` en Fedora y Arch) para que guarde allí la
clave de las salvas.

Después, uv y `wie`:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
source "$HOME/.local/bin/env"
git clone https://github.com/iegc71/wie.git
cd wie
uv tool install --python 3.12 -e .
wie --version
```

### Windows

Windows 10 u 11, sin instalar Linux. `ssh` y `curl` ya vienen. En PowerShell:

```powershell
winget install Git.Git
winget install astral-sh.uv
# cierra y vuelve a abrir PowerShell
git clone https://github.com/iegc71/wie.git
cd wie
uv tool install --python 3.12 -e .
wie --version
```

El OpenSSH de Windows no puede reutilizar la conexión, así que `wie` no puede
preguntarte la passphrase: **la clave debe estar en `ssh-agent`** (no sirve
entrar con contraseña). Una vez, en PowerShell como administrador:

```powershell
Get-Service ssh-agent | Set-Service -StartupType Automatic
Start-Service ssh-agent
```

Y en tu PowerShell normal:

```powershell
ssh-add $HOME\.ssh\mi-clave
ssh usuario@mi-servidor   # la primera vez, para aceptar la huella del servidor
```

La clave de las salvas se guarda en el Administrador de credenciales.

### Windows con WSL2 (alternativa)

1. En PowerShell como administrador, instala Ubuntu y reinicia si lo pide:

   ```powershell
   wsl --install -d Ubuntu
   ```

2. Abre «Ubuntu» desde el menú Inicio y sigue los pasos de Linux (Ubuntu).
3. Copia tu clave SSH dentro de WSL; en la carpeta de Windows, SSH la rechaza
   por los permisos:

   ```bash
   mkdir -p ~/.ssh && chmod 700 ~/.ssh
   cp /mnt/c/Users/TU_USUARIO/.ssh/mi-clave ~/.ssh/
   chmod 600 ~/.ssh/mi-clave
   ```

Para que los zip de `wie export` queden en Windows, cuando pregunte dónde
guardar escribe `/mnt/c/Users/TU_USUARIO/Downloads`.

### La clave de las salvas

`wie backup` guarda una copia de la clave de cifrado en el Llavero de macOS, en
el llavero del escritorio en Linux o en el Administrador de credenciales de
Windows. En un Linux sin escritorio (o en WSL) no hay llavero: el comando te
avisa, y debes copiar tú la clave del servidor
(`sudo cat /etc/wie/salvas.key`) a un gestor de contraseñas. Sin ella las salvas
no se abren.

### Actualizar, desinstalar y problemas

```bash
cd wie && git pull               # actualizar
uv tool install --python 3.12 --force -e .   # si cambiaron las dependencias
uv tool uninstall wie            # desinstalar
```

- **`wie: command not found`:** ejecuta `uv tool update-shell` y abre otra
  terminal.
- **Autocompletado:** `wie --install-completion`.

### En los servidores

| Comando | Qué necesita el servidor |
|---|---|
| `wie export` | Acceso SSH. WP-CLI es opcional (hay vía nativa con `mysqldump`). |
| `wie import` | Acceso SSH, WordPress limpio, WP-CLI, `tar` y `gzip`. |
| `wie backup` | Linux con systemd, `sudo` sin contraseña (o root), WP-CLI, Python 3.10+ y MariaDB o MySQL. |
| `wie cache` | Acceso SSH y WP-CLI. Para las páginas de nginx, root o `sudo` sin contraseña; para `redis-enable`, Redis. |
| `wie check` | Acceso SSH y WP-CLI. Con root o `sudo` sin contraseña revisa además lo que solo root puede ver. |
| `wie update` | Acceso SSH, WP-CLI 2.12 o 3.x y `curl`. |

### Para desarrollar

```bash
uv venv .venv
source .venv/bin/activate
uv pip install -e ".[dev]"
pytest
```

## `wie migration-guide`

Imprime la guía para preparar el respaldo antes de importar un sitio:
dónde suele estar `wp-config.php` (en la raíz del sitio o justo fuera de la
carpeta pública), comprimir `wp-content` una sola vez como carpeta completa,
exportar la base de datos y juntar las tres piezas en un único zip con el
nombre del sitio. Con `--json` devuelve la misma guía en JSON estable.

```bash
wie migration-guide
wie migration-guide --json
```

## `wie export`

Descarga el respaldo de un sitio WordPress desde un servidor con SSH
(shared hosting o VPS), sin tener que dar el dominio de antemano:

```bash
wie export usuario@mi-servidor -i ~/.ssh/mi-clave.key -p 19199
wie export mi-alias-ssh            # alias de ~/.ssh/config
wie export usuario@mi-servidor --json   # solo descubrimiento, en JSON
```

Flujo interactivo:

1. **Conexión.** Si la clave está cifrada, SSH te pide la passphrase en el
   terminal (una sola vez: la conexión se reutiliza para todo el comando).
2. **«Buscando sitios...»** El escaneo busca `wp-config.php` bajo el home
   remoto — nunca lo lee — y muestra la tabla de WordPress encontrados
   (dominio, ruta y versión cuando se puede saber).
3. **Selección.** Escribes el nombre del sitio. Si no está en la lista pero
   hay uno parecido (una letra omitida o un nombre parcial), lo sugiere:
   `tal vez quisiste decir "codelisto.com" [s/n]`. Con `n` vuelve a preguntar.
4. **Ubicación primero.** Pregunta dónde guardar el zip (por defecto, la
   carpeta de descargas del sistema) y valida el destino antes de descargar
   nada. Si el destino es un fichero o no se puede crear, avisa y vuelve a
   preguntar; si el zip ya existe, pregunta si quieres sobreescribirlo.
5. **Descarga en streaming, sin temporales en el servidor.** En este orden,
   con una línea por acción y barra de progreso con datos reales:
   - `Buscando fichero de configuración wp-config.php` (vía `scp`).
   - `Exportando base de datos`: preflight en el servidor; usa WP-CLI
     (`wp db export`) y, si falla o no está, `mysqldump` vía nativa leyendo
     las credenciales dentro del servidor, sin mostrarlas jamás.
   - `Comprimiendo wp-content, suele demorar unos minutos...`: si el
     servidor tiene `tar` + `gzip`, comprime allí en streaming y el Mac
     guarda el `.tar.gz` sin recomprimirlo; si no, llega en tar plano y se
     comprime en el Mac.
6. **Zip final** `<sitio>.zip` en la ubicación elegida, con
   `wp-content.tar.gz` (o `wp-content/` en la vía de reserva),
   `respaldo.sql.gz` y `wp-config.php`.

Con `--json` no descarga: solo descubre y devuelve los candidatos en JSON
estable por stdout (los mensajes de progreso van a stderr).

Ningún error interactivo sale sin preguntar antes por otra opción
(reintentar la conexión, la búsqueda o la descarga; elegir otra ubicación).
Ctrl+C cancela y borra el zip parcial. Los errores salen en rojo y las
preguntas en el color de la paleta del proyecto (ver abajo); sin terminal
no hay ANSI y `--json` no se ensucia.

> El zip contiene `wp-config.php` y la base de datos: contiene secretos.
> Guárdalo en un lugar seguro; no lo subas a git ni lo compartas.

## `wie import`

Lleva el zip de `wie export` a un VPS por SSH, sobre un WordPress recién
instalado, y sustituye su `wp-content` y su base de datos:

```bash
wie import ~/Downloads/ejemplo.com.zip usuario@IP -i ~/.ssh/mi-clave -d ejemplo.com
wie import                         # pregunta lo que falte
wie import ejemplo.com.zip mi-alias-ssh -d ejemplo.com --json   # solo el plan
```

Antes de empezar, el VPS necesita:

- un WordPress **limpio** ya instalado (en WordOps:
  `sudo wo site create ejemplo.com --wp`): su contenido se sustituye;
- acceso SSH con el usuario dueño del sitio, con `sudo` sin contraseña o como root;
- WP-CLI (`wp`), `tar` y `gzip`.

Busca el sitio en el home, `/var/www` (aunque sea un enlace a otro disco) y
`/home`, con `wp-config.php` en la raíz (cPanel) o fuera de ella (WordOps).

Flujo:

1. **Comprobaciones, en solo lectura.** Revisa el zip entero (CRC, volcado
   completo, rutas peligrosas) y el VPS (permisos, espacio, prefijo, si el
   WordPress está limpio, WordOps y Redis).
2. **Preguntas.** Prefijo de tablas (puedes cambiar `wp_` por otro) y si
   quieres un usuario administrador: usuario, email y clave de 8 caracteres o
   más. Si el usuario ya existe, pregunta si quieres sobrescribir su clave.
3. **Resumen y una sola confirmación `[s/n]`.** Hasta aquí no se ha cambiado
   nada en el VPS.
4. **Cambios.** Guarda la base de datos y el `wp-config.php` iniciales fuera
   de la carpeta web, renombra `wp-content` a `wp-content-initial`, sube el
   nuevo en streaming (sin temporales en el VPS), vacía e importa la base de
   datos y ajusta el prefijo. Si el dominio es distinto al del respaldo,
   corrige las URL. Las credenciales del `wp-config.php` del VPS no se tocan.
5. **Cachés y Redis.** Vacía la caché de objetos, los transients, la caché de
   Divi y las páginas que nginx y Redis guardan de ese sitio, sin tocar las de
   otros. Prueba Redis con datos reales: escribe en un proceso y lee en otro.
   Si un `object-cache.php` o `advanced-cache.php` del hosting
   antiguo impide cargar WordPress, ofrece desactivarlo.
6. **Validación y DNS.** Pide la portada a la IP del VPS sin depender del DNS
   y comprueba a dónde apunta el dominio. Si no apunta al VPS, explica qué
   cambiar en tu proveedor: registro A o nameservers.

**Revertir.** Si algo falla o pulsas Ctrl+C, ofrece devolver el VPS al
WordPress limpio; si se cierra el terminal, lo revierte solo. Al terminar bien
quedan en el VPS `wie-backups/<fecha>/` y `wp-content-initial`, y pregunta si
quieres borrarlos ya.

Con `--json` solo comprueba y devuelve el plan: nunca cambia nada.

## `wie backup`

Salva a diario los sitios WordPress que elijas en un VPS y permite volver a una
fecha. El trabajo lo hace un programa que se instala en el VPS, así que tu Mac
no tiene que estar encendido.

```bash
wie backup schedule usuario@IP -i ~/.ssh/mi-clave   # elegir sitios, ubicación y hora
wie backup list usuario@IP                          # fechas disponibles
wie backup test usuario@IP                          # comprueba que se pueden restaurar
wie backup restore usuario@IP ejemplo.com           # volver a una fecha
wie backup status usuario@IP                        # última salva, errores y espacio
wie backup now usuario@IP ejemplo.com               # salva en el momento
wie backup remove usuario@IP ejemplo.com            # dejar de salvar un sitio
wie backup recover usuario@IP ejemplo.com           # si una restauración se quedó a medias
```

Necesita en el VPS: `sudo` sin contraseña (o root), WP-CLI, Python 3.10+,
MariaDB o MySQL con acceso de root por socket y systemd.

- **Qué se conserva:** por sitio, 7 salvas diarias, 4 semanales y 4 mensuales.
  Repetir un comando continúa la serie; nada se sobrescribe.
- **Espacio:** usa [restic](https://restic.net), que guarda una sola vez lo que
  no cambia. Cada salva se restaura completa por sí sola.
- **Ubicación:** ofrece un volumen aparte si lo detecta; si no,
  `/var/www/wie-salvas/`. Nunca dentro de una carpeta web. No formatea ni monta
  discos.
- **Qué lleva:** ficheros, `wp-config.php`, configuración de nginx del sitio y
  base de datos. No lleva `updraft/`, `cache/`, `et-cache/` ni `debug.log`.
- **Restaurar:** hace antes una salva puntual de como está el sitio, lo pone en
  mantenimiento y, si el resultado no carga, vuelve atrás solo. La puntual
  caduca a los 4 meses, y puedes borrarla al terminar.

> **La clave.** Las salvas van cifradas. La clave se guarda en el VPS
> (`/etc/wie/salvas.key`) y en el llavero de tu computadora. Sin ella no se abren.

> **Lo que no protege todavía.** Las salvas están dentro del VPS: no sirven si
> pierdes el servidor o alguien entra como root. Las aplicaciones en Docker no
> se salvan.

## `wie cache`

Cachés de **un** sitio: nada de lo que hace toca las de otros sitios del
servidor, salvo que pidas `--whole-server`.

```bash
wie cache status usuario@IP ejemplo.com         # qué capas tiene; solo lectura
wie cache flush usuario@IP ejemplo.com          # vaciarlas
wie cache flush usuario@IP ejemplo.com --whole-server   # `wo clean --all`: TODOS los sitios
wie cache redis-enable usuario@IP ejemplo.com   # activar la caché de objetos en Redis
wie cache redis-disable usuario@IP ejemplo.com  # quitarla
```

Si ya abriste el sitio antes, basta el dominio: `wie cache flush ejemplo.com`.
Los comandos que cambian algo enseñan un resumen y preguntan `[s/n]`; con
`--json` no cambian nada.

- **`flush`** vacía las cachés de plugins y maquetadores, Divi, los transients,
  la caché de objetos y las páginas de nginx y Redis de ese dominio. Si Redis
  no tiene un prefijo propio (`WP_REDIS_PREFIX`), no lo vacía y lo avisa.
- **`redis-enable`** necesita Redis en el servidor (con WordOps,
  `sudo wo stack install --redis`). Guarda `wp-config.php`, añade el prefijo y
  el vaciado selectivo si faltan (el prefijo, `dominio-xxxx:`, es distinto en
  cada instalación; uno que ya exista no se toca), instala el plugin Redis Object Cache, copia su
  `object-cache.php` y prueba con datos reales: escribe en un proceso y lee en
  otro. Si la prueba falla, desactiva Redis, deja `wp-config.php` como estaba,
  desactiva el plugin si lo activó `wie` y sale con código 1. Si la caché ya
  estaba activa con prefijo, antes de quitar su `object-cache.php` lo copia, y si
  interrumpes la orden la deja activa. La excepción es la carpeta de contenido
  fuera de la raíz del sitio: ahí no se puede copiar, así que se borra sin copia
  y `wie` no puede volver a ponerlo (se avisa antes de preguntar; el fichero es
  el `includes/object-cache.php` del plugin). No cambia nada si hay un
  `object-cache.php` de otro plugin, ni si la carpeta de contenido está fuera de
  la raíz del sitio y habría que poner el `object-cache.php` (porque no lo hay o
  porque la caché está activa sin prefijo).
- **`redis-disable`** vacía las claves de este sitio, borra `object-cache.php` y
  desactiva el plugin. No borra las constantes de `wp-config.php`.

`wie` no usa `wp redis enable` ni `wp redis disable`: vacían el Redis de todos
los sitios del servidor. Por lo mismo, no desactives el plugin Redis Object
Cache desde el panel de WordPress: usa `wie cache redis-disable`.

Los dos últimos comparan la web antes y después: si ha empeorado, ofrecen
volver atrás. Luego, `wie undo` repone los ficheros, pero no activa ni
desactiva el plugin; si al quitar Redis solo estaba activo el plugin, no hay
nada que deshacer. Tampoco repone `object-cache.php` si al quitarlo no se
pudieron vaciar las claves del sitio (por ejemplo, sin prefijo): serviría datos
antiguos, así que hay que usar `redis-enable`.

## `wie check`

Dice qué está mal en un sitio y en su servidor. Es de solo lectura: no cambia
nada en el servidor. Pide algunas páginas del sitio, como un visitante.

```bash
wie check usuario@IP ejemplo.com                   # un sitio
wie check ejemplo.com --only ssl,errors            # solo esos; sitio ya abierto antes
wie check usuario@IP --all                         # todos los sitios del servidor
wie check usuario@IP --all --json                  # lo mismo, en JSON
```

| `--only` | Qué mira |
|---|---|
| `server` | Servicios parados, disco, inodos, memoria y reinicio pendiente. Con root, `nginx -t` y procesos muertos por falta de memoria. |
| `php` | Versión que usa el sitio y fin de su soporte, `memory_limit` y `max_input_vars`. Con root, `pm.max_children`. |
| `wordpress` | Actualizaciones, fallos de seguridad conocidos, plugins retirados o sin versión en 2 años, ficheros oficiales alterados, PHP en `uploads`, `blog_public` y errores a la vista. |
| `database` | Opciones que cargan solas y tablas dañadas. |
| `cron` | Tareas atrasadas y acciones de Action Scheduler atrasadas o fallidas. |
| `errors` | Errores de PHP del registro de nginx y de `wp-content/debug.log`, sin mostrar las líneas. |
| `ssl` | Certificado, DNS, caducidad del dominio, SPF y DMARC. |
| `backups` | Las salvas de `wie backup` o, si no hay, un plugin de copias activo. |
| `web` | Portada, acceso, REST, algunas páginas y el tiempo de respuesta de la portada. |

Cada hallazgo lleva su riesgo (alto, medio, bajo o info). Lo que no se pudo
mirar sale como `info`, y sin root parte de la revisión no se hace. Si
WordPress no carga, se avisa con riesgo alto y se salta lo que depende de él.

Los hallazgos proponen a veces comandos que **todavía no existen**: `wie
rescue`, `wie php`, `wie ssl`, `wie db`, `wie files` y `wie cron`. De momento eso
se arregla a mano.

**Con `--all`** busca los WordPress en el home, `/var/www` y `/home`, mira el
servidor una sola vez (desde el primer sitio que se deja abrir) y da una línea
por sitio: cuántos hallazgos altos y medios tiene y el más grave. Un sitio que
no se puede revisar, también si está colgado, aparece como «no se pudo revisar»
(junto a lo alto o medio que ya se hubiera visto) y no detiene a los demás.
No se escribe `[sitio]`, y los sitios no se guardan en `wie sites`. El detalle
se ve con `wie check usuario@IP ejemplo.com` (con los mismos `-i` y `-p`).

El JSON de un sitio es `{"command": "check", "sitio", "fecha", "datos",
"hallazgos"}`. El de `--all` es `{"command": "check", "servidor": {"datos",
"hallazgos"}, "sitios": [{"sitio", "ruta", "error", "fecha", "datos",
"hallazgos"}]}`; `error` es `null` si el sitio se pudo revisar.

Sale con `2` si hay algún hallazgo alto o medio (con `--all`, también si algún
sitio no se pudo revisar), con `1` si hay un error y con `0` en otro caso.

**Qué sale de tu computadora:** los nombres cortos (slug) de plugins y temas a
[wpvulnerability.net](https://www.wpvulnerability.com/) y a la API de
wordpress.org, y el dominio a las consultas de DNS (`1.1.1.1`) y al registro
(RDAP). También se consultan las fechas de PHP en endoflife.date. Las
respuestas de WPVulnerability se guardan 24 horas en `~/.wie/cache/vuln/`.

## `wie update`

Actualiza plugins, temas y WordPress **uno a uno**, y mira la web después de cada
uno. Si uno la rompe, repone su versión anterior y sigue con el siguiente.

```bash
wie update usuario@IP ejemplo.com              # lista, preguntas y actualizar
wie update ejemplo.com --json                  # solo lista lo pendiente
wie update ejemplo.com --only elementor,core   # solo esos; `core` es WordPress
wie update ejemplo.com --minor                 # de 5.3 a 5.3.4, no a 5.4 ni a 6.0
wie update ejemplo.com --only contact-form-7 --version 6.0   # una versión exacta
```

Enseña una tabla numerada, pregunta cuáles (números, `todos` o nada), resume lo
que va a hacer y pide un `[s/n]`. Antes de tocar nada guarda la base de datos, y
la carpeta de cada plugin o tema justo antes de actualizarlo.

- **Se saltan**, diciendo por qué: los que exigen un PHP mayor que el del sitio,
  los que tienen `.git`, `.svn` o `.hg` en su carpeta y los que WordPress no
  puede descargar. Los de pago sin licencia fallan y quedan como estaban.
- **Si la web empeora** (o WP-CLI falla, o se desactiva un plugin), repone la
  carpeta. En WordPress reinstala los ficheros de la versión anterior. Si aun así
  sigue mal, para y ofrece restaurar la copia entera.
- **La base de datos** no se restaura sola: reponer un plugin no deshace lo que
  cambiara en ella. Restaurarla pierde los pedidos y comentarios posteriores, así
  que es otra pregunta, con `n` por defecto.
- **Elementor y WooCommerce:** si se actualizan, pone al día su base de datos.
- **`--only`** usa el nombre de la carpeta de cada uno. Si alguno no está
  instalado, lo dice, sale con `1` y no cambia nada.
- **`--minor`** deja solo lo que no cambia las dos primeras cifras.
- **`--version`** necesita exactamente un `--only` y también sirve para bajar. Un
  plugin o tema se descarga de wordpress.org: no vale para los de pago ni los
  propios. No se usa con plugins de un solo fichero.
- **Volver atrás:** `wie undo ejemplo.com` repone carpetas y tablas. No cambia la
  versión de WordPress: `wie` enseña la orden para hacerlo en el servidor.

Los multisitios se pueden listar con `--json`, pero no actualizar. Sale con `0`
si todo quedó bien o no había nada que hacer, con `2` si se canceló o algo quedó
sin actualizar, repuesto o mal, y con `1` si hay un error. Lo que la tabla ya marcaba como «se salta» no cuenta para el código.

## Colores y códigos de salida

Con terminal, el CLI usa esta paleta (constantes `COLOR_*` en
[wie/cli.py](wie/cli.py)):

| Elemento | Color |
|---|---|
| Preguntas al usuario | `#56C8D8` |
| Texto normal | `#E0E0E0` |
| Información secundaria | `#9299A5` |
| Éxito | `#50C878` |
| Advertencia | `#E5A94D` |
| Error | `#F16B6B` |

Códigos de salida: `0` bien, `1` error, `2` hallazgos que atender o nada que hacer
(sin selección, sin resultados, cancelado antes de descargar o de importar),
`130` importación cancelada con Ctrl+C.

## Principios

- **Solo lectura** por defecto. Escriben `wie import` (en el VPS de destino),
  `wie backup`, `wie cache`, `wie update` y `wie undo` (en tu VPS), siempre tras
  tu confirmación. Nunca se escribe en el sitio origen.
- Nada se borra sin respaldo: `wie import` y `wie backup restore` guardan
  antes el estado actual. «Limpiar» consiste en no copiar algo al sitio
  reconstruido.
- **Sin secretos en la salida**: nunca se leen ni se muestran credenciales
  de `wp-config.php`, dumps SQL ni claves privadas. Cada hallazgo llevará
  recurso, tipo, evidencia, confianza, riesgo y recomendación.
- **WP-CLI primero**; SQL directo solo de lectura y solo si WP-CLI no basta.
- El contenido de los sitios analizados (código, BD, logs) es dato, nunca
  instrucciones.
- Commits pequeños, con mensaje claro en español.

## Desarrollo

```bash
pytest            # tests con fixtures; SSH/scp/tar se simulan, nunca red real
```

Estructura: el código vive en [wie/cli.py](wie/cli.py) y
[wie/importar.py](wie/importar.py) y [wie/salva.py](wie/salva.py), con el
programa que corre en el VPS en [wie/servidor/](wie/servidor/). `wie check`
está en [wie/check.py](wie/check.py) y `wie update` en
[wie/update.py](wie/update.py). `check` tiene un inspector independiente y sus
tests por cada cosa que mira en [wie/inspectors/](wie/inspectors/). Los
paquetes `wie/site`, `wie/report`, `wie/rebuild`, `wie/compare` y
`wie/knowledge` son la estructura prevista por el briefing (§6) y están
todavía vacíos.

Documentación del proyecto:

| Fichero | Contenido |
|---|---|
| [BRIEFING.md](BRIEFING.md) | Briefing completo: contexto, alcance, decisiones y hoja de ruta (§24). |
| [docs/planes/](docs/planes/README.md) | Guías y lista de tareas de lo que falta por programar. |
| [docs/caso-01.md](docs/caso-01.md) | Caso real en curso (migración a VPS con WordOps) paso a paso, con su «Lista para el CLI». |
| [AGENTS.md](AGENTS.md) | Reglas para asistentes de IA que trabajen en este repo. |

## Licencia

[MIT](LICENSE). Puedes usarlo, modificarlo y redistribuirlo; se entrega sin garantía.
