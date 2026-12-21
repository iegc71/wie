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
  previa moría con `Connection closed by 216.183.246.223 port 19199` antes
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
