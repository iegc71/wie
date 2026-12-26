"""`wie import`: lleva el zip de `wie export` a un VPS con WordPress limpio.

Fases (ver docs/caso-01.md, «Diseño de `wie importar`»):
A. Comprobar el zip en el Mac (solo lectura).
B. Comprobar el VPS por SSH (solo lectura) y preguntar prefijo y administrador.
C. Tras UNA confirmación: respaldo inicial, sustituir wp-content y la BD,
   prefijo, URL, administrador, cachés y Redis. Si falla o se cancela, se
   ofrece revertir al estado inicial.
D. Validar el sitio contra la IP y comprobar el DNS (solo lectura).

Reglas: nada de secretos en pantalla (del wp-config.php solo se lee
`$table_prefix`; la clave del administrador viaja por stdin), nada de
temporales en el VPS (wp-content y la BD se suben en streaming) y el
contenido del sitio es dato, nunca instrucciones.
"""

from __future__ import annotations

import ipaddress
import json
import posixpath
import re
import secrets
import shlex
import signal
import socket
import subprocess
import tarfile
import tempfile
import time
import zipfile
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

import typer

from wie.cli import (
    COLOR_PREGUNTA,
    _SSH_TARGET_RE,
    _ask_retry,
    _aviso_echo,
    _close_control_master,
    _colorear,
    _error_echo,
    _exact_candidate,
    _exito_echo,
    _make_progress,
    _parse_exportar_candidates,
    _preguntar,
    _secundario_echo,
    _ssh_options,
    _suggest_candidate,
    _texto_echo,
    app,
)
from wie import finding  # el módulo: puede estar aún a medio importar
from wie.domain import (  # noqa: F401
    _CLOUDFLARE_V4,
    _es_cloudflare,
    _evaluar_dns,
    _explicar_dns,
    _resolver,
    _resolver_https,
)
from wie.plataforma import consejo_conexion


class _ImportarError(Exception):
    """Fallo de la importación; el mensaje dice qué ha pasado y qué hacer."""


class _ComoRoot(_ImportarError):
    """WordPress acabaría ejecutándose como root. Buscando entre sitios, no se salta."""


class _Interrumpido(Exception):
    """Cierre del terminal (SIGHUP) o SIGTERM durante los cambios en el VPS."""

    def __init__(self, signum: int) -> None:
        super().__init__(f"señal {signum}")
        self.signum = signum


_SI = {"s", "si", "sí", "y", "yes"}
_PREFIJO_LINEA_RE = re.compile(r"""^\s*\$table_prefix\s*=\s*(['"])([A-Za-z0-9_]*)\1\s*;""")
_PREFIJO_VALIDO_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,18}_$")
_DOMINIO_RE = re.compile(
    r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,63}$"
)
_USUARIO_RE = re.compile(r"^[A-Za-z0-9._@-]{1,60}$")
_EMAIL_RE = re.compile(r"^[^@\s'\"]+@[^@\s'\"]+\.[^@\s'\"]+$")
_CLAVE_MINIMA = 8
_WP_RAPIDO = "--skip-plugins --skip-themes"

def _si(pregunta: str, default: str = "n") -> bool:
    """Pregunta [s/n]; Ctrl+D cuenta como la respuesta por defecto."""
    try:
        respuesta = _preguntar(pregunta, default=default, show_default=False)
    except typer.Abort:
        respuesta = default
    return respuesta.strip().lower() in _SI


def _humano(n: int) -> str:
    valor = float(n)
    for unidad in ("B", "KB", "MB", "GB"):
        if valor < 1024:
            return f"{valor:.0f} {unidad}" if unidad == "B" else f"{valor:.1f} {unidad}"
        valor /= 1024
    return f"{valor:.1f} TB"


# ---------------------------------------------------------------------------
# Fase A: el zip en el Mac (solo lectura)
# ---------------------------------------------------------------------------


def _leer_prefijo(config: bytes) -> str | None:
    """Solo la línea de `$table_prefix`: el resto del wp-config.php ni se mira."""
    for linea in config.decode("utf-8", "replace").splitlines():
        m = _PREFIJO_LINEA_RE.match(linea)
        if m:
            return m.group(2)
    return None


class _Contador:
    """Envuelve un fichero de lectura y avisa de cada bloque leído (para la barra)."""

    def __init__(self, raw, aviso: Callable[[int], None] | None) -> None:
        self.raw = raw
        self.aviso = aviso

    def read(self, n: int = -1) -> bytes:
        data = self.raw.read(n)
        if data and self.aviso is not None:
            self.aviso(len(data))
        return data


class _Gunzip:
    """Descompresor gzip en streaming que comprueba el final (CRC y tamaño).

    tarfile en modo `r|gz` no detecta un .tar.gz cortado justo entre dos
    miembros; zlib con wbits=31 sí valida el trailer del gzip, y `eof`
    dice si llegó entero. Admite gzip de varios miembros.
    """

    def __init__(self, raw) -> None:
        self.raw = raw
        self.d = zlib.decompressobj(31)
        self.buf = bytearray()
        self.fin = False

    def _llenar(self) -> None:
        chunk = self.raw.read(1 << 16)
        if not chunk:
            self.fin = True
            if not self.d.eof:
                raise _ImportarError(
                    "el respaldo tiene un .gz cortado (falta su final). "
                    "Vuelve a exportar con `wie export`."
                )
            return
        while chunk:
            if self.d.eof:
                self.d = zlib.decompressobj(31)
            self.buf += self.d.decompress(chunk)
            chunk = self.d.unused_data if self.d.eof else b""

    def read(self, n: int = -1) -> bytes:
        while not self.fin and (n is None or n < 0 or len(self.buf) < n):
            self._llenar()
        if n is None or n < 0:
            n = len(self.buf)
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out


class _Lineas:
    """Líneas de un fichero binario en streaming."""

    def __init__(self, fuente) -> None:
        self.fuente = fuente

    def __iter__(self):
        resto = b""
        while True:
            chunk = self.fuente.read(1 << 16)
            if not chunk:
                break
            resto += chunk
            *lineas, resto = resto.split(b"\n")
            for linea in lineas:
                yield linea + b"\n"
        if resto:
            yield resto


def _ruta_segura(nombre: str) -> bool:
    """¿La ruta queda dentro de wp-content/ (sin absolutas ni `..`)?"""
    if not nombre or nombre.startswith("/") or "\\" in nombre:
        return False
    partes = [p for p in nombre.split("/") if p not in ("", ".")]
    return bool(partes) and partes[0] == "wp-content" and ".." not in partes


def _comprobar_miembro(m: tarfile.TarInfo) -> None:
    if not _ruta_segura(m.name):
        raise _ImportarError(
            f"el respaldo contiene una ruta peligrosa o fuera de wp-content: '{m.name}'. "
            "No se importa nada."
        )
    if m.issym():
        destino = posixpath.normpath(posixpath.join(posixpath.dirname(m.name), m.linkname))
        if m.linkname.startswith("/") or not _ruta_segura(destino):
            raise _ImportarError(
                f"el enlace simbólico '{m.name}' apunta fuera de wp-content ('{m.linkname}'). "
                "No se importa nada."
            )
    elif m.islnk():
        if not _ruta_segura(m.linkname):
            raise _ImportarError(
                f"el enlace '{m.name}' apunta fuera de wp-content. No se importa nada."
            )
    elif not (m.isfile() or m.isdir()):
        raise _ImportarError(
            f"el respaldo contiene un fichero especial (dispositivo o FIFO): '{m.name}'. "
            "No se importa nada."
        )


@dataclass
class Respaldo:
    """Lo que se sabe del zip tras comprobarlo (sin secretos)."""

    zip_path: Path
    sql_member: str
    sql_gz: bool
    sql_bytes: int
    tables: list[str]
    prefix: str
    site_url: str | None
    wp_content_member: str | None  # "wp-content.tar.gz" o None si va suelto
    wp_content_files: int
    wp_content_bytes: int
    upload_bytes: int  # bytes que se enviarán al VPS


_CREATE_RE = re.compile(rb"^CREATE TABLE (?:IF NOT EXISTS )?`((?:[^`]|``)+)`")
_SITEURL_RE = re.compile(rb"\(\d+,'siteurl','((?:[^'\\]|\\.)*)'")


def _escanear_sql(zf: zipfile.ZipFile, info: zipfile.ZipInfo, prefix: str, aviso):
    """Tablas, URL del sitio y marca de cierre del volcado, sin mostrar nada de él."""
    tablas: list[str] = []
    site_url: str | None = None
    total = 0
    ultima = b""
    en_opciones = False  # mariadb-dump 11 reparte las filas del INSERT en varias líneas
    insert_options = b"INSERT INTO `" + prefix.encode() + b"options`"
    with zf.open(info) as raw:
        fuente = _Contador(raw, aviso)
        lector = _Lineas(_Gunzip(fuente) if info.filename.endswith(".gz") else fuente)
        for linea in lector:
            total += len(linea)
            if linea.startswith(b"CREATE TABLE"):
                m = _CREATE_RE.match(linea)
                if m:
                    tablas.append(m.group(1).replace(b"``", b"`").decode("utf-8", "replace"))
            elif site_url is None and (en_opciones or linea.startswith(insert_options)):
                en_opciones = not linea.rstrip().endswith(b";")
                m = _SITEURL_RE.search(linea)
                if m:
                    site_url = re.sub(rb"\\(.)", rb"\1", m.group(1)).decode("utf-8", "replace")
            if linea.strip():
                ultima = linea
        while raw.read(1 << 20):  # hasta el final: zipfile comprueba el CRC
            pass
    return tablas, site_url, total, ultima.startswith(b"-- Dump completed")


def _verificar_respaldo(zip_path: Path, progress=None) -> Respaldo:
    """Comprueba el zip de `wie export` de punta a punta (CRC, gzip, tar y SQL)."""
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise _ImportarError(f"'{zip_path}' no es un zip válido ({exc}).") from exc
    try:
        with zf:
            infos = zf.infolist()
            nombres = {i.filename for i in infos}
            raiz = [i for i in infos if "/" not in i.filename]
            sqls = [i for i in raiz if i.filename.endswith((".sql.gz", ".sql"))]
            if len(sqls) != 1:
                raise _ImportarError(
                    "el zip debe tener una sola base de datos (.sql o .sql.gz) en su raíz; "
                    f"tiene {len(sqls)}. Usa el zip que crea `wie export`."
                )
            if "wp-config.php" not in nombres:
                raise _ImportarError("al zip le falta wp-config.php. Usa el zip que crea `wie export`.")
            tar_info = zf.getinfo("wp-content.tar.gz") if "wp-content.tar.gz" in nombres else None
            sueltos = [i for i in infos if i.filename.startswith("wp-content/")]
            if tar_info is None and not sueltos:
                raise _ImportarError(
                    "al zip le falta wp-content (ni wp-content.tar.gz ni la carpeta wp-content/)."
                )
            prefix = _leer_prefijo(zf.read("wp-config.php"))
            if not prefix:
                raise _ImportarError("no se encontró $table_prefix en el wp-config.php del respaldo.")

            sql_info = sqls[0]
            trabajo = sql_info.file_size + (
                tar_info.file_size if tar_info else sum(i.file_size for i in sueltos)
            )
            aviso = None
            if progress is not None:
                tarea = progress.add_task("Comprobando respaldo", total=trabajo or None)

                def aviso(n: int) -> None:
                    progress.update(tarea, advance=n)

            tablas, site_url, sql_bytes, completo = _escanear_sql(zf, sql_info, prefix, aviso)
            if not completo:
                raise _ImportarError(
                    "la base de datos del respaldo está incompleta (falta la marca "
                    "«Dump completed» del final). Vuelve a exportar."
                )
            if f"{prefix}options" not in tablas:
                raise _ImportarError(
                    f"el SQL no tiene la tabla {prefix}options: el prefijo del "
                    f"wp-config.php del respaldo ('{prefix}') no coincide con sus tablas."
                )

            ficheros = 0
            contenido = 0
            if tar_info is not None:
                with zf.open(tar_info) as raw:
                    gz = _Gunzip(_Contador(raw, aviso))
                    try:
                        with tarfile.open(fileobj=gz, mode="r|") as tar:
                            for m in tar:
                                _comprobar_miembro(m)
                                if m.isfile():
                                    ficheros += 1
                                    contenido += m.size
                    except tarfile.TarError as exc:
                        raise _ImportarError(
                            f"el wp-content.tar.gz del respaldo está dañado ({exc})."
                        ) from exc
                    while gz.read(1 << 20):
                        pass
                upload = tar_info.file_size
            else:
                for i in sueltos:
                    if not _ruta_segura(i.filename):
                        raise _ImportarError(
                            f"el respaldo contiene una ruta peligrosa: '{i.filename}'. No se importa nada."
                        )
                    if i.is_dir():
                        continue
                    with zf.open(i) as raw:
                        while True:
                            chunk = raw.read(1 << 20)
                            if not chunk:
                                break
                            if aviso:
                                aviso(len(chunk))
                    ficheros += 1
                    contenido += i.file_size
                upload = contenido
            return Respaldo(
                zip_path=zip_path,
                sql_member=sql_info.filename,
                sql_gz=sql_info.filename.endswith(".gz"),
                sql_bytes=sql_bytes,
                tables=tablas,
                prefix=prefix,
                site_url=site_url,
                wp_content_member=tar_info.filename if tar_info else None,
                wp_content_files=ficheros,
                wp_content_bytes=contenido,
                upload_bytes=upload,
            )
    except _ImportarError:
        raise
    except (zipfile.BadZipFile, EOFError, OSError, zlib.error) as exc:
        raise _ImportarError(
            f"el respaldo está dañado ({exc}). Vuelve a exportar con `wie export`."
        ) from exc


# ---------------------------------------------------------------------------
# Fase B: el VPS por SSH
# ---------------------------------------------------------------------------

# Busca WordPress bajo el home del usuario SSH, /var/www (WordOps, Plesk) y
# /home (cPanel). Nunca lee wp-config.php: solo comprueba que existe.
# `find -H`: en algunos VPS /var/www es un enlace a otro disco (/mnt/sites) y
# sin -H find no entra. Emite además WORDOPS si `wo` está instalado.
_DESCUBRIR_SCRIPT = r"""
command -v wo >/dev/null 2>&1 && echo WORDOPS
for base in "$HOME" /var/www /home; do
  [ -d "$base" ] || continue
  find -H "$base" -maxdepth 4 \( -path "$HOME/mail" -o -path "$HOME/.cache" -o -name wp-content \) -prune \
    -o -type f -name wp-config.php -print 2>/dev/null
done | sort -u | head -n 100 | while IFS= read -r cfg; do
  dir=$(dirname "$cfg")
  root=""
  if [ -d "$dir/wp-content" ]; then
    root="$dir"
  else
    for sub in "$dir"/*/; do
      if [ -d "$sub/wp-content" ] && [ -f "$sub/wp-includes/version.php" ]; then
        root=${sub%/}
        break
      fi
    done
  fi
  [ -n "$root" ] || continue
  ver=$(awk -F "'" '/\$wp_version =/{print $2; exit}' "$root/wp-includes/version.php" 2>/dev/null)
  printf 'CANDIDATE\t%s\t%s\t%s\n' "$root" "$cfg" "$ver"
done
"""

# Como el usuario SSH: quién es el dueño del sitio y si se puede actuar como él.
_PERMISOS_SCRIPT = r"""
owner=$(stat -c %U "$R" 2>/dev/null)
group=$(stat -c %G "$R" 2>/dev/null)
me=$(id -un)
sudo_owner=no
if [ -n "$owner" ] && [ "$me" != "$owner" ] && command -v sudo >/dev/null 2>&1 \
   && sudo -n -u "$owner" true >/dev/null 2>&1; then
  sudo_owner=yes
fi
sudo_root=no
if [ "$me" = root ]; then
  sudo_root=yes
elif command -v sudo >/dev/null 2>&1 && sudo -n true >/dev/null 2>&1; then
  sudo_root=yes
fi
wo=no
command -v wo >/dev/null 2>&1 && wo=yes
redis=no
command -v redis-cli >/dev/null 2>&1 && [ "$(redis-cli ping 2>/dev/null)" = PONG ] && redis=yes
printf 'WIE\towner\t%s\nWIE\tgroup\t%s\nWIE\tme\t%s\nWIE\tsudo_owner\t%s\nWIE\tsudo_root\t%s\nWIE\two\t%s\nWIE\tredis\t%s\n' \
  "$owner" "$group" "$me" "$sudo_owner" "$sudo_root" "$wo" "$redis"
"""

# Solo con `sin_root`, como el usuario SSH: con qué se actuaría como el dueño (O).
_DUENO_SCRIPT = r"""
printf 'WIE\tuid\t%s\n' "$(id -u -- "$O" 2>/dev/null)"
printf 'WIE\thome\t%s\n' "$(getent passwd "$O" 2>/dev/null | cut -d: -f6)"
if command -v runuser >/dev/null 2>&1; then printf 'WIE\trunuser\tyes\n'; fi
"""

# Como el dueño del sitio: WP-CLI, prefijo, contenido, espacio y herramientas.
_INFO_SCRIPT = r"""
wpbin=""
for c in wp "$HOME/bin/wp" /usr/local/bin/wp /usr/bin/wp; do
  if [ "$c" = wp ]; then
    if command -v wp >/dev/null 2>&1; then wpbin=$(command -v wp); break; fi
  elif [ -x "$c" ]; then
    wpbin=$c; break
  fi
done
printf 'WIE\twpbin\t%s\n' "$wpbin"
printf 'WIE\thome_dir\t%s\n' "$HOME"
line=$(grep -E '^[[:space:]]*\$table_prefix' "$CFG" 2>/dev/null | head -n 1)
printf 'WIE\tprefix_line\t%s\n' "$line"
printf 'WIE\tfree_kb\t%s\n' "$(df -Pk "$R" 2>/dev/null | awk 'NR==2{print $4}')"
[ -e "$R/wp-content-initial" ] && printf 'WIE\tinitial_exists\tyes\n'
command -v tar >/dev/null 2>&1 && command -v gzip >/dev/null 2>&1 && printf 'WIE\ttar_gzip\tyes\n'
[ -w "$R" ] && printf 'WIE\troot_writable\tyes\n'
[ -w "$CFG" ] && printf 'WIE\tconfig_writable\tyes\n'
[ -f "$R/wp-content/object-cache.php" ] && printf 'WIE\tvps_object_cache\tyes\n'
if [ -n "$wpbin" ]; then
  wpi() { $WIE_LIMITE "$wpbin" --path="$R" $ALLOWROOT --skip-plugins --skip-themes "$@" 2>/dev/null; }
  printf 'WIE\twp_version\t%s\n' "$(wpi core version)"
  printf 'WIE\thome\t%s\n' "$(wpi option get home)"
  printf 'WIE\tposts\t%s\n' "$(wpi post list --post_type=post,page --post_status=any --format=count)"
  printf 'WIE\tusers\t%s\n' "$(wpi user list --format=count)"
  printf 'WIE\tphp\t%s\n' "$(php -r 'echo PHP_VERSION;' 2>/dev/null)"
fi
"""


def _parse_claves(salida: str) -> dict[str, str]:
    datos: dict[str, str] = {}
    for linea in salida.splitlines():
        partes = linea.split("\t", 2)
        if len(partes) == 3 and partes[0] == "WIE":
            datos[partes[1]] = partes[2].strip()
    return datos


def _detalle(r: subprocess.CompletedProcess) -> str:
    """Motivo del fallo: la línea del error real si la hay, si no las últimas.

    WP-CLI añade tras un error fatal un pie genérico («This error may have
    been caused by a theme or plugin…») que ocultaría la causa.
    """
    lineas = [
        l.strip()
        for l in ((r.stderr or "") + "\n" + (r.stdout or "")).splitlines()
        if l.strip()
    ]
    if not lineas:
        return f"código {r.returncode}, sin mensaje"
    reales = [l for l in lineas if re.search(r"(Fatal error|Uncaught|^Error:|ERROR \d+)", l)]
    return f"código {r.returncode}: " + " | ".join((reales or lineas)[-3:])


class _Remoto:
    """Ejecuta scripts en el VPS por la conexión SSH multiplexada.

    `modo` decide cómo se actúa sobre el sitio: «directo» (el usuario SSH es
    el dueño), «sudo» (sudo -n -u <dueño>), «root» (como root con
    --allow-root y chown al final; solo `import`) o «runuser» (entrando como
    root, como el dueño). Los scripts de sitio llevan una cabecera con R
    (raíz), CFG (wp-config.php), WPBIN y la función `wpx`.
    """

    def __init__(self, servidor: str, ssh_opts: list[str]) -> None:
        self.servidor = servidor
        self.ssh_opts = ssh_opts
        self.modo = "directo"
        self.me = ""  # usuario conectado
        self.owner = ""
        self.group = ""
        self.home = ""  # carpeta personal del dueño; solo en modo «runuser»
        self.root = ""
        self.cfg = ""
        self.wpbin = ""

    def _comando(self, script: str, como_dueno: bool) -> list[str]:
        if como_dueno and self.modo == "sudo":
            remoto = f"sudo -n -u {shlex.quote(self.owner)} -H sh -c {shlex.quote(script)}"
        elif como_dueno and self.modo == "runuser":
            # `runuser -u` conserva el HOME de root y la carpeta desde la que se llama.
            dentro = f"export HOME={shlex.quote(self.home)}\ncd /\n{script}"
            remoto = f"runuser -u {shlex.quote(self.owner)} -- sh -c {shlex.quote(dentro)}"
        else:
            remoto = f"sh -c {shlex.quote(script)}"
        return ["ssh", *self.ssh_opts, "--", self.servidor, remoto]

    def cabecera(self) -> str:
        allow = "--allow-root" if self.modo == "root" else ""
        return (
            f"R={shlex.quote(self.root)}\n"
            f"CFG={shlex.quote(self.cfg)}\n"
            f"WPBIN={shlex.quote(self.wpbin)}\n"
            f"ALLOWROOT={allow}\n"
            f"OWNER={shlex.quote(self.owner)}\n"
            f"GROUP={shlex.quote(self.group)}\n"
            'wpx() { "$WPBIN" --path="$R" $ALLOWROOT "$@"; }\n'
        )

    def run(
        self,
        script: str,
        *,
        entrada: bytes | None = None,
        como_dueno: bool = True,
        sitio: bool = True,
        timeout: float | None = None,
    ) -> subprocess.CompletedProcess:
        cuerpo = (self.cabecera() if sitio else "") + script
        try:
            r = subprocess.run(
                self._comando(cuerpo, como_dueno),
                input=entrada if entrada is not None else b"",
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise _ImportarError(
                "no se encontró el comando 'ssh'. Instala OpenSSH o ejecuta wie desde "
                "un terminal con ssh en el PATH."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise _ImportarError("el VPS tardó demasiado en responder.") from exc
        return subprocess.CompletedProcess(
            r.args,
            r.returncode,
            (r.stdout or b"").decode("utf-8", "replace"),
            (r.stderr or b"").decode("utf-8", "replace"),
        )

    def como_root(
        self, script: str, *, entrada: bytes | None = None, timeout: float | None = None
    ) -> subprocess.CompletedProcess:
        """Ejecuta `script` como root, sin la cabecera del sitio."""
        # Quien entra como root no necesita sudo, aunque el modo sea otro.
        if self.modo != "root" and self.me != "root":
            script = f"sudo -n sh -c {shlex.quote(script)}"
        return self.run(script, entrada=entrada, como_dueno=False, sitio=False, timeout=timeout)

    def ok(self, script: str, accion: str, **kwargs) -> str:
        """Como run, pero falla con un mensaje claro si el código no es 0."""
        r = self.run(script, **kwargs)
        if r.returncode != 0:
            raise _ImportarError(f"falló al {accion} en el VPS ({_detalle(r)}).")
        return r.stdout

    def enviar(
        self,
        script: str,
        escribir: Callable[[Callable[[bytes], None]], None],
        accion: str,
    ) -> None:
        """Ejecuta `script` alimentando su stdin en streaming con `escribir`."""
        cuerpo = self.cabecera() + script
        with tempfile.TemporaryFile() as salida:
            try:
                proc = subprocess.Popen(
                    self._comando(cuerpo, True),
                    stdin=subprocess.PIPE,
                    stdout=salida,
                    stderr=salida,
                )
            except FileNotFoundError as exc:
                raise _ImportarError("no se encontró el comando 'ssh'.") from exc
            assert proc.stdin is not None
            roto = False

            def write(data: bytes) -> None:
                nonlocal roto
                if roto:
                    return
                try:
                    proc.stdin.write(data)
                except (BrokenPipeError, ValueError):
                    roto = True

            try:
                escribir(write)
            except BaseException:
                proc.kill()
                proc.wait()
                raise
            finally:
                try:
                    proc.stdin.close()
                except (BrokenPipeError, OSError):
                    pass
            codigo = proc.wait()
            if codigo != 0 or roto:
                salida.seek(0)
                texto = salida.read().decode("utf-8", "replace")
                r = subprocess.CompletedProcess([], codigo, "", texto)
                raise _ImportarError(f"falló al {accion} en el VPS ({_detalle(r)}).")


def _conectar(
    servidor: str,
    ssh_opts: list[str],
    identity: Path | None,
    port: int | None,
    reintentar: bool = True,
) -> None:
    """Abre la conexión maestra (aquí SSH pide la passphrase, con el terminal libre).

    Con `reintentar=False` no pregunta nada si falla.
    """
    comando = ["ssh", *ssh_opts, "--", servidor, ":"]
    while True:
        try:
            r = subprocess.run(comando, stdin=subprocess.DEVNULL, check=False)
            if r.returncode != 0:
                time.sleep(3)  # un corte transitorio al abrir se distingue reintentando
                r = subprocess.run(comando, stdin=subprocess.DEVNULL, check=False)
        except FileNotFoundError:
            raise _ImportarError("no se encontró el comando 'ssh'. Instala OpenSSH.") from None
        if r.returncode == 0:
            return
        if reintentar and _ask_retry("¿Reintentar la conexión? [s/n]"):
            continue
        manual = "ssh"
        if identity is not None:
            manual += f" -i {identity}"
        if port is not None:
            manual += f" -p {port}"
        raise _ImportarError(
            f"falló la conexión SSH con '{servidor}' (ver el mensaje de SSH de arriba). "
            f"Comprueba usuario@IP o alias, la clave (-i) y el puerto (-p). Para probar a mano: "
            f"{manual} {servidor} :" + consejo_conexion()
        )


def _ip_del_servidor(servidor: str) -> str | None:
    """IP pública del VPS: la del destino SSH (o la de `ssh -G` si es un alias)."""
    host = servidor.rsplit("@", 1)[-1]
    try:
        salida = subprocess.run(
            ["ssh", "-G", "--", servidor], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False
        ).stdout
        for linea in (salida or "").splitlines():
            if linea.startswith("hostname "):
                host = linea.split(" ", 1)[1].strip()
                break
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        pass
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        pass
    try:
        return socket.gethostbyname(host)
    except OSError:
        return None


@dataclass
class Plan:
    """Todo lo decidido antes de la confirmación (sin secretos en repr)."""

    domain: str
    root: str
    cfg: str
    owner: str
    modo: str
    wp_version: str
    php: str
    vps_prefix: str
    vps_home: str
    posts: int
    users: int
    free_bytes: int | None
    wo: bool
    sudo_root: bool
    redis: bool
    vps_object_cache: bool
    backups_dir: str
    initial_name: str
    new_prefix: str
    ip: str | None
    admin_login: str | None = None
    admin_email: str | None = None
    admin_password: str | None = field(default=None, repr=False)

    @property
    def limpio(self) -> bool:
        return self.posts <= 3 and self.users <= 1


def _carpeta_respaldos(root: str, cfg: str, home_dir: str, domain: str, fecha: str) -> str:
    """Fuera de la raíz web: junto a wp-config.php si está fuera (WordOps) o en el home."""
    raiz = root.rstrip("/")
    padre = posixpath.dirname(cfg)
    if padre != raiz:
        base = posixpath.join(padre, "wie-backups")
    else:
        base = posixpath.join(home_dir or posixpath.dirname(raiz), "wie-backups", domain)
    destino = posixpath.join(base, fecha)
    if destino == raiz or destino.startswith(raiz + "/"):
        raise _ImportarError(
            "no encontré una carpeta fuera de la raíz web para guardar el respaldo inicial."
        )
    return destino


def _dominio_de(candidato) -> str | None:
    """El dominio que revela la ruta del sitio, solo si es válido."""
    dominio = (candidato["domain"] or "").lower()
    return dominio if _DOMINIO_RE.match(dominio) else None


def _sitios_de(dominio: str, candidatos) -> list[dict]:
    """Los sitios cuya ruta revela ese dominio: con varios, el dominio no elige."""
    return [c for c in candidatos if _dominio_de(c) == dominio.lower()]


def _dominio_de_url(url: str) -> str | None:
    """Host de una URL sin `www.`, puerto ni mayúsculas; None si no es un dominio."""
    try:
        host = urlparse(url).hostname or ""
    except ValueError:
        return None
    host = host.removeprefix("www.")
    return host if _DOMINIO_RE.match(host) else None


def _elegir_sitio(candidatos, dominio: str | None, verbo: str = "Importar"):
    """Sitio del VPS: por dominio, o eligiéndolo de la lista."""
    if dominio:
        exacto = _exact_candidate(dominio, candidatos)
        if exacto is not None:
            return exacto
        con_dominio = [c for c in candidatos if dominio.lower() in (c["path"] or "").lower()]
        if len(con_dominio) == 1:
            return con_dominio[0]
    if len(candidatos) == 1:
        unico = candidatos[0]
        nombre = unico["domain"] or unico["path"]
        if _si(f"Encontré un WordPress en {unico['path']}. ¿{verbo} en «{nombre}»? [s/n]"):
            return unico
        return None
    _texto_echo("WordPress encontrados en el VPS:")
    for c in candidatos:
        _secundario_echo(
            f"  {c['domain'] or '(sin dominio en la ruta)'}  {c['path']}  {c['wordpress_version'] or '?'}"
        )
    while True:
        try:
            nombre = _preguntar(
                "Escribe el dominio o la ruta del sitio donde importar (vacío para salir)",
                default="",
                show_default=False,
            ).strip()
        except typer.Abort:
            return None
        if not nombre:
            return None
        exacto = _exact_candidate(nombre, candidatos)
        if exacto is not None:
            return exacto
        sugerencia = _suggest_candidate(nombre, candidatos)
        if sugerencia is None:
            _aviso_echo("Ese nombre no aparece en la lista. Inténtalo de nuevo.")
            continue
        texto = sugerencia["domain"] or sugerencia["path"]
        if _si(f'Ese nombre no aparece en la lista, tal vez quisiste decir "{texto}" [s/n]'):
            return sugerencia


def _elegir_sitio_a_abrir(candidatos, dominio: str | None, verbo: str):
    """Sitio que se va a abrir. Sin preguntar, solo por el dominio de una única ruta.

    La lista se contesta con su número o la ruta entera: un dominio, una carpeta
    o una parte de ellos pueden ser de varios sitios.
    """
    if dominio:
        con_ese = _sitios_de(dominio, candidatos)
        if len(con_ese) == 1:
            return con_ese[0]
    if len(candidatos) == 1:
        unico = candidatos[0]
        ruta = finding.limpio(unico["path"])
        nombre = _dominio_de(unico) or dominio or ruta
        if _si(f"Encontré un WordPress en {ruta}. ¿{verbo} en «{nombre}»? [s/n]"):
            return unico
        return None
    _texto_echo("WordPress encontrados en el VPS:")
    for i, c in enumerate(candidatos, 1):
        _secundario_echo(
            f"  {i}. {_dominio_de(c) or '(sin dominio en la ruta)'}  {finding.limpio(c['path'])}  "
            f"{finding.limpio(c['wordpress_version'] or '?')}"
        )
    while True:
        try:
            respuesta = _preguntar(
                f"Escribe el número o la ruta completa del sitio donde {verbo.lower()} "
                "(vacío para salir)",
                default="",
                show_default=False,
            ).strip()
        except typer.Abort:
            return None
        if not respuesta:
            return None
        if respuesta.isdecimal() and 1 <= int(respuesta) <= len(candidatos):
            return candidatos[int(respuesta) - 1]
        for c in candidatos:
            if c["path"] == respuesta:
                return c
        _aviso_echo("Escribe el número de la lista o la ruta completa.")


def _pedir_prefijo(prefijo_respaldo: str) -> str:
    if prefijo_respaldo == "wp_":
        _aviso_echo(
            "El respaldo usa el prefijo por defecto 'wp_': se recomienda cambiarlo "
            "(p. ej. 'cl7x_') para no dar pistas a ataques automáticos."
        )
    while True:
        try:
            valor = _preguntar(
                f"Prefijo de tablas [{prefijo_respaldo}]", default=prefijo_respaldo, show_default=False
            )
        except typer.Abort:
            return prefijo_respaldo
        valor = valor.strip()
        if _PREFIJO_VALIDO_RE.match(valor):
            return valor
        _error_echo(
            "Error: el prefijo debe empezar por letra, usar solo letras, números y _, "
            "terminar en _ y tener como mucho 20 caracteres (p. ej. 'cl7x_')."
        )


def _pedir_admin() -> tuple[str, str, str] | None:
    """Usuario, email y clave (≥ 8 caracteres, dos veces y sin eco) o None."""
    if not _si("¿Quieres agregar un usuario administrador? [s/n]"):
        return None
    while True:
        login = _preguntar("Usuario", default="", show_default=False).strip()
        if _USUARIO_RE.match(login):
            break
        _error_echo("Error: el usuario solo puede tener letras, números y . _ @ -, sin espacios.")
    while True:
        email = _preguntar("Email", default="", show_default=False).strip()
        if _EMAIL_RE.match(email):
            break
        _error_echo("Error: ese email no es válido.")
    while True:
        try:
            clave = typer.prompt(
                _colorear(f"Clave (mínimo {_CLAVE_MINIMA} caracteres)", COLOR_PREGUNTA),
                hide_input=True,
                confirmation_prompt=_colorear("Repite la clave", COLOR_PREGUNTA),
            )
        except typer.Abort:
            return None
        if len(clave) >= _CLAVE_MINIMA:
            return login, email, clave
        _error_echo(f"Error: la clave debe tener al menos {_CLAVE_MINIMA} caracteres.")


# ---------------------------------------------------------------------------
# Fase C: cambios en el VPS
# ---------------------------------------------------------------------------


def _sql_borrar_todo(listado: str) -> str | None:
    """DROP de todas las tablas y vistas de la salida de SHOW FULL TABLES."""
    tablas, vistas = [], []
    for linea in listado.splitlines():
        partes = linea.split("\t")
        if not partes or not partes[0].strip():
            continue
        nombre = "`" + partes[0].strip().replace("`", "``") + "`"
        es_vista = len(partes) > 1 and partes[1].strip().upper() == "VIEW"
        (vistas if es_vista else tablas).append(nombre)
    if not tablas and not vistas:
        return None
    sql = ["SET FOREIGN_KEY_CHECKS=0;"]
    if vistas:
        sql.append(f"DROP VIEW IF EXISTS {', '.join(vistas)};")
    if tablas:
        sql.append(f"DROP TABLE IF EXISTS {', '.join(tablas)};")
    sql.append("SET FOREIGN_KEY_CHECKS=1;")
    return "\n".join(sql) + "\n"


def _sql_cambio_prefijo(tablas: list[str], viejo: str, nuevo: str) -> str:
    """Renombra las tablas del prefijo y las claves internas que lo llevan.

    En options solo `<prefijo>user_roles` (otras opciones que empiezan por
    «wp_», como wp_page_for_privacy_policy, no son del prefijo). En usermeta,
    todas las claves del prefijo: capabilities, user_level, user-settings…
    """
    pares = [
        f"`{t.replace('`', '``')}` TO `{(nuevo + t[len(viejo):]).replace('`', '``')}`"
        for t in tablas
        if t.startswith(viejo)
    ]
    like = viejo.replace("\\", "\\\\").replace("_", "\\_").replace("%", "\\%")
    return (
        f"RENAME TABLE {', '.join(pares)};\n"
        f"UPDATE `{nuevo}options` SET option_name = '{nuevo}user_roles' "
        f"WHERE option_name = '{viejo}user_roles';\n"
        f"UPDATE `{nuevo}usermeta` SET meta_key = CONCAT('{nuevo}', SUBSTRING(meta_key, {len(viejo) + 1})) "
        f"WHERE meta_key LIKE '{like}%';\n"
    )


def _pares_url(origen: str, destino: str) -> list[tuple[str, str]]:
    """Pares de search-replace por host: normal, JSON escapado (Divi, Elementor) y www."""
    pares = [(f"//{origen}", f"//{destino}"), (f"\\/\\/{origen}", f"\\/\\/{destino}")]
    if not origen.startswith("www.") and not destino.startswith("www."):
        pares += [
            (f"//www.{origen}", f"//www.{destino}"),
            (f"\\/\\/www.{origen}", f"\\/\\/www.{destino}"),
        ]
    return pares


def _reemplazar_url(remoto: _Remoto, pares: list[tuple[str, str]], *, ensayo: bool = False) -> int:
    """search-replace de cada par en las tablas del sitio; devuelve cuántos cambios.

    Con `ensayo=True` solo suma lo que daría `--dry-run`: no cambia nada.
    """
    total = 0
    for viejo, nuevo in pares:
        base = (
            f"wpx search-replace {shlex.quote(viejo)} {shlex.quote(nuevo)} "
            f"--all-tables-with-prefix --precise --skip-columns=guid {_WP_RAPIDO} --format=count"
        )
        previsto = remoto.ok(f"{base} --dry-run", "calcular los cambios de URL").strip()
        if ensayo:
            total += int(previsto) if previsto.isdigit() else 0
            continue
        if previsto.isdigit() and int(previsto) == 0:
            continue
        cambiados = remoto.ok(base, "cambiar las URL").strip()
        total += int(cambiados) if cambiados.isdigit() else 0
    return total


@dataclass
class _Estado:
    respaldo: bool = False
    movido: bool = False
    bd_tocada: bool = False
    config_tocada: bool = False


def _tablas_remotas(remoto: _Remoto) -> str:
    return remoto.ok(
        'wpx db query "SHOW FULL TABLES" --skip-column-names',
        "listar las tablas de la base de datos",
    )


def _vaciar_bd(remoto: _Remoto) -> None:
    sql = _sql_borrar_todo(_tablas_remotas(remoto))
    if sql:
        remoto.ok("wpx db query", "vaciar la base de datos", entrada=sql.encode())


def _enviar_miembro(zf: zipfile.ZipFile, nombre: str, aviso) -> Callable:
    def escribir(write) -> None:
        with zf.open(nombre) as src:
            while True:
                chunk = src.read(1 << 16)
                if not chunk:
                    return
                write(chunk)
                aviso(len(chunk))

    return escribir


class _Salida:
    """Adaptador de escritura para tarfile en modo stream."""

    def __init__(self, write) -> None:
        self.write = write


def _enviar_sueltos_como_tar(zf: zipfile.ZipFile, aviso) -> Callable:
    """wp-content suelto en el zip (vía de reserva de exportar) → tar sin comprimir."""

    def escribir(write) -> None:
        with tarfile.open(fileobj=_Salida(write), mode="w|", format=tarfile.PAX_FORMAT) as tar:
            for info in zf.infolist():
                if not info.filename.startswith("wp-content/"):
                    continue
                modo = (info.external_attr >> 16) & 0o177777
                ti = tarfile.TarInfo(info.filename.rstrip("/"))
                ti.mtime = int(time.mktime(info.date_time + (0, 0, -1)))
                if info.is_dir():
                    ti.type = tarfile.DIRTYPE
                    ti.mode = (modo & 0o7777) or 0o755
                    tar.addfile(ti)
                elif modo & 0o170000 == 0o120000:
                    ti.type = tarfile.SYMTYPE
                    ti.linkname = zf.read(info).decode("utf-8", "replace")
                    tar.addfile(ti)
                else:
                    ti.size = info.file_size
                    ti.mode = (modo & 0o7777) or 0o644
                    with zf.open(info) as src:
                        tar.addfile(ti, _Contador(src, aviso))

    return escribir


# Drop-ins de caché del wp-content importado y el plugin que los creó
# (solo se lee una línea de cabecera para identificarlos; es dato, no código).
_DROPINS_SCRIPT = r"""
for f in object-cache.php advanced-cache.php; do
  if [ -f "$R/wp-content/$f" ]; then
    who=$(head -c 4000 "$R/wp-content/$f" | grep -m1 -oiE 'litespeed|w3 total cache|redis object cache|redis|memcached|wp rocket|wp super cache|wp fastest cache|sg optimizer|breeze|hummingbird|cache enabler|object cache pro|docket' | head -n 1)
    printf 'WIE\t%s\t%s\n' "$f" "${who:-desconocido}"
  fi
done
"""


def _carga_wordpress(remoto: _Remoto) -> subprocess.CompletedProcess:
    """¿Carga WordPress? Con --skip-plugins los drop-ins se cargan igualmente."""
    return remoto.run(f"wpx eval 'echo \"WIE_CARGA_OK\";' {_WP_RAPIDO}")


def _probar_redis(remoto: _Remoto) -> tuple[str, str]:
    """Prueba real de la caché de objetos: escribe en un proceso y lee en otro.

    Dentro de una misma petición wp_cache_get siempre «funciona» (memoria);
    solo si el valor sobrevive a otro proceso hay caché persistente (Redis).
    Devuelve (estado, detalle): «persistente», «sin_persistir» o «no_usa».
    """
    token = secrets.token_hex(8)
    escribe = remoto.run(
        "wpx eval 'echo wp_using_ext_object_cache() ? \"EXT\" : \"NO\"; "
        f"wp_cache_set(\"wie_prueba\", \"{token}\", \"wie\", 300);' {_WP_RAPIDO}"
    )
    if escribe.returncode != 0:  # sin su mensaje: puede llevar el prefijo de Redis
        return "sin_persistir", "WordPress falló al escribir en la caché"
    if "EXT" not in escribe.stdout:
        return "no_usa", "WordPress no usa una caché de objetos externa"
    lee = remoto.run(
        "wpx eval 'echo wp_cache_get(\"wie_prueba\", \"wie\"); "
        f"wp_cache_delete(\"wie_prueba\", \"wie\");' {_WP_RAPIDO}"
    )
    if token in lee.stdout:
        return "persistente", "escritura y lectura en procesos distintos"
    return "sin_persistir", "el valor escrito no se leyó desde otro proceso"


# `wp cache flush` puede vaciar el Redis de TODOS los sitios del servidor: este
# script solo vacía cuando es seguro. El drop-in se busca en WP_CONTENT_DIR, que puede
# no ser $R/wp-content; si no se sabe cuál es y ahí no hay ninguno, no vacía.
# Necesita D (dominio) y PONER (yes o no).
_OBJETOS_SCRIPT = r"""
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
"""


def _vaciar_objetos(remoto: _Remoto, dominio: str, poner_prefijo: bool = False) -> str:
    """Vacía la caché de objetos de un solo sitio.

    Devuelve «sin_persistente», «vaciada», «prefijo_nuevo», «sin_prefijo»,
    «ajena» o «fallo». `poner_prefijo` solo si las tablas se han cambiado por
    debajo de WordPress.
    """
    r = remoto.run(
        f"D={shlex.quote(dominio)}\nPONER={'yes' if poner_prefijo else 'no'}\n" + _OBJETOS_SCRIPT
    )
    return _parse_claves(r.stdout).get("objetos", "fallo")


# Lo que se avisa cuando `_vaciar_objetos` no ha podido vaciar.
_SIN_VACIAR = {
    "sin_prefijo": "Redis no tiene prefijo: no he vaciado la caché de objetos, porque vaciaría "
    "las de otros sitios. Pon un WP_REDIS_PREFIX propio en su wp-config.php.",
    "ajena": "La caché de objetos es de otro plugin (object-cache.php): no la he vaciado. "
    "Vacíala desde ese plugin.",
    "fallo": "No he podido vaciar la caché de objetos: comprueba en el servidor que Redis "
    "responde y que WordPress carga.",
}


# Las páginas de $D, con o sin www, y de ningún otro sitio: la zona de nginx y la base de
# Redis son de todo el servidor. La clave es <esquema><método><host><uri>; la «/» final deja
# fuera a ejemplo.com.mx. De cada fichero manda su primera línea KEY: el cuerpo de una página
# de otro sitio puede imitarla. Solo necesita D: va como root, sin la cabecera del sitio.
_PAGINAS_SCRIPT = r"""
Z=/var/run/nginx-cache
E=$(printf %s "$D" | sed 's/\./\\./g')
P="^KEY: https?(GET|HEAD)(www\.)?$E/"
if [ -d "$Z" ]; then
  n=$(find "$Z" -type f -exec grep -alE -m1 "$P" {} + 2>/dev/null \
    | while IFS= read -r f; do
        grep -a -m1 '^KEY: ' "$f" | grep -qE "$P" && rm -f -- "$f" && echo x
      done | wc -l | tr -d ' ')
  printf 'WIE\tnginx\t%s\n' "$n"
else
  printf 'WIE\tnginx\tno\n'
fi
if ! grep -q 'include common/redis-php' "/etc/nginx/sites-available/$D" 2>/dev/null; then
  printf 'WIE\tpaginas_redis\tno\n'
elif [ "$(redis-cli ping 2>/dev/null)" = PONG ] \
    && claves=$(redis-cli --scan --pattern "nginx-cache:http*$D/*" 2>/dev/null); then
  n=$(printf '%s\n' "$claves" | grep -E "^nginx-cache:https?(GET|HEAD)(www\.)?$E/" \
    | while IFS= read -r k; do [ "$(redis-cli unlink "$k" </dev/null)" = 1 ] && echo x; done \
    | wc -l | tr -d ' ')
  printf 'WIE\tpaginas_redis\t%s\n' "$n"
else
  printf 'WIE\tpaginas_redis\tfallo\n'
fi
"""

# Segundos para las órdenes que recorren las cachés del servidor.
_LIMITE_SERVIDOR = 300


def _a_mano(dominio: str, *, nginx: bool, redis: bool) -> str:
    """Las órdenes para borrar en el servidor las páginas de ese dominio, y solo esas."""
    escapado = dominio.replace(".", "\\.")  # ya pasó _DOMINIO_RE: no lleva nada más que escapar
    clave = rf"https?(GET|HEAD)(www\.)?{escapado}/"
    ordenes = []
    if nginx:
        ordenes.append(
            "sudo find /var/run/nginx-cache -type f -exec sh -c "
            f"""'grep -am1 "^KEY: " "$1" | grep -qE "^KEY: {clave}"' _ {{}} \\; -delete"""
        )
    if redis:
        ordenes.append(
            f"redis-cli --scan --pattern 'nginx-cache:http*{dominio}/*' "
            f"| grep -E '^nginx-cache:{clave}' | xargs -r -d '\\n' redis-cli unlink"
        )
    return "En el servidor:" + "".join(f"\n  {orden}" for orden in ordenes)


def _vaciar_paginas_de(remoto: _Remoto, dominio: str) -> tuple[list[str], str]:
    """Como root, borra las páginas de nginx y de Redis de ese dominio.

    Devuelve lo borrado y, si algo no se pudo, el aviso con las órdenes a mano.
    """
    try:
        r = remoto.como_root(
            f"D={shlex.quote(dominio)}\n" + _PAGINAS_SCRIPT, timeout=_LIMITE_SERVIDOR
        )
        claves = _parse_claves(r.stdout)
    except _ImportarError:
        claves = {}
    nginx, redis = claves.get("nginx", ""), claves.get("paginas_redis", "")
    hecho = []
    if nginx.isdecimal():
        hecho.append(f"nginx: {nginx} {'página' if nginx == '1' else 'páginas'}")
    if redis.isdecimal():
        hecho.append(f"páginas en Redis: {redis}")
    falta_nginx = nginx != "no" and not nginx.isdecimal()
    falta_redis = redis != "no" and not redis.isdecimal()
    if not (falta_nginx or falta_redis):
        return hecho, ""
    return hecho, "No he podido vaciar las páginas guardadas. " + _a_mano(
        dominio, nginx=falta_nginx, redis=falta_redis
    )


def _comprobar_carga(remoto: _Remoto) -> dict:
    """¿Carga WordPress con el wp-content importado? Si no, ofrece apagar drop-ins.

    Va justo después de importar la BD: cualquier paso posterior (URL,
    administrador, cachés) carga WordPress, y un object-cache.php o
    advanced-cache.php del hosting anterior (LiteSpeed, etc.) puede romperlo.
    """
    resultado: dict = {}
    dropins = _parse_claves(remoto.run(_DROPINS_SCRIPT).stdout)
    resultado["dropins"] = dropins
    for nombre, origen in dropins.items():
        _secundario_echo(f"Drop-in de caché importado: wp-content/{nombre} ({origen})")

    carga = _carga_wordpress(remoto)
    if "WIE_CARGA_OK" not in carga.stdout:
        _error_echo(f"Error: WordPress no carga tras importar ({_detalle(carga)}).")
        if dropins and _si(
            "Puede ser un drop-in de caché del hosting anterior. "
            "¿Desactivarlos (se renombran a .wie-off)? [s/n]",
            default="s",
        ):
            for nombre in dropins:
                remoto.ok(
                    f'mv "$R/wp-content/{nombre}" "$R/wp-content/{nombre}.wie-off"',
                    f"desactivar {nombre}",
                )
            resultado["dropins_desactivados"] = list(dropins)
            carga = _carga_wordpress(remoto)
        if "WIE_CARGA_OK" not in carga.stdout:
            raise _ImportarError(f"WordPress no carga tras importar ({_detalle(carga)}).")
    _exito_echo("WordPress carga correctamente.")
    return resultado


def _caches_y_redis(remoto: _Remoto, plan: Plan) -> dict:
    """Vacía las cachés de este sitio, y de ningún otro, y prueba Redis con datos reales.

    Lo que no se pueda vaciar queda en `avisos`, para decirlo al terminar.
    """
    resultado: dict = {}
    _texto_echo("Vaciando cachés y probando Redis")
    avisos: list[str] = []
    vaciado = []

    # Las tablas se han importado por debajo de WordPress: si falta, se pone el prefijo.
    objetos = _vaciar_objetos(remoto, plan.domain, poner_prefijo=True)
    if objetos in ("vaciada", "sin_persistente"):
        vaciado.append("caché de objetos")
    elif objetos == "prefijo_nuevo":
        vaciado.append("caché de objetos (con un prefijo de Redis nuevo en wp-config.php)")
    else:
        avisos.append(_SIN_VACIAR.get(objetos, _SIN_VACIAR["fallo"]))
    remoto.run(f"wpx transient delete --all {_WP_RAPIDO}")
    remoto.run('[ -d "$R/wp-content/et-cache" ] && find "$R/wp-content/et-cache" -mindepth 1 -delete; true')
    vaciado += ["transients", "et-cache"]

    dominio = plan.domain.lower()
    if plan.modo == "root" or plan.sudo_root:
        borradas, aviso = _vaciar_paginas_de(remoto, dominio)
        vaciado += borradas
        if aviso:
            avisos.append(aviso)
    elif plan.wo:
        avisos.append(
            "No he vaciado las páginas guardadas: wie necesita root. "
            + _a_mano(dominio, nginx=True, redis=True)
        )
    _secundario_echo(f"Cachés vaciadas: {', '.join(vaciado)}.")
    resultado["avisos"] = avisos

    estado, detalle = _probar_redis(remoto)
    resultado["redis"] = estado
    if estado == "persistente":
        _exito_echo(f"Caché de objetos funcionando (prueba real: {detalle}).")
    elif estado == "sin_persistir":
        _aviso_echo(
            f"Hay una caché de objetos activa, pero no guarda datos entre procesos ({detalle}). "
            "Revisa la configuración de Redis o desactiva wp-content/object-cache.php."
        )
    elif plan.redis:
        # Nada de `wp redis enable`: vacía el Redis de todos los sitios del servidor.
        _aviso_echo(
            "Redis funciona en el VPS, pero el sitio importado no lo usa (su wp-content no "
            "trae el drop-in de Redis). Para activarlo: "
            f"`wie cache redis-enable {remoto.servidor} {plan.domain}`."
        )
    else:
        _secundario_echo("Redis: no hay Redis en el VPS; el sitio usa la caché normal de WordPress.")
    return resultado


def _aplicar(remoto: _Remoto, plan: Plan, respaldo: Respaldo, estado: _Estado) -> dict:
    """Fase C. Devuelve un resumen (sin secretos) de lo hecho."""
    hecho: dict = {}
    B = shlex.quote(plan.backups_dir)
    INI = shlex.quote(plan.initial_name)

    _texto_echo(f"Guardando el WordPress limpio en {plan.backups_dir}")
    salida = remoto.ok(
        f"set -e\nB={B}\n"
        'mkdir -p "$B"\nchmod 700 "$(dirname "$B")" "$B"\n'
        'wpx db export - | gzip -1 > "$B/inicial.sql.gz"\n'
        'cp "$CFG" "$B/wp-config.php"\n'
        'chmod 600 "$B/inicial.sql.gz" "$B/wp-config.php"\n'
        'gzip -dc "$B/inicial.sql.gz" | tail -n 1 | grep -q "Dump completed" '
        '|| { echo "wie: el respaldo inicial está incompleto" >&2; exit 3; }\n'
        "echo WIE_OK\n",
        "guardar el respaldo inicial",
    )
    if "WIE_OK" not in salida:
        raise _ImportarError("el respaldo inicial no se pudo comprobar.")
    estado.respaldo = True

    _texto_echo(f"Moviendo wp-content a {plan.initial_name}")
    remoto.ok(
        f"set -e\nINI={INI}\n"
        '[ ! -e "$R/$INI" ] || { echo "wie: ya existe $INI" >&2; exit 3; }\n'
        'mv "$R/wp-content" "$R/$INI"\n',
        "mover wp-content",
    )
    estado.movido = True

    _texto_echo("Subiendo wp-content, suele demorar unos minutos...")
    with zipfile.ZipFile(respaldo.zip_path) as zf, _make_progress() as progress:
        tarea = progress.add_task("Subiendo wp-content", total=respaldo.upload_bytes or None)

        def aviso(n: int) -> None:
            progress.update(tarea, advance=n)

        if respaldo.wp_content_member:
            escribir = _enviar_miembro(zf, respaldo.wp_content_member, aviso)
            extraer = "gzip -dc | tar -xf - --no-same-owner"
        else:
            escribir = _enviar_sueltos_como_tar(zf, aviso)
            extraer = "tar -xf - --no-same-owner"
        chown = '\nchown -R "$OWNER:$GROUP" wp-content' if plan.modo == "root" else ""
        remoto.enviar(
            'set -e\ncd "$R"\n[ ! -e wp-content ] || { echo "wie: wp-content ya existe" >&2; exit 3; }\n'
            f"{extraer}{chown}\n[ -d wp-content ]\n",
            escribir,
            "descomprimir wp-content",
        )

    _texto_echo("Importando la base de datos")
    estado.bd_tocada = True
    _vaciar_bd(remoto)
    with zipfile.ZipFile(respaldo.zip_path) as zf, _make_progress() as progress:
        info = zf.getinfo(respaldo.sql_member)
        tarea = progress.add_task("Importando BD", total=info.file_size or None)

        def aviso_bd(n: int) -> None:
            progress.update(tarea, advance=n)

        lector = "gzip -dc | " if respaldo.sql_gz else ""
        remoto.enviar(
            f"set -e\n{lector}wpx db import -\n",
            _enviar_miembro(zf, respaldo.sql_member, aviso_bd),
            "importar la base de datos",
        )
    importadas = {l.split("\t")[0].strip() for l in _tablas_remotas(remoto).splitlines() if l.strip()}
    faltan = sorted(set(respaldo.tables) - importadas)
    if faltan:
        raise _ImportarError(
            f"tras importar faltan {len(faltan)} tablas (p. ej. {', '.join(faltan[:3])})."
        )
    hecho["tablas"] = len(respaldo.tables)

    estado.config_tocada = True
    remoto.ok(
        f"wpx config set table_prefix {shlex.quote(respaldo.prefix)} --type=variable",
        "ajustar el prefijo en wp-config.php",
    )
    if plan.new_prefix != respaldo.prefix:
        _texto_echo(f"Cambiando el prefijo de tablas: {respaldo.prefix} → {plan.new_prefix}")
        sql = _sql_cambio_prefijo(respaldo.tables, respaldo.prefix, plan.new_prefix)
        remoto.ok("wpx db query", "cambiar el prefijo de las tablas", entrada=sql.encode())
        remoto.ok(
            f"wpx config set table_prefix {shlex.quote(plan.new_prefix)} --type=variable",
            "guardar el prefijo nuevo en wp-config.php",
        )
    hecho["prefijo"] = plan.new_prefix

    _texto_echo("Comprobando que WordPress carga con el contenido importado")
    hecho["carga"] = _comprobar_carga(remoto)

    home = remoto.ok(f"wpx option get home {_WP_RAPIDO}", "leer la URL del sitio importado").strip()
    origen = (urlparse(home).hostname or "").lower()
    hecho["url_origen"] = home
    hecho["urls_cambiadas"] = 0
    if origen and origen != plan.domain.lower():
        _texto_echo(f"Corrigiendo URL: {origen} → {plan.domain}")
        total = _reemplazar_url(remoto, _pares_url(origen, plan.domain))
        _secundario_echo(f"URL cambiadas: {total}")
        hecho["urls_cambiadas"] = total

    if plan.admin_login:
        hecho["admin"] = _crear_admin(remoto, plan)

    hecho["cache"] = _caches_y_redis(remoto, plan)
    return hecho


def _crear_admin(remoto: _Remoto, plan: Plan) -> str:
    """Crea el administrador o, si ya existe, ofrece sobrescribir su clave.

    La clave entra por stdin (`--prompt=user_pass`): no aparece en la lista
    de procesos del VPS ni en ningún historial.
    """
    assert plan.admin_login and plan.admin_email and plan.admin_password
    login = shlex.quote(plan.admin_login)
    clave = (plan.admin_password + "\n").encode()
    while True:
        existe = remoto.run(f"wpx user get {login} --field=roles {_WP_RAPIDO}")
        if existe.returncode == 0:
            roles = existe.stdout.strip() or "sin rol"
            _aviso_echo(f"El usuario '{plan.admin_login}' ya existe (rol: {roles}).")
            if not _si("¿Quieres sobrescribir su clave? [s/n]"):
                return "existente, sin cambios"
            remoto.ok(
                f"wpx user update {login} --prompt=user_pass {_WP_RAPIDO}",
                "cambiar la clave del administrador",
                entrada=clave,
            )
            resultado = "clave actualizada"
            if "administrator" not in roles and _si("¿Darle también el rol de administrador? [s/n]"):
                remoto.ok(
                    f"wpx user set-role {login} administrator {_WP_RAPIDO}",
                    "darle el rol de administrador",
                )
                resultado += " y rol de administrador"
            _exito_echo(f"Administrador '{plan.admin_login}': {resultado}.")
            return resultado
        email = remoto.run(
            f"wpx user get {shlex.quote(plan.admin_email)} --field=user_login {_WP_RAPIDO}"
        )
        if email.returncode == 0 and email.stdout.strip():
            _aviso_echo(
                f"El email {plan.admin_email} ya es de otro usuario ('{email.stdout.strip()}'); "
                "WordPress no admite dos usuarios con el mismo email."
            )
            try:
                nuevo = _preguntar(
                    "Escribe otro email (vacío para no crear el administrador)",
                    default="",
                    show_default=False,
                ).strip()
            except typer.Abort:
                nuevo = ""
            if not nuevo:
                return "omitido"
            if _EMAIL_RE.match(nuevo):
                plan.admin_email = nuevo
            else:
                _error_echo("Error: ese email no es válido.")
            continue
        remoto.ok(
            f"wpx user create {login} {shlex.quote(plan.admin_email)} --role=administrator "
            f"--prompt=user_pass --porcelain {_WP_RAPIDO}",
            "crear el administrador",
            entrada=clave,
        )
        _exito_echo(f"Administrador '{plan.admin_login}' creado.")
        return "creado"


def _revertir(remoto: _Remoto, plan: Plan, estado: _Estado) -> None:
    """Deja el VPS como estaba: BD, wp-config.php y wp-content iniciales."""
    if not estado.respaldo:
        return
    B = shlex.quote(plan.backups_dir)
    if estado.bd_tocada:
        _vaciar_bd(remoto)
        remoto.ok(
            f'set -e\nB={B}\ngzip -dc "$B/inicial.sql.gz" | wpx db import -\n',
            "restaurar la base de datos inicial",
        )
    if estado.config_tocada:
        remoto.ok(f'set -e\nB={B}\ncat "$B/wp-config.php" > "$CFG"\n', "restaurar wp-config.php")
    if estado.movido:
        remoto.ok(
            f"set -e\nINI={shlex.quote(plan.initial_name)}\n"
            'rm -rf "$R/wp-content"\nmv "$R/$INI" "$R/wp-content"\n',
            "restaurar wp-content",
        )


# ---------------------------------------------------------------------------
# Fase D: validar y DNS
# ---------------------------------------------------------------------------

_FALLOS_WEB = (
    b"Error establishing a database connection",
    b"There has been a critical error",
    "Ha habido un error crítico".encode(),
    b"Fatal error",
)


def _probar_web(dominio: str, ip: str) -> tuple[bool, list[str]]:
    """Pide la portada al VPS por su IP, antes del DNS (`curl --resolve`)."""
    notas = []
    bien = False
    for esquema, puerto in (("https", 443), ("http", 80)):
        try:
            r = subprocess.run(
                [
                    "curl", "-sS", "-k", "--max-time", "30",
                    "--resolve", f"{dominio}:{puerto}:{ip}",
                    "-o", "-", "-w", "\n%{http_code}",
                    f"{esquema}://{dominio}/",
                ],
                capture_output=True,
                timeout=40,
                check=False,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            notas.append(f"{esquema}: no se pudo probar")
            continue
        cuerpo, _, codigo = r.stdout.rpartition(b"\n")
        codigo_txt = codigo.decode(errors="replace").strip() or "000"
        fallo = next((f.decode() for f in _FALLOS_WEB if f in cuerpo), None)
        if fallo:
            notas.append(f"{esquema}: {codigo_txt} con «{fallo}»")
        elif codigo_txt in {"200", "301", "302", "303", "307", "308"}:
            notas.append(f"{esquema}: {codigo_txt}")
            bien = True
        else:
            notas.append(f"{esquema}: {codigo_txt}")
    return bien, notas


# ---------------------------------------------------------------------------
# Comando
# ---------------------------------------------------------------------------

_AVISOS_INICIALES = [
    "Antes de importar:",
    "  - En el VPS debe haber un WordPress LIMPIO, recién instalado: su contenido se sustituye.",
    "  - Necesitas entrar por SSH al VPS (usuario@IP o un alias de ~/.ssh/config).",
    "  - Necesitas la IP del VPS y el dominio del sitio. Si el dominio no es el del respaldo,",
    "    se corrigen las URL de la base de datos para que apunten al dominio nuevo.",
    "  - Primero todo se comprueba en solo lectura; nada cambia sin tu confirmación.",
]


@app.command("importar", hidden=True)
@app.command("import")
def importar_command(
    zip_path: Path | None = typer.Argument(
        None, help="Zip del respaldo creado por `wie export` (p. ej. ~/Downloads/sitio.com.zip)."
    ),
    servidor: str | None = typer.Argument(
        None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config."
    ),
    identity: Path | None = typer.Option(None, "-i", "--identity", help="Clave privada SSH."),
    port: int | None = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535),
    dominio: str | None = typer.Option(None, "-d", "--domain", "--dominio", help="Dominio del sitio en el VPS."),
    as_json: bool = typer.Option(
        False, "--json", help="Solo comprueba y devuelve el plan en JSON; nunca cambia nada."
    ),
) -> None:
    """Importa el zip de `wie export` en un VPS con un WordPress limpio, por SSH.

    Comprueba primero el zip y el VPS en solo lectura, pregunta el prefijo de
    tablas y si quieres un administrador nuevo, y con UNA confirmación
    respalda el WordPress limpio, sustituye wp-content y la base de datos,
    corrige prefijo y URL, vacía cachés, prueba Redis, valida el sitio contra
    la IP y revisa el DNS.
    """
    if not as_json:
        for linea in _AVISOS_INICIALES:
            (_aviso_echo if linea.endswith(":") else _secundario_echo)(linea)

    def fallar(mensaje: str, codigo: int = 1):
        if as_json:
            typer.echo(json.dumps({"command": "importar", "error": mensaje}, ensure_ascii=False, indent=2))
        else:
            _error_echo(f"Error: {mensaje}")
        raise typer.Exit(code=codigo)

    # Fase A: el zip.
    while zip_path is None or not zip_path.expanduser().is_file():
        if as_json:
            fallar(
                f"no existe el fichero '{zip_path}'." if zip_path else
                "falta el zip: wie import <zip> <usuario@IP> --domain <dominio> --json"
            )
        if zip_path is not None:
            _error_echo(f"Error: no existe el fichero '{zip_path}'.")
        try:
            valor = _preguntar(
                "Ruta del zip del respaldo (el que creó `wie export`; vacío para salir)",
                default="", show_default=False,
            ).strip()
        except typer.Abort:
            valor = ""
        if not valor:
            _aviso_echo("Sin respaldo: no se ha importado nada.")
            raise typer.Exit(code=2)
        zip_path = Path(valor.strip("'\""))
    zip_path = zip_path.expanduser()

    if not as_json:
        _texto_echo("Comprobando el respaldo (zip, base de datos y wp-content)...")
    try:
        with _make_progress() as progress:
            respaldo = _verificar_respaldo(zip_path, None if as_json else progress)
    except _ImportarError as exc:
        fallar(str(exc))
    if not as_json:
        _exito_echo(
            f"Respaldo correcto: {respaldo.wp_content_files} ficheros en wp-content "
            f"({_humano(respaldo.wp_content_bytes)}), base de datos con {len(respaldo.tables)} "
            f"tablas ({_humano(respaldo.sql_bytes)}), prefijo '{respaldo.prefix}'."
        )
        if respaldo.site_url:
            _secundario_echo(f"Sitio de origen: {respaldo.site_url}")

    # Fase B: el VPS.
    while not servidor or not _SSH_TARGET_RE.match(servidor):
        if as_json:
            fallar("falta el acceso SSH al VPS (usuario@IP o alias) o no es válido.")
        if servidor:
            _error_echo(f"Error: '{servidor}' no parece un destino SSH válido (usuario@IP o alias).")
        try:
            servidor = _preguntar(
                "Acceso SSH al VPS (usuario@IP o alias; vacío para salir)", default="", show_default=False
            ).strip()
        except typer.Abort:
            servidor = ""
        if not servidor:
            _aviso_echo("Sin VPS: no se ha importado nada.")
            raise typer.Exit(code=2)
    if identity is not None and not identity.expanduser().is_file():
        fallar(f"no existe el fichero de clave '{identity}'.")
    if dominio is not None:
        dominio = dominio.strip().lower()
        if not _DOMINIO_RE.match(dominio):
            fallar(f"'{dominio}' no parece un dominio válido (p. ej. ejemplo.com).")

    control_dir = Path(tempfile.mkdtemp(prefix="wie-importar-"))
    control_path = control_dir / "control"
    ssh_opts = _ssh_options(identity, port, control_path)
    remoto = _Remoto(servidor, ssh_opts)
    try:
        _secundario_echo(
            f"Conectando con {servidor} por SSH (si la clave está cifrada, SSH te pedirá la passphrase)...",
            err=True,
        )
        try:
            _conectar(servidor, ssh_opts, identity, port)
            plan = _preparar_plan(remoto, servidor, respaldo, dominio, as_json)
        except _ImportarError as exc:
            fallar(str(exc))
        if plan is None:
            _aviso_echo("Sin cambios: no se ha importado nada.")
            raise typer.Exit(code=2)

        if as_json:
            typer.echo(json.dumps(_plan_json(plan, respaldo), ensure_ascii=False, indent=2))
            return

        _mostrar_resumen(plan, respaldo)
        if not _si("¿Aplicar estos cambios en el VPS? [s/n]"):
            _aviso_echo("Cancelado: no se ha cambiado nada en el VPS.")
            raise typer.Exit(code=2)

        _ejecutar(remoto, plan, respaldo)
    finally:
        _close_control_master(control_path, servidor)


def _exigir_sin_root(remoto: _Remoto, **limite) -> None:
    """Comprueba que WordPress no se va a ejecutar como root: carga PHP que la web escribe.

    En modo «runuser» deja además en `remoto` la carpeta personal del dueño.
    """
    datos = _parse_claves(
        remoto.ok(f"O={shlex.quote(remoto.owner)}\n" + _DUENO_SCRIPT,
                  "mirar quién es el dueño del sitio", como_dueno=False, sitio=False, **limite)
    )
    owner, ruta, uid = remoto.owner, finding.limpio(remoto.root), datos.get("uid", "")
    if owner == "root" or (uid.isdigit() and int(uid) == 0):
        raise _ComoRoot(
            f"el dueño del sitio {ruta} es «{owner}», con uid 0: WordPress y sus plugins se "
            "ejecutarían como root, así que no toco nada. El sitio no debe ser de root: dale un "
            "usuario propio (en WordOps, www-data) y vuelve a intentarlo."
        )
    if not uid.isdigit():
        raise _ImportarError(
            f"no pude saber el uid de «{owner}», el dueño del sitio {ruta}: no toco nada."
        )
    if remoto.modo != "runuser":
        return
    if datos.get("runuser") != "yes":
        raise _ComoRoot(
            f"falta runuser en el servidor: sin él no puedo actuar como «{owner}», el dueño del "
            "sitio, y como root no ejecuto WordPress. Instala util-linux o entra con un usuario "
            "con sudo."
        )
    remoto.home = datos.get("home", "")
    if not remoto.home.startswith("/"):
        raise _ImportarError(f"no sé cuál es la carpeta personal de «{owner}»: no toco nada.")


def _leer_sitio(
    remoto: _Remoto, *, sin_root: bool = False, timeout: int | None = None
) -> tuple[dict, dict]:
    """Permisos y estado del WordPress de `remoto.root`; deja `remoto` listo para actuar.

    Con `sin_root` no ejecuta WordPress como root: entrando así usa `runuser`, y
    si el dueño del sitio tiene uid 0 lanza `_ImportarError`.

    Con `timeout`, cada orden al VPS tiene ese límite en segundos, y WP-CLI uno algo
    menor en el servidor, para que un sitio colgado no deje procesos allí.
    """
    limite, en_el_servidor = {}, ""
    if timeout is not None:
        limite = {"timeout": timeout}
        en_el_servidor = (  # sin esto, `$WIE_LIMITE` queda vacía en el script
            "command -v timeout >/dev/null 2>&1 && "
            f'WIE_LIMITE="timeout -k 5 {max(timeout - 15, 1)}"\n'
        )
    permisos = _parse_claves(
        remoto.ok(f"R={shlex.quote(remoto.root)}\n" + _PERMISOS_SCRIPT, "comprobar los permisos",
                  como_dueno=False, sitio=False, **limite)
    )
    remoto.me = permisos.get("me", "")
    remoto.owner = permisos.get("owner", "")
    remoto.group = permisos.get("group", "")
    if permisos.get("me") == remoto.owner:
        remoto.modo = "directo"
    elif permisos.get("sudo_owner") == "yes":
        remoto.modo = "sudo"
    elif permisos.get("me") == "root":
        remoto.modo = "runuser" if sin_root else "root"
    else:
        raise _ImportarError(
            f"el sitio es de '{remoto.owner}' y entras como '{permisos.get('me')}' sin sudo. "
            "Entra con el dueño del sitio o con un usuario con sudo sin contraseña."
        )
    if sin_root:
        _exigir_sin_root(remoto, **limite)

    info = _parse_claves(
        remoto.ok(en_el_servidor + _INFO_SCRIPT, "leer el estado del WordPress", **limite)
    )
    if not info.get("wpbin"):
        raise _ImportarError(
            "no hay WP-CLI en el VPS. Instálalo (https://wp-cli.org) o usa WordOps, que lo trae."
        )
    remoto.wpbin = info["wpbin"]
    return permisos, info


def _rutas(candidatos) -> str:
    """Las rutas de los sitios, para un mensaje: son texto del servidor."""
    return ", ".join(finding.limpio(c["path"]) for c in candidatos)


def _buscar_por_home(
    remoto: _Remoto, dominio: str, sin_dominio, candidatos, *, sin_root: bool = False
) -> dict:
    """El único sitio sin dominio en la ruta cuyo `home` es `dominio`."""
    encontrados = []
    for c in sin_dominio:
        remoto.root, remoto.cfg = c["path"] or "", c["wp_config_path"] or ""
        try:
            _, info = _leer_sitio(remoto, sin_root=sin_root)
        except _ComoRoot:
            raise
        except _ImportarError:
            continue  # sin poder leerlo no se sabe de qué dominio es
        if _dominio_de_url(info.get("home", "")) == dominio.removeprefix("www."):
            encontrados.append(c)
    if len(encontrados) == 1:
        return encontrados[0]
    if encontrados:
        rutas = _rutas(encontrados)
        raise _ImportarError(
            f"varios WordPress tienen «{dominio}» como `home`: {rutas}. "
            "Ejecuta sin --json para elegir uno."
        )
    rutas = _rutas(candidatos)
    raise _ImportarError(
        f"ningún WordPress del VPS es «{dominio}» ni por su ruta ni por su `home` (hay: {rutas}). "
        "Revisa [sitio] o ejecuta sin --json para elegirlo de la lista."
    )


def _dominio_por_home(
    dominio: str | None, home: str, ruta: str, *, as_json: bool, escribe: bool, verbo: str
) -> str | None:
    """Dominio de un sitio cuya ruta no lo revela: manda el `home` de WordPress.

    Devuelve None si el usuario no lo confirma. Del `home` solo se muestra el
    host: la URL puede llevar una clave.
    """
    ruta = finding.limpio(ruta)
    real = _dominio_de_url(home)
    if real:
        if not dominio or dominio.removeprefix("www.") == real:
            return real
        mensaje = f"pediste «{dominio}», pero el `home` del WordPress de {ruta} es «{real}»."
        if as_json or escribe:
            raise _ImportarError(f"{mensaje} Revisa [sitio].")
        _aviso_echo(f"Aviso: {mensaje} Sigo con «{real}».", err=True)
        return real
    if as_json:
        raise _ImportarError(
            f"no se ha podido comprobar el dominio del WordPress de {ruta} (su `home` está vacío "
            "o no es válido). Comprueba que su base de datos responde o ejecuta sin --json para "
            "confirmarlo."
        )
    if dominio:
        confirmado = _si(
            f"No se ha podido comprobar el dominio del WordPress de {ruta}. "
            f"¿{verbo} en él como «{dominio}»? [s/n]"
        )
        return dominio if confirmado else None
    while True:
        try:
            dominio = _preguntar(
                f"Dominio del sitio en {ruta} (no se ha podido comprobar)",
                default="", show_default=False,
            ).strip().lower()
        except typer.Abort:
            return None
        if not dominio:
            return None
        if _DOMINIO_RE.match(dominio):
            return dominio
        _error_echo("Error: escribe un dominio válido, p. ej. ejemplo.com.")


def _localizar_sitio(
    remoto: _Remoto,
    dominio: str | None,
    as_json: bool,
    exigir_escritura: bool = True,
    verbo: str = "Importar",
    sin_root: bool = False,
) -> tuple[str, dict, dict] | None:
    """Busca el WordPress en el VPS y deja `remoto` listo para actuar sobre él.

    Devuelve (dominio, permisos, información), o None si el usuario no elige
    ninguno. Con `exigir_escritura=False` no pide `tar` ni permisos de escritura.
    Con `sin_root` no ejecuta WordPress como root (ver `_leer_sitio`).
    Los errores hablan de `--domain` si el verbo es «Importar»; si no, de los
    argumentos `[servidor] [sitio]`, y el dominio devuelto es el del sitio abierto:
    el que revela la ruta o, si no lo revela, el de su `home`.
    """
    importando = verbo == "Importar"
    if not as_json:
        _secundario_echo("Buscando WordPress en el VPS...")
    with _make_progress() as progress:
        progress.add_task("Buscando WordPress", total=None)
        r = remoto.run(_DESCUBRIR_SCRIPT, como_dueno=False, sitio=False, timeout=300)
        candidatos = _parse_exportar_candidates(r.stdout)
        wordops = "WORDOPS" in r.stdout.splitlines()
        if not candidatos:
            # Sin permisos de lectura en /var/www: se reintenta con sudo si lo hay.
            r = remoto.run(
                f"sudo -n sh -c {shlex.quote(_DESCUBRIR_SCRIPT)} 2>/dev/null",
                como_dueno=False,
                sitio=False,
                timeout=300,
            )
            candidatos = _parse_exportar_candidates(r.stdout)
            wordops = wordops or "WORDOPS" in r.stdout.splitlines()
    if not candidatos:
        if not importando:
            encontrado = "WordOps está instalado, pero no" if wordops else "no"
            raise _ImportarError(
                f"{encontrado} encontré ningún WordPress en el VPS (busqué en el home, /var/www "
                "y /home). Comprueba que [servidor] es el correcto y que entras con un usuario "
                "que pueda leer sus sitios."
            )
        if wordops:
            raise _ImportarError(
                "WordOps está instalado, pero no encontré ningún sitio WordPress en el VPS "
                "(busqué en el home, /var/www y /home). Crea uno limpio: "
                "`sudo wo site create <dominio> --wp`."
            )
        raise _ImportarError(
            "no encontré WordOps ni ningún WordPress en el VPS (busqué en el home, "
            "/var/www y /home). Instala primero un WordPress limpio."
        )
    if wordops and not as_json:
        _secundario_echo("WordOps detectado en el VPS (sitios en /var/www).")
    if as_json:
        if not dominio:
            elegido = candidatos[0] if len(candidatos) == 1 else None
        elif importando:
            elegido = _exact_candidate(dominio, candidatos)
        else:
            con_ese = _sitios_de(dominio, candidatos)
            if len(con_ese) > 1:
                rutas = _rutas(con_ese)
                raise _ImportarError(
                    f"hay varios WordPress de «{dominio}»: {rutas}. "
                    "Ejecuta sin --json para elegir uno."
                )
            elegido = con_ese[0] if con_ese else None
            sin_dominio = [c for c in candidatos if not _dominio_de(c)]
            if elegido is None and sin_dominio:
                # Con un solo sitio, su `home` se comprueba después.
                elegido = (
                    candidatos[0] if len(candidatos) == 1
                    else _buscar_por_home(
                        remoto, dominio, sin_dominio, candidatos, sin_root=sin_root
                    )
                )
        if elegido is None:
            if importando:
                raise _ImportarError("indica --domain con el sitio del VPS donde importar.")
            rutas = _rutas(candidatos)
            if dominio:
                raise _ImportarError(
                    f"'{dominio}' no está entre los WordPress del VPS (encontrados: {rutas}): "
                    "revisa [sitio] o ejecuta sin --json para elegirlo de la lista."
                )
            raise _ImportarError(
                f"falta el argumento [sitio]: hay varios WordPress en el VPS: {rutas}. "
                f"Indica el dominio de aquel donde {verbo.lower()}."
            )
    else:
        elegir = _elegir_sitio if importando else _elegir_sitio_a_abrir
        elegido = elegir(candidatos, dominio, verbo)
        if elegido is None:
            return None
    remoto.root = elegido["path"] or ""
    remoto.cfg = elegido["wp_config_path"] or ""
    revelado = None if importando else _dominio_de(elegido)
    dominio = revelado or dominio  # manda el del sitio abierto, no el escrito

    if importando and not dominio:
        propuesto = (elegido["domain"] or "").lower()
        if as_json:
            dominio = propuesto
        while not dominio or not _DOMINIO_RE.match(dominio):
            if as_json:
                raise _ImportarError("indica --domain: la ruta del sitio no revela el dominio.")
            try:
                dominio = _preguntar(
                    f"Dominio del sitio [{propuesto}]" if propuesto else "Dominio del sitio",
                    default=propuesto, show_default=False,
                ).strip().lower()
            except typer.Abort:
                return None
            if not _DOMINIO_RE.match(dominio):
                _error_echo("Error: escribe un dominio válido, p. ej. ejemplo.com.")

    permisos, info = _leer_sitio(remoto, sin_root=sin_root)
    if exigir_escritura and info.get("tar_gzip") != "yes":
        raise _ImportarError("faltan tar o gzip en el VPS.")
    if exigir_escritura and (
        info.get("root_writable") != "yes" or info.get("config_writable") != "yes"
    ):
        raise _ImportarError(
            f"como '{remoto.owner}' no se puede escribir en la raíz del sitio o en wp-config.php."
        )
    if not importando and not revelado:
        dominio = _dominio_por_home(
            dominio, info.get("home", ""), remoto.root,
            as_json=as_json, escribe=exigir_escritura, verbo=verbo,
        )
        if dominio is None:
            return None
    return dominio, permisos, info


def _preparar_plan(
    remoto: _Remoto, servidor: str, respaldo: Respaldo, dominio: str | None, as_json: bool
) -> Plan | None:
    """Fase B en solo lectura: sitio, permisos, estado del WordPress y preguntas."""
    sitio = _localizar_sitio(remoto, dominio, as_json)
    if sitio is None:
        return None
    dominio, permisos, info = sitio
    vps_prefix = _leer_prefijo((info.get("prefix_line") or "").encode()) or "?"
    fecha = datetime.now().strftime("%Y%m%d-%H%M%S")
    initial = "wp-content-initial" if info.get("initial_exists") != "yes" else f"wp-content-initial-{fecha}"
    free_kb = info.get("free_kb", "")
    plan = Plan(
        domain=dominio,
        root=remoto.root,
        cfg=remoto.cfg,
        owner=remoto.owner,
        modo=remoto.modo,
        wp_version=info.get("wp_version") or "?",
        php=info.get("php") or "?",
        vps_prefix=vps_prefix,
        vps_home=info.get("home", ""),
        posts=int(info["posts"]) if info.get("posts", "").isdigit() else 999,
        users=int(info["users"]) if info.get("users", "").isdigit() else 999,
        free_bytes=int(free_kb) * 1024 if free_kb.isdigit() else None,
        wo=permisos.get("wo") == "yes",
        sudo_root=permisos.get("sudo_root") == "yes",
        redis=permisos.get("redis") == "yes",
        vps_object_cache=info.get("vps_object_cache") == "yes",
        backups_dir=_carpeta_respaldos(remoto.root, remoto.cfg, info.get("home_dir", ""), dominio, fecha),
        initial_name=initial,
        new_prefix=respaldo.prefix,
        ip=_ip_del_servidor(servidor),
    )

    if as_json:
        return plan

    _texto_echo(
        f"WordPress del VPS: {plan.root} (WordPress {plan.wp_version}, PHP {plan.php}, "
        f"prefijo '{plan.vps_prefix}', dueño '{plan.owner}', Redis: {'sí' if plan.redis else 'no'})."
    )
    if not plan.limpio:
        _error_echo(
            f"Error: el WordPress del VPS no parece limpio ({plan.posts} entradas/páginas, "
            f"{plan.users} usuarios). Su contenido se sustituirá."
        )
        if not _si("¿Seguro que quieres importar encima? [s/n]"):
            return None
    necesario = respaldo.wp_content_bytes + 2 * respaldo.sql_bytes + 100 * 1024 * 1024
    if plan.free_bytes is not None and plan.free_bytes < necesario:
        _error_echo(
            f"Error: en el VPS quedan {_humano(plan.free_bytes)} libres y hacen falta unos "
            f"{_humano(necesario)}."
        )
        if not _si("¿Continuar igualmente? [s/n]"):
            return None

    plan.new_prefix = _pedir_prefijo(respaldo.prefix)
    admin = _pedir_admin()
    if admin:
        plan.admin_login, plan.admin_email, plan.admin_password = admin
    return plan


def _plan_json(plan: Plan, respaldo: Respaldo) -> dict:
    return {
        "command": "importar",
        "mode": "plan",
        "backup": {
            "zip": str(respaldo.zip_path),
            "prefix": respaldo.prefix,
            "site_url": respaldo.site_url,
            "tables": len(respaldo.tables),
            "sql_bytes": respaldo.sql_bytes,
            "wp_content_files": respaldo.wp_content_files,
            "wp_content_bytes": respaldo.wp_content_bytes,
        },
        "vps": {
            "domain": plan.domain,
            "root": plan.root,
            "wp_config_path": plan.cfg,
            "owner": plan.owner,
            "mode": plan.modo,
            "wordpress_version": plan.wp_version,
            "php_version": plan.php,
            "prefix": plan.vps_prefix,
            "home": plan.vps_home,
            "posts_and_pages": plan.posts,
            "users": plan.users,
            "vps_clean": plan.limpio,
            "free_bytes": plan.free_bytes,
            "wordops": plan.wo,
            "redis": plan.redis,
            "ip": plan.ip,
        },
        "actions": {
            "backups_dir": plan.backups_dir,
            "initial_wp_content": plan.initial_name,
            "prefix": plan.new_prefix,
        },
    }


def _mostrar_resumen(plan: Plan, respaldo: Respaldo) -> None:
    origen = (urlparse(respaldo.site_url or "").hostname or "?").lower()
    _texto_echo("")
    _texto_echo("Resumen de lo que se va a hacer en el VPS:")
    filas = [
        f"Sitio: {plan.domain} en {plan.root}",
        f"Respaldo: {respaldo.zip_path.name} (origen {origen})",
        f"1. Guardar el WordPress limpio en {plan.backups_dir} (BD y wp-config.php)",
        f"2. Mover wp-content a {plan.initial_name} y subir el del respaldo "
        f"({_humano(respaldo.wp_content_bytes)})",
        f"3. Vaciar la base de datos e importar la del respaldo ({len(respaldo.tables)} tablas)",
        f"4. Prefijo de tablas: '{respaldo.prefix}' → '{plan.new_prefix}'"
        if plan.new_prefix != respaldo.prefix
        else f"4. Prefijo de tablas: se mantiene '{respaldo.prefix}'",
        f"5. URL: {origen} → {plan.domain}" if origen not in {"?", plan.domain} else "5. URL: sin cambios",
        f"6. Administrador nuevo: {plan.admin_login} ({plan.admin_email})"
        if plan.admin_login
        else "6. Administrador nuevo: no",
        "7. Comprobar que WordPress carga, vaciar las cachés de este sitio y probar Redis "
        f"(si Redis Object Cache no tiene prefijo, se añade WP_REDIS_PREFIX «{plan.domain}:»)",
        "8. Probar el sitio contra la IP del VPS y revisar el DNS",
        f"Para revertir quedan {plan.backups_dir} y {plan.initial_name}.",
    ]
    for fila in filas:
        _secundario_echo(f"  {fila}")


def _ejecutar(remoto: _Remoto, plan: Plan, respaldo: Respaldo) -> None:
    """Fase C con revertir ante errores o cancelación, y después la fase D."""
    estado = _Estado()

    def interrumpir(signum, frame):
        raise _Interrumpido(signum)

    anteriores = {}
    for nombre in ("SIGHUP", "SIGTERM"):
        sig = getattr(signal, nombre, None)
        if sig is not None:
            anteriores[sig] = signal.signal(sig, interrumpir)
    try:
        try:
            hecho = _aplicar(remoto, plan, respaldo, estado)
        except _Interrumpido as exc:
            _intentar_revertir(remoto, plan, estado, preguntar=False, interactivo=False)
            raise typer.Exit(code=128 + exc.signum) from None
        except KeyboardInterrupt:
            _aviso_echo("Importación cancelada.")
            _intentar_revertir(remoto, plan, estado, preguntar=True)
            raise typer.Exit(code=130) from None
        except _ImportarError as exc:
            _error_echo(f"Error: {exc}")
            _intentar_revertir(remoto, plan, estado, preguntar=True)
            raise typer.Exit(code=1) from None
    finally:
        for sig, anterior in anteriores.items():
            signal.signal(sig, anterior)

    _exito_echo(
        f"Importación aplicada: {hecho.get('tablas', 0)} tablas, prefijo '{hecho.get('prefijo')}'."
    )

    if plan.ip:
        _texto_echo(f"Probando el sitio contra la IP del VPS ({plan.ip}), antes del DNS...")
        bien, notas = _probar_web(plan.domain, plan.ip)
        if bien:
            _exito_echo("El sitio responde: " + "; ".join(notas))
        else:
            _error_echo("Error: el sitio no responde bien: " + "; ".join(notas))
            if _si("¿Revertir el VPS al WordPress limpio inicial? [s/n]"):
                _intentar_revertir(remoto, plan, estado, preguntar=False)
                raise typer.Exit(code=1)
        _texto_echo("Revisando el DNS...")
        _explicar_dns(plan.domain, plan.ip, _evaluar_dns(plan.domain, plan.ip))
    else:
        _aviso_echo("No pude saber la IP del VPS: no se ha probado el sitio ni el DNS.")

    if plan.wo:
        _secundario_echo(
            f"SSL: cuando el DNS apunte al VPS, ejecuta en el VPS `sudo wo site update {plan.domain} --le`."
        )
    _secundario_echo(f"Para revertir quedan {plan.backups_dir} y {plan.root}/{plan.initial_name}.")
    if _si("¿Borrar ya el respaldo inicial y wp-content-initial? [s/n]"):
        remoto.ok(
            f"B={shlex.quote(plan.backups_dir)}\nINI={shlex.quote(plan.initial_name)}\n"
            'rm -rf "$B" "$R/$INI"\nrmdir "$(dirname "$B")" 2>/dev/null; true\n',
            "borrar el respaldo inicial",
        )
        _exito_echo("Respaldo inicial y wp-content-initial borrados.")
    _exito_echo(f"Listo: {plan.domain} importado en el VPS.")
    for aviso in hecho.get("cache", {}).get("avisos", []):
        _aviso_echo(aviso)


def _intentar_revertir(
    remoto: _Remoto, plan: Plan, estado: _Estado, *, preguntar: bool, interactivo: bool = True
) -> None:
    if not estado.respaldo:
        _aviso_echo("No se había cambiado nada en el VPS.")
        return
    if preguntar:
        try:
            revertir = _si("¿Revertir el VPS al WordPress limpio inicial? [s/n]", default="s")
        except _Interrumpido:
            # Terminal cerrado o SIGTERM con la pregunta abierta: se revierte sin preguntar.
            revertir, interactivo = True, False
        if not revertir:
            _aviso_echo(
                f"Sin revertir. El estado inicial está en {plan.backups_dir} y {plan.root}/{plan.initial_name}."
            )
            return
    # Mientras se revierte, ni Ctrl+C ni el cierre del terminal lo cortan a medias.
    anteriores = {}
    for nombre in ("SIGINT", "SIGHUP", "SIGTERM"):
        sig = getattr(signal, nombre, None)
        if sig is not None:
            anteriores[sig] = signal.signal(sig, signal.SIG_IGN)
    try:
        _revertir(remoto, plan, estado)
        _exito_echo("VPS revertido al WordPress limpio inicial.")
    except _ImportarError as exc:
        _error_echo(
            f"Error: no se pudo revertir del todo ({exc}). El estado inicial está en "
            f"{plan.backups_dir} y {plan.root}/{plan.initial_name}."
        )
        return
    finally:
        for sig, previo in anteriores.items():
            signal.signal(sig, previo)
    # Revertido: el respaldo inicial ya es igual que el VPS. Sin nadie delante
    # (terminal cerrado) se conserva; si estás, se ofrece borrarlo.
    try:
        borrar = interactivo and _si(
            f"El respaldo inicial ({plan.backups_dir}) ya no hace falta. ¿Borrarlo? [s/n]", default="s"
        )
    except _Interrumpido:
        borrar = False
    if borrar:
        remoto.run(
            f"B={shlex.quote(plan.backups_dir)}\n"
            'rm -rf "$B"\nrmdir "$(dirname "$B")" 2>/dev/null; true\n'
        )
        _exito_echo("Respaldo inicial borrado: en el VPS no queda nada de esta importación.")
    else:
        _secundario_echo(f"El respaldo inicial sigue en {plan.backups_dir}.")
