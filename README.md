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
| `wie como-migrar` | Explica, paso a paso, cómo preparar a mano el respaldo (wp-config.php + wp-content + base de datos) y cómo entregarlo a `wie import`. |
| `wie exportar <servidor>` | Descubre por SSH los WordPress de un servidor, eliges uno y descarga su respaldo en un zip con el nombre del sitio. |

Pendiente (en planificación, ver BRIEFING.md): `wie import`, `wie scan`,
`wie malware scan` y `wie check-dns`.

## Instalación

Requisitos: Python 3.11+ y [uv](https://docs.astral.sh/uv/). Para
`wie exportar` hacen falta además OpenSSH (`ssh`/`scp`) en el Mac con el que
ejecutes; en el servidor, WP-CLI es opcional (hay vía nativa con `mysqldump`).

En el entorno de desarrollo del proyecto:

```bash
uv venv .venv
source .venv/bin/activate
uv pip install -e ".[dev]"
wie --version
```

Instalación global como herramienta:

```bash
uv tool install -e .
wie help
```

## `wie como-migrar`

Imprime la guía para preparar el respaldo antes de importar un sitio:
dónde suele estar `wp-config.php` (en la raíz del sitio o justo fuera de la
carpeta pública), comprimir `wp-content` una sola vez como carpeta completa,
exportar la base de datos y juntar las tres piezas en un único zip con el
nombre del sitio. Con `--json` devuelve la misma guía en JSON estable.

```bash
wie como-migrar
wie como-migrar --json
```

## `wie exportar`

Descarga el respaldo de un sitio WordPress desde un servidor con SSH
(shared hosting o VPS), sin tener que dar el dominio de antemano:

```bash
wie exportar usuario@mi-servidor -i ~/.ssh/mi-clave.key -p 19199
wie exportar mi-alias-ssh            # alias de ~/.ssh/config
wie exportar usuario@mi-servidor --json   # solo descubrimiento, en JSON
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

Códigos de salida: `0` bien, `1` error, `2` hallazgos o nada que hacer
(sin selección, sin resultados, cancelado antes de descargar).

## Principios

- **Solo lectura** salvo comandos con `--apply` (cuando existan). Nunca se
  escribe en el sitio origen.
- Nada se borra: «limpiar» consiste en no copiar algo al sitio reconstruido.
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

Estructura: el código vive en [wie/cli.py](wie/cli.py). Los paquetes
`wie/inspectors`, `wie/site`, `wie/report`, `wie/rebuild`, `wie/compare` y
`wie/knowledge` son la estructura prevista por el briefing (§6) y están
todavía vacíos; cada inspector será independiente y tendrá sus tests.

Documentación del proyecto:

| Fichero | Contenido |
|---|---|
| [BRIEFING.md](BRIEFING.md) | Briefing completo: contexto, alcance, decisiones y hoja de ruta (§24). |
| [docs/caso-01.md](docs/caso-01.md) | Caso real en curso (migración a VPS con WordOps) paso a paso, con su «Lista para el CLI». |
| [AGENTS.md](AGENTS.md) | Reglas para asistentes de IA que trabajen en este repo. |
