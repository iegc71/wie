# Caso 01: migración directa a un VPS (OCI + WordOps)

Registro de comprobaciones, comandos y decisiones. Es la especificación de los comandos de `wie`.
Nunca se anotan aquí contraseñas, salts, claves ni datos personales.

## Situación de partida (según el usuario, sin verificar)

- VPS en una instancia de OCI, gestionado con WordOps.
- WordPress ya instalado en el VPS.
- El dominio ya apunta a la IP del VPS.
- Falta sustituir `wp-content`, la base de datos y los ajustes de `wp-config.php`.

## Decisiones

| Fecha | Decisión | Motivo |
|---|---|---|
| 2026-12-21 | Trabajar directamente en el VPS, sin pasar antes por Local. | WordPress y DNS ya están preparados en el destino. Adelanta el acceso SSH, que BRIEFING.md situaba en la v2. |
| 2026-12-21 | El primer paso es saber si existe el respaldo original: ajustes de `wp-config.php`, base de datos y `wp-content`. | Sin las tres piezas no se puede migrar. |
| 2026-12-21 | Si no existe, `wie` lo obtendrá por SSH del servidor original y lo descargará en un zip. | Evita el trabajo manual. |
| 2026-12-21 | Solo lectura hasta aprobar cada cambio; exportar la BD del destino antes de modificar nada. | Poder revertir. |
| 2026-12-21 | Cada paso manual del caso se guarda como el comando `wie` que lo automatizará. El primero es la ayuda `wie como-migrar`: explica cómo preparar el respaldo a mano y pasar su ubicación a `wie import`. | Que el caso real sea la especificación del CLI. |
| 2026-12-21 | Descubrimiento híbrido del sitio en el servidor SSH: si se da el dominio, se busca directo; si no, se listan los candidatos WordPress y se elige uno. | En un VPS WordOps descubrir es barato (`wo site list`); en un shared hosting con SSH limitado, dar el dominio ahorra un escaneo lento o no permitido. |
| 2026-12-21 | El respaldo baja por piezas (`wp-content` con rsync, BD exportada por stdout y `wp-config.php`) y el zip final se arma en el Mac. Nada se escribe en el servidor origen. | Cumple «nunca escribir en el origen» y permite reanudar con rsync si la descarga se corta. |
| 2026-12-21 | El comando se llama `wie exportar`. `wie pull` y `wie push` se reservan para una fase posterior basada en un plugin. | `pull`/`push` (BRIEFING.md §23.2) implican sincronizar con instalación en el sitio; exportar por SSH es solo obtener el respaldo. |
| 2026-12-21 | El comando de importación se llama `wie importar` (en español, como `wie exportar`). Destino: un VPS por SSH con un WordPress limpio ya instalado. | Coherencia de nombres; el caso real es OCI + WordOps. |
| 2026-12-21 | El prefijo de tablas se puede cambiar (p. ej. de `wp_` a otro) y se hace en la BD después de importar (`RENAME TABLE` + claves internas en options/usermeta), no reescribiendo el texto del SQL. | Reescribir el volcado puede corromper contenido que contenga «wp_». |
| 2026-12-21 | El respaldo del WordPress limpio del VPS (SQL y `wp-config.php`) se guarda en el propio VPS, fuera de la raíz web (`wie-backups/`), junto a `wp-content-initial`. | Revertir rápido sin exponer nada por web. |
| 2026-12-21 | Todo lo de solo lectura primero; luego un resumen del plan y una sola confirmación [s/n] antes de cambiar nada en el VPS. | Control sin preguntar en cada paso. |

## Pasos realizados

| N.º | Dónde | Qué se hizo | Comando | Resultado |
|---|---|---|---|---|
| 1 | Local (Mac) | Creado el primer comando de ayuda: cómo preparar el respaldo para migrar. | `wie como-migrar` (`wie como-migrar --json`) | Muestra los 5 pasos: localizar `wp-config.php` (raíz del sitio o inmediatamente fuera de su carpeta), comprimir `wp-content`, exportar la base de datos, juntar las tres piezas en un único zip y pasar la ubicación del zip a `wie import`. Solo lectura, sin secretos. |
| 2 | Local (Mac) | Diseñado cómo exportar el respaldo por SSH desde un VPS o un shared hosting, sin conectarse todavía a ningún servidor. | `wie exportar` (diseño) | Ver «Diseño de `wie exportar`» más abajo. |
| 3 | Local (Mac) y servidor original (SSH, solo lectura) | Creado `wie exportar`: descubrimiento (lista WordPress sin dar el dominio), selección interactiva del sitio con sugerencia ante typos, y descarga de las tres piezas con una línea por acción hasta comprimir la carpeta en el zip del sitio (`<sitio>.zip`), agregarle la BD y el `wp-config.php`, escribiéndolo directamente en la ubicación indicada al principio (por defecto, Descargas del sistema). | `wie exportar <usuario@host> -i <clave> -p <puerto>` | 21 tests en verde y flujo completo validado contra un servidor falso local (ssh/scp/rsync/wp simulados y zip resultante inspeccionado). En el primer uso real, `scp` falló al guardar `wp-config.php`: al puerto se le pasaba `-p` (en scp eso es «conservar tiempos» y el puerto es `-P`), así que `scp` tomaba el número por un fichero. Corregido y con test de regresión; falta repetir el uso real completo (la passphrase la teclea el usuario en su terminal; no consta aquí ningún dato de conexión). |
| 4 | Servidor original (SSH, solo lectura) y Mac | Respaldo real de codelisto.com obtenido y comprobado (2026-12-21): `~/Downloads/codelisto.com.zip`, 804 MB, CRC correcto, 52.634 ficheros de `wp-content`, 897 tablas con marca de cierre y `wp-config.php`. | `wie exportar` | Hecho. Borradas las carpetas temporales de los intentos, tras comprobar que su contenido ya estaba en el zip. |

## Lista para el CLI

| Paso manual | Comando candidato de `wie` | Escribe | Estado |
|---|---|---|---|
| Explicar cómo preparar el respaldo: localizar `wp-config.php`, comprimir `wp-content`, exportar la BD y juntarlo todo en un zip | `wie como-migrar` (ayuda; el zip se pasa luego a `wie import`) | No | Creado (texto y `--json`, con tests) |
| Preguntar si existe el respaldo y comprobar sus tres piezas | `wie import` (asistente inicial) | No | Pendiente. La comprobación la hará `wie import` al recibir el zip; antes, este paso manual queda pendiente de tus respuestas. |
| Obtener el respaldo por SSH y descargarlo en zip | `wie exportar` | No (la BD sale por stdout; el zip se arma en el Mac) | Creado: descubrimiento, selección con sugerencia y descarga por piezas con zip final en la ubicación elegida (defecto: Descargas). Falta la primera prueba real |
| Importar el respaldo en un VPS con WordPress limpio: respaldar lo inicial, sustituir `wp-content` y la BD, prefijo, URLs y DNS | `wie importar` | Sí, tras una confirmación | Creado (ver «Diseño de `wie importar`» y su «Estado»), con tests; falta la primera importación real |
| Comprobar si el dominio apunta a la IP del VPS y explicar registro A o nameservers | `wie importar` (paso final) y luego `wie check-dns` | No | Creado en `wie importar`; `wie check-dns` pendiente |
| Salva diaria de los sitios del VPS, con 7/4/4, y restauración por fecha con salva puntual previa | `wie salva` | Sí, tras una confirmación | Creado, con tests; sin instalar en el VPS |

## Diseño de `wie exportar` (respaldo por SSH, sin escribir en el origen)

Sirve igual para un VPS y para un shared hosting con SSH. La conexión usa un alias de `~/.ssh/config` o un `usuario@host` con `-i`/`-p` (nunca contraseñas en claro ni en este documento).

Estado: el paso 1 (descubrimiento) ya está implementado como `wie exportar <usuario@host> -i <clave> -p <puerto>` (con `--json`). SSH hereda el terminal (stdout/stderr visibles, para que se vean la passphrase y el prompt de confianza del host): si la clave está cifrada, pide su passphrase allí, en el terminal del usuario; si la clave ya está en el agente SSH, no pregunta. Antes de conectar se muestra una línea de progreso a stderr, y el escaneo salta `mail/` y `.cache/`. Salida 0 si encuentra WordPress, 2 si no encuentra ninguno, 1 si falla la conexión (con mensaje de qué comprobar) o si se llama sin servidor (explica la estructura correcta con ejemplos, también en `--json`). Tras listar, en modo interactivo pregunta el nombre del sitio: si no está en la lista, sugiere el que contenga las letras escritas en el mismo orden (letra omitida o nombre parcial) con «tal vez quisiste decir … [s/n]»; con «n» vuelve a preguntar el nombre, y con el nombre vacío sale sin selección (2). Con `--json` no pregunta. Al seleccionar el sitio, pregunta primero «Agrega la ubicación donde quieres descargarlo [<Descargas del sistema>]» (vacío = Descargas del SO; «n»/«no» o Ctrl+C/Ctrl+D ahí no descarga nada; el destino se valida antes de transferir: si es un fichero o el zip del sitio ya existe, error sin descargar). Después descarga las piezas mostrando solo tres líneas de progreso, en este orden: «Buscando fichero de configuración wp-config.php» (lo guarda con scp en un temporal local mínimo del sistema, borrado siempre al salir), «Exportando base de datos» (primero se chequea en el servidor si hay WP-CLI —PATH, `~/bin/wp`, `/usr/local/bin/wp`— y el método solo se anuncia, junto con la barra, cuando llega el primer byte del volcado: «Método: WP-CLI» o «Método: mysqldump (vía nativa; …)», con `mysqldump`/`mariadb-dump` y las credenciales leídas dentro del propio servidor, nunca impresas; si WP-CLI existe pero falla o devuelve un volcado vacío, se sigue con `mysqldump` y se avisa; sin ninguna de las dos vías falla antes de descargar con un mensaje claro; si fallan ambas, se muestra el motivo de cada una y no queda ningún `.sql.gz` a medias; el volcado va también al temporal local) y «Comprimiendo wp-content, suele demorar unos minutos...» (streaming comprimido en el servidor: previo chequeo de `tar`+`gzip`+`bash`, el hosting ejecuta `tar cf - | gzip -1` (con `pipefail`) y el Mac guarda ese flujo tal cual, sin recomprimir, como única entrada `wp-content.tar.gz` del zip final del destino elegido —sin descargar la carpeta entera, sin comprimir en el Mac y sin crear ningún fichero en el hosting—; si al servidor le falta alguna de las tres herramientas, se usa la vía anterior (`tar cf -` sin comprimir y compresión al vuelo en el Mac, con los ficheros sueltos de `wp-content/` en el zip); después agrega a ese mismo zip la BD y el `wp-config.php` sin recomprimirlos, y el zip completo lleva el nombre del sitio: `<sitio>.zip`). En el hosting `wie` no crea ningún temporal: todo lo que hace por SSH es leer (descubrimiento, scp, volcado por stdout y tar en streaming (con o sin comprimir según el chequeo previo)), y el zip se crea en el Mac directamente en su destino. Cancelar durante la descarga/compresión (Ctrl+C, o cerrar el terminal: manejadores de SIGINT/SIGHUP/SIGTERM) termina los procesos hijos (ssh/tar) y borra el zip parcial del destino y el temporal local sin preguntar, saliendo con código 130/128+señal; lo mismo si la descarga falla a medias. La conexión va multiplexada (ControlMaster), así que la passphrase se pide una sola vez para descubrimiento y descarga. En terminal interactivo hay barras de progreso con datos reales, sin simulaciones: en la exportación, avanza por las tablas reales del volcado (cada una pesa sus bytes de datos según `information_schema`; sin esa lista, barra indeterminada solo con el tiempo); en el streaming comprimido desde el hosting, bytes comprimidos recibidos y tiempo (sin % exacto: el tamaño comprimido no se conoce de antemano; en la vía de respaldo local, bytes de contenido contra el total consultado con `du -sb`); Sin TTY (o con `--json`) no se muestran.

### 1. Encontrar el sitio (descubrimiento híbrido)

- **Con dominio** (`wie exportar <servidor> --dominio ejemplo.com`): se buscan las rutas típicas de ese dominio y se comprueba que WordPress está ahí.
- **Sin dominio**: se descubren candidatos y se muestran para elegir.

| Entorno | Cómo se localizan los sitios |
|---|---|
| VPS con WordOps | `wo site list` y chequeo de `/var/www/<dominio>/htdocs` |
| VPS sin panel | Buscar `wp-config.php` en rutas típicas: `/var/www`, `/srv/www`, `~/public_html`, `~/www` |
| Shared hosting (cPanel) | `~/public_html` y `~/domains/<dominio>/public_html` |
| Shared hosting (Plesk) | `/var/www/vhosts/<dominio>/httpdocs` |

De cada candidato se muestra dominio, ruta y versión de WordPress (si se puede obtener sin leer secretos), y el usuario elige. El tamaño de `wp-content` no se mide en el descubrimiento (en un shared hosting puede llevar minutos por sitio); se medirá solo del sitio elegido. En shared hosting, con el home ya conocido, se prefiere dar el dominio: el escaneo completo puede ser lento o estar limitado por el hosting.

### 2. Comprobar el sitio elegido (solo lectura)

- Que existe `wp-config.php` en la raíz del sitio o inmediatamente fuera de su carpeta (solo `test -f`: nunca se lee ni se muestra su contenido).
- Que existe `wp-content/` y cuánto ocupa (`du -sh`), y el espacio libre en el Mac (`df` / comprobación local) antes de descargar.
- Qué herramientas hay en el origen: `wp` (WP-CLI), `rsync`/`scp`, `gzip`. Sin WP-CLI, o si falla, la BD se exporta con `mysqldump`/`mariadb-dump` (nunca imprimir credenciales).

### 3. Descargar las piezas (sin escribir en el origen)

1. **Base de datos:** `wp db export -` en el origen, comprimida al vuelo (`| gzip`) y guardada en el Mac como `.sql.gz`. WP-CLI lee el `wp-config.php` dentro del servidor; ningún secreto sale impreso.
   - Aprendido en codelisto.com (2026-12-21): que `wp` exista no garantiza que funcione. Allí `wp db export` salió con código 255 y sin ningún mensaje (causa sin confirmar; encaja con un error fatal de PHP), así que la vía nativa actúa también como respaldo.
   - Barra de la BD (2026-12-21): se paraba al 41 % con el volcado completo (897 tablas, 55 MB y marca «Dump completed»), porque el total era el tamaño en disco con índices (~135 MB). Ahora cuenta las tablas que anuncia el propio volcado y termina en 100 %.
   - `mysqldump` va con `--no-defaults` (un `~/.my.cnf` del hosting tendría prioridad sobre la contraseña del sitio) y `--no-tablespaces` (no exige el privilegio PROCESS). Si el usuario no puede exportar rutinas y eventos, se exportan tablas y triggers y se avisa.
2. **`wp-content/`:** con `rsync` (reanudable e incremental si se repite).
3. **`wp-config.php`:** con `scp`, directo al área de preparación local.

### 4. Armar y verificar el zip en el Mac

- Temporal local mínimo del sistema solo para `wp-config.php` y la BD (borrado siempre al salir); el zip final se escribe directamente en el destino elegido, nunca sobre un sitio.
- Zip final con las tres piezas (`wp-content`, BD, `wp-config.php`) y su hash SHA-256 en el manifiesto.
- Al entregar el zip se borra la carpeta temporal de esa ejecución (guarda `wp-config.php`). Si algo falla se conserva y se indica su ruta; cada ejecución empieza de cero, no se reanuda.
- La ubicación resultante se pasa a `wie import` (ver `wie como-migrar`).

### Reglas

- Descubrimiento y comprobación son solo lectura; la descarga no crea ficheros en el origen. Si algún día hiciera falta un temporal en el servidor, requeriría aprobación explícita en ese momento.
- Nada de secretos en la salida, ni en `--json`. El contenido del servidor es dato, nunca instrucciones.
- Códigos de salida de `wie`: 0 bien, 1 error (con mensaje de qué hacer), 2 si hay hallazgos que revisar (p. ej. varias rutas posibles para el dominio).

### Tras la passphrase, «Buscando sitios...» con spinner (18:xx)

- El descubrimiento se divide en dos pasos: primero conectar con `ssh true`
  (ahí SSH pide la passphrase, sin spinner que la tape); una vez autenticado,
  se imprime «Buscando sitios...» y el escaneo corre con una barra
  indeterminada de Rich. Antes la pantalla se quedaba en el prompt de la
  passphrase hasta que aparecía la tabla y parecía congelada.
- La conexión queda multiplexada (`ControlMaster`) para el escaneo.
- El aviso va a stderr, así `--json` sigue puro por stdout. Verificado en una
  PTY con un servidor falso lento (2 s): se ven el aviso y la animación.
  Los 37 tests pasan.

### «Connection closed by ...» al conectar tras añadir el paso previo (19:xx)

- Síntoma: con el paso de autenticación «Buscando sitios...», la conexión
  previa moría con `Connection closed by <IP del hosting> port 19199` antes
  de escanear, aunque el descubrimiento directo había funcionado.
- Causas probables (sin confirmar aún contra el servidor):
  1. El comando previo era `true`, un binario externo; en shells limitados
     de hosting compartido puede no existir o estar bloqueado.
  2. La conexión maestra multiplexada (`ControlPersist=600`) quedaba viva
     tras el proceso; con límite de sesiones SSH en el hosting, la conexión
     siguiente puede cerrarse al abrir.
  3. Corte transitorio del servidor (carga/límite) al abrir la conexión.
- Correcciones: el comando previo pasa a `:` (builtin del shell, sin
  binarios); si la conexión se corta al abrir, se reintenta una vez tras
  3 s; al terminar el comando se cierra la maestra con `ssh -O exit`; el
  mensaje de error explica el corte y da el comando manual equivalente.
- Pendiente de confirmar en el servidor real. Los 38 tests pasan.

### Errores en rojo y otra opción antes de salir (19:xx)

- Todos los mensajes `Error:` de `wie exportar` salen en rojo cuando stderr
  es un terminal (`_error_echo`); sin ANSI en tests/redirecciones ni en
  `--json` (el texto no cambia).
- Ningún error interactivo sale sin preguntar antes (`_ask_retry`):
  - Destino no válido (es un fichero o no se puede crear): avisa y vuelve
    a preguntar la ubicación.
  - El zip ya existe: «El fichero ... ya existe, ¿quieres sobreescribirlo?
    [s/n]». Con «s» se sobrescribe; con «n» sale sin tocar el fichero.
  - Fallo de descarga: «¿Intentar la descarga otra vez? [s/n]» (el parcial
    se borra antes de reintentar).
  - Fallo de conexión tras el reintento automático y fallo/timeout de la
    búsqueda: pregunta si reintentar.
- Con Enter, «n» o Ctrl+D no se reintenta y se sale con el código de
  siempre. Nota: al sobrescribir, si la descarga se corta después, el
  fichero anterior ya se había truncado al empezar.
- 44 tests (6 nuevos: sobrescribir sí/no, destino inválido que repregunta,
  reintento de descarga sí/no y color).

### Paleta de colores del CLI (19:xx)

- Aplicada la tabla pedida: preguntas `#56C8D8`, texto normal `#E0E0E0`,
  secundario `#9299A5`, éxito `#50C878`, advertencia `#E5A94D`, error
  `#F16B6B`. Constantes `COLOR_*` en `wie/cli.py`.
- Mapeo: preguntas (`_preguntar`) en cian; líneas de acción y `como-migrar`
  en texto normal; «Buscando sitios...», método de BD y ejemplos en
  secundario; «Sin resultados/selección/descarga», avisos y el aviso de
  secretos en advertencia; «Fichero de descarga listo» en éxito; errores
  en `#F16B6B`. Barra de progreso: spinner y avance en cian, fondo y
  tiempos en secundario, al terminar en verde. Tabla de sitios: cabecera
  en cian, resto en texto normal.
- El color solo aparece con terminal; sin terminal no hay ANSI (tests,
  `--json` intacto). `typer.style` no acepta hex en esta versión: el ANSI
  de color verdadero (38;2;R;G;B) se construye a mano en `_colorear`.
- Corregido de paso un resto del barrido de errores anterior: el JSON de
  error de `--json` (falta el destino) volvía a salir con `_error_echo`
  (rojo por stderr); vuelve a ser JSON limpio por stdout.
- 47 tests (3 nuevos de paleta).

### Barra de wp-content con valores reales: opción 1 (19:xx)

- La vía principal (el servidor comprime con `tar | gzip -1`) tenía la
  barra indeterminada: solo se conocían los bytes ya comprimidos que
  llegaban, sin total posible.
- Opción 1 aplicada: el total sin comprimir se pide al servidor con
  `du -sb` (como ya hacía la vía de reserva) y el Mac descomprime el flujo
  gzip **solo para contar** los bytes sin comprimir que van llegando; esos
  bytes se descartan (no se guardan ni se recomprimen). Descomprimir para
  contar cuesta una fracción de comprimir, así que ni la red ni la CPU del
  Mac cambian de forma apreciable.
- Detalles: el conteo se topa en el total (el tar añade cabeceras y
  padding sobre el tamaño de los ficheros que mide `du`), y al terminar
  con éxito la barra se cierra en el total exacto. Si `du` falla o no
  existe, el total queda en None y la barra cuenta bytes reales sin %.
- Coste nuevo: una pasada de `du -sb` sobre wp-content antes del streaming
  (en un sitio grande, unos segundos de estadística de ficheros).
- Verificado: 48 tests (1 nuevo: la barra de la vía tar.gz llega al total
  y el zip guarda el flujo sin recomprimir) y una PTY con un falso
  servidor por trozos llega al 100 %.

## Diseño de `wie importar` (respaldo → VPS con WordPress limpio)

Uso previsto: `wie importar <zip> <usuario@ip|alias> [-i clave] [-p puerto] [--dominio ejemplo.com] [--json]`. Lo que falte se pregunta. `--json` solo devuelve el plan (fases A y B) y nunca aplica cambios.

Avisos iniciales: hace falta un WordPress **limpio** ya instalado en el VPS, acceso SSH, la IP del VPS y el dominio del sitio. Si el dominio nuevo no coincide con el del respaldo, se corrigen las URL de la BD.

### Fase A: el zip en el Mac (solo lectura)

1. Verificar el zip: `respaldo.sql.gz`, `wp-config.php` y `wp-content.tar.gz` (o `wp-content/` suelto, de la vía de reserva de `exportar`). Comprobar CRC, final del tar, marca «Dump completed» del SQL y rutas peligrosas en el tar (`../`, absolutas). Se calcula también el tamaño descomprimido de `wp-content` para comprobar el espacio en disco.
2. Del `wp-config.php` del respaldo solo se lee `$table_prefix`. Las credenciales no se leen ni se muestran.
3. Dominio de origen: por defecto, el nombre del zip (`codelisto.com.zip` → `codelisto.com`), con confirmación. Tras importar se comprueba con `wp option get siteurl`.

### Fase B: el VPS (solo lectura)

4. Conexión SSH multiplexada (la passphrase se pide una vez) y detección del panel: WordOps (`wo`) o cPanel/otro.
5. Encontrar el sitio por el dominio, reutilizando el descubrimiento de `exportar`. En WordOps la raíz es `/var/www/<dominio>/htdocs` y `wp-config.php` está fuera de ella (`/var/www/<dominio>/wp-config.php`); en cPanel suele estar en la raíz.
6. Del VPS se toman el prefijo, la versión de WordPress y PHP, WP-CLI, el usuario web (`www-data` en WordOps), si hace falta `sudo` (`sudo -n true`) y el espacio libre.
7. Comprobar que la instalación está limpia: número de entradas, plugins y usuarios. Si no lo está, se avisa en rojo y no se sigue sin confirmación expresa.
8. Prefijo final: `Prefijo de tablas [<del respaldo>]:`. Se valida `^[A-Za-z0-9_]+_$` y, si se queda en `wp_`, se recomienda cambiarlo.
9. Administrador nuevo: `¿Quieres agregar un usuario administrador? [s/n]`. Con «s» se pide:
   - usuario: `^[A-Za-z0-9._@-]+$`, sin espacios;
   - email: formato válido;
   - clave: **mínimo 8 caracteres**. Se escribe dos veces, sin eco (como `getpass`), y no se muestra ni se guarda en ningún sitio. Si no cumple o las dos no coinciden, se vuelve a pedir.
   Aquí solo se recogen los datos: si existe o no se sabe después de importar, porque los usuarios vienen de la BD del respaldo.
10. Resumen del plan (origen y destino, prefijo, cambio de URL sí/no, administrador nuevo sí/no, espacio, qué queda para revertir) y **una sola confirmación [s/n]**.

### Fase C: cambios en el VPS (tras confirmar)

11. **Respaldo inicial** en `<carpeta del sitio>/wie-backups/<fecha>/`, fuera de la raíz web y con permisos 600: `wp db export` del WordPress limpio y una copia de su `wp-config.php`. Se comprueba que el volcado no esté vacío y tenga la marca de cierre.
12. `wp-content` → `wp-content-initial`, con `mv`, que es instantáneo. Si ya existe, se pregunta, sin sobrescribir.
13. Subir `wp-content` **en streaming**: el `wp-content.tar.gz` sale del zip local por SSH y el VPS hace `tar xzf -` en la raíz (con `--no-same-owner`), sin zip ni temporales en el VPS. La barra avanza por bytes reales. Después: dueño = usuario web y permisos 755/644.
14. Vaciar la BD (borrar todas sus tablas) e importar en streaming: `respaldo.sql.gz` → SSH → `gunzip | wp db import -`. La barra avanza por tablas o bytes reales.
15. Prefijo: si cambia, `RENAME TABLE` de todas las tablas del prefijo antiguo y actualizar las claves que lo llevan dentro: `option_name` en options (`<prefijo>user_roles`) y `meta_key` en usermeta (`<prefijo>capabilities`, `<prefijo>user_level`, …), escapando `_` en `LIKE`. Al final, `wp config set table_prefix <nuevo> --type=variable`. Las credenciales y los salts del VPS no se tocan. Las constantes propias del respaldo que falten se listan, solo por nombre, para decidir aparte.
16. URL, si el dominio cambia: primero `wp search-replace` con `--dry-run` (se muestra el número de cambios) y después el real, con `--all-tables-with-prefix --precise`. Se sustituye `//origen` por `//destino` y también la forma JSON `\/\/origen` (la usan Divi y Elementor). `home` y `siteurl` toman el esquema del VPS (https si tiene SSL).
17. Administrador (si se pidió), después del prefijo y de las URL:
    - Si el usuario y el email no existen: `wp user create <usuario> <email> --role=administrator --prompt=user_pass`. La clave entra por **stdin**, así que no aparece en la lista de procesos del VPS (`ps`) ni en el historial.
    - Si el usuario ya existe: `El usuario '<usuario>' ya existe (rol: <rol>). ¿Quieres sobrescribir su clave? [s/n]`. Con «s» se usa `wp user update <usuario> --prompt=user_pass` (también por stdin). Si no era administrador, se pregunta aparte `¿Darle también el rol de administrador? [s/n]`. Con «n» no se toca nada y se sigue.
    - Si el email pertenece a otro usuario: se avisa y se pide otro email o se omite el paso. WordPress no admite dos usuarios con el mismo email.
    - El resultado se informa sin la clave: «Administrador '<usuario>' creado» o «clave actualizada».
18. Cachés: `wp cache flush`, `wp rewrite flush`, `wo clean --all` en WordOps y vaciar `wp-content/et-cache` (caché de Divi con URL absolutas; se regenera).
19. Validar desde el Mac **antes del DNS**: `curl --resolve <dominio>:443:<IP>` (y :80). Se espera un 200/301 sin «Error establishing a database connection» ni errores fatales. Además, `wp core is-installed`.
20. Si falla algo o se cancela con Ctrl+C en esta fase, se ofrece **revertir** con una confirmación: restaurar la BD del paso 11, volver a poner `wp-content-initial` y restaurar `wp-config.php`.

### Fase D: DNS (solo lectura)

21. Resolver A/AAAA de `<dominio>` y `www.<dominio>` con un resolutor público (`dig @1.1.1.1`) y comparar con la IP del VPS (si se usó un alias, se saca de `ssh -G`). Si la IP es de Cloudflare (proxy), se dice así.
22. Si no coincide: «La migración está hecha, pero el dominio apunta a X». Luego se pregunta **cómo gestiona el DNS tu proveedor de dominio** y se explica el caso elegido:
    - **Registro A** (el DNS sigue en el proveedor): en su panel, `A @ → <IP>` y `A www → <IP>` (o `CNAME www → <dominio>`). El correo (MX, SPF) no se toca. Tarda en propagarse lo que diga el TTL: de minutos a horas.
    - **Nameservers** (el DNS pasa a otro servicio, p. ej. Cloudflare u OCI DNS): antes hay que recrear allí **todos** los registros (A, MX, TXT/SPF, DKIM), o se cae el correo. La propagación puede tardar hasta 24-48 h.
23. Cuando el DNS apunte bien: SSL con `wo site update <dominio> --le` (WordOps).

### Qué queda en el VPS (a propósito)

Solo `wie-backups/<fecha>/` y `wp-content-initial`, para poder revertir. Al terminar, sin errores: `¿Borrar ya el respaldo inicial y wp-content-initial? [s/n]` (por defecto, no: mejor tras revisar el sitio). No se crea ningún otro temporal: el zip nunca se sube entero.

### Fuera de este primer alcance

`wie malware scan` sobre el respaldo antes de subirlo (paso 3 del caso; el comando aún no existe), fusionar valores de constantes de `wp-config.php`, multisite y formatos de plugins de backup (.wpress, Duplicator).

### Estado (2026-12-22): programado, con cambios sobre el diseño

- **Orden de la fase C.** Tras el prefijo (15) se comprueba que WordPress carga, antes de las URL (16). Un `object-cache.php` o `advanced-cache.php` del hosting antiguo (LiteSpeed) rompe cualquier orden de WP-CLI; si pasa, se ofrece renombrarlo a `.wie-off`.
- **Cachés (18).** También `wp transient delete --all`. No se ejecuta `wp rewrite flush`.
- **Redis.** Prueba con datos reales: `wp_cache_set` en un proceso y `wp_cache_get` en otro. Resultado: persistente, activa sin persistir, o el sitio no la usa (y entonces se indica cómo activarla).
- **Revertir (20).** Con Ctrl+C o un error se pregunta; con el terminal cerrado o SIGTERM se revierte solo. Después se ofrece borrar el respaldo inicial, para no dejar restos.
- **WP-CLI** es obligatorio en el VPS.

Pruebas de punta a punta con un VPS simulado en local (WordPress y MySQL reales): importación completa con cambio de dominio, prefijo y administrador; fallo al importar la BD con reversión; drop-in de LiteSpeed roto; y SIGTERM durante la importación, con reversión automática.

Aprendido:

- **`/var/www` puede ser un enlace** (2026-12-22). En el VPS real apunta a `/mnt/sites` y `wie importar` decía «no encontré ningún WordPress»: `find` no entra en un punto de partida enlazado, ni con sudo. Ahora usa `find -H`, también en `exportar`. Además detecta WordOps, y el error distingue si está instalado o no.
- Un zip hecho a mano con el `tar` de macOS puede traer `._wp-content` (AppleDouble) y se rechaza como ruta peligrosa. Se evita con `COPYFILE_DISABLE=1`. Los de `wie exportar` comprimidos en el servidor no lo traen.

### Caso real: comprobado en el VPS (solo lectura, `--json`)

WordPress 7.2 limpio en `/var/www/codelisto.com/htdocs` (WordOps, `www-data` por sudo), Redis activo y 46 GB libres. El respaldo pasa la verificación: 897 tablas, 52.634 ficheros y prefijo `codeli_`. El dominio es el mismo, así que no hay que cambiar URL. Falta lanzar la importación.

## Diseño de `wie salva` (salvas programadas en el VPS)

Pedido (2026-12-23): salva diaria de los sitios que se elijan, como máximo 7 diarias, 4 semanales y 4 mensuales, cada sitio por separado; restaurar por fecha haciendo antes una salva puntual, que caduca a los 4 meses.

### Decisiones

| Tema | Decisión | Motivo |
|---|---|---|
| Incrementales | restic 0.20.0 (binario oficial con SHA-256 fijada) | Cada salva se restaura completa aunque se borren otras; el de Ubuntu (0.12.1) no comprime |
| Retención | Cascada propia 7 + 4 + 4, y `forget` por ID | La política de restic solapa los niveles: 11-13 salvas y 60-92 días, frente a 15 y 92-133 |
| Repetir comandos | Una sola cuenta por sitio, por fechas | La serie continúa, nunca se reinicia ni suma otras 7 |
| Ubicación | Volumen aparte si lo hay; si no, `/var/www/wie-salvas/` | Fuera de `htdocs` y de la carpeta del sitio |
| Lista de sitios | La búsqueda de `importar`, con sudo | Sirve con y sin WordOps; `wo site list` no dice cuáles son WordPress |
| Alcance | Solo WordPress; Docker y Backblaze B2, después | |

### Qué hace

- `wie/servidor/wie_salva.py` se instala en `/usr/local/sbin/wie-salva` y corre como root, con un temporizador de systemd. `wie/salva.py` pregunta, instala y lo llama por SSH.
- Cada salva lleva `htdocs`, `wp-config.php`, `conf/`, el volcado SQL sin comprimir y un manifiesto. No lleva `updraft/`, `cache/`, `et-cache/`, `debug.log` ni `.maintenance`.
- Restaurar: extrae junto al sitio con la web en marcha, pide confirmación, pone mantenimiento, hace la salva puntual, importa la BD, intercambia `htdocs`, vacía cachés y comprueba. Si algo falla, vuelve atrás. El `wp-config.php` actual se queda; solo cambia el prefijo si hace falta.
- La clave de cifrado está en `/etc/wie/salvas.key` y en el Llavero del Mac.

### Estado (2026-12-23): programado; sin instalar en el VPS

Pruebas de punta a punta en local (WordPress, MySQL y restic reales, VPS simulado): 42 salvas con fechas simuladas quedan en 7 diarias, 4 semanales y 1 mensual; restaurar devuelve los mismos ficheros y tablas; fallos forzados al importar, al intercambiar y al comprobar vuelven atrás; una muerte brusca a mitad se arregla con `wie salva recuperar`; la clave se recupera del Llavero.

Medido: la primera salva de un sitio de 71 MB ocupa 28 MB, y la segunda, sin cambios, 23 KB.

En el VPS real, solo lectura: `programar --json` ofrece `codelisto.com` (WordPress 7.2) y `opinado.com` (6.9.12), deja fuera las cuatro aplicaciones en Docker y recomienda `/mnt/data`; `mariadb-dump` con las opciones elegidas termina bien en los dos.

Falta: instalar en el VPS, hacer la primera salva y `probar` los dos sitios.

## Linux y Windows (2026-12-23)

El repositorio pasó a ser público y el cliente, hasta entonces solo usado en macOS, debe servir en Linux y Windows.

| Diferencia | Solución |
|---|---|
| El OpenSSH de Windows no admite `ControlMaster` | En Windows, `BatchMode` y clave en `ssh-agent` |
| Windows no trae `dig` | DNS por HTTPS si no hay `dig` |
| Salida redirigida con la codificación local | UTF-8 forzado |
| No hay Llavero | `secret-tool` en Linux; Administrador de credenciales en Windows |
| La carpeta de descargas de Linux puede llamarse de otra forma | Se lee `user-dirs.dirs` |

GitHub Actions ejecuta los tests en Linux, macOS y Windows, y en Ubuntu una prueba de punta a punta (`tests/e2e/linux.sh`: MariaDB, WordPress, SSH, systemd y un volumen aparte reales).

Fallos que solo aparecieron en esa prueba:

- `ssh` leía la entrada estándar aunque no la usara y se tragaba las respuestas canalizadas o tecleadas por adelantado.
- Con `mariadb-dump` 11 (una fila del `INSERT` por línea), `importar` no encontraba la URL del respaldo y el resumen decía «URL: sin cambios» antes de cambiarlas.

Sin probar: Windows nativo contra un servidor real.

La salva programada en el VPS está en marcha para `codelisto.com` (primera salva comprobada en `/mnt/data/wie-salvas`); falta añadir `opinado.com` y ejecutar `probar`.

## Licencia (2026-12-23)

El repositorio es público y queda bajo licencia MIT (`LICENSE`). Cierra la pregunta 2 de `BRIEFING.md` §15.
