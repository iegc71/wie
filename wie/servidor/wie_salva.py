#!/usr/bin/env python3
"""wie-salva: salvas de sitios WordPress en el propio servidor (con restic).

Se instala en /usr/local/sbin/wie-salva y corre como root. Solo usa la
biblioteca estándar y funciona con Python 3.10. `wie salva` (en el Mac) lo
instala y lo llama por SSH; también se puede usar a mano entrando al servidor.

Un repositorio restic por sitio. Retención en cascada: 7 diarias, 4 semanales
y 4 mensuales. Las salvas puntuales (antes de restaurar) caducan a los 4 meses.

Del wp-config.php solo se piden el nombre de la base de datos y el prefijo.
La base de datos se vuelca y se importa como root por el socket local.

Cada orden escribe un JSON en stdout; los mensajes de progreso van a stderr.
Salida: 0 bien, 1 error, 3 hay otra salva en marcha.
"""

from __future__ import annotations

import argparse
import bz2
import hashlib
import json
import os
import platform
import re
import secrets
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

try:  # El programa corre en Linux; en Windows solo se importa para las pruebas.
    import fcntl
    import pwd
except ImportError:  # pragma: no cover
    fcntl = pwd = None

VERSION = "2"
RESTIC_VERSION = "0.20.0"
RESTIC_SHA256 = {
    "aarch64": ("arm64", "1188daded239bccb5952a01d2ad33e77a0d3dc34f9d9fc1e7fdda618d44938ef"),
    "x86_64": ("amd64", "0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7"),
}

DIARIAS, SEMANALES, MENSUALES = 7, 4, 4
MESES_PUNTUAL = 4
TAG_SALVA, TAG_PUNTUAL = "salva", "puntual"

# Rutas configurables por entorno solo para las pruebas (sudo limpia el entorno).
ETC = Path(os.environ.get("WIE_ETC", "/etc/wie"))
ESTADO = Path(os.environ.get("WIE_ESTADO", "/var/lib/wie"))
CACHE = Path(os.environ.get("WIE_CACHE", "/var/cache/wie"))
SYSTEMD = Path(os.environ.get("WIE_SYSTEMD", "/etc/systemd/system"))
RESTIC = os.environ.get("WIE_RESTIC", "/usr/local/lib/wie/restic")
DESTINO_PREDETERMINADO = os.environ.get("WIE_DESTINO", "/var/www/wie-salvas")
PROGRAMA = "/usr/local/sbin/wie-salva"
NGINX_CACHE = Path(os.environ.get("WIE_NGINX_CACHE", "/var/run/nginx-cache"))
NGINX_SITIOS = Path(os.environ.get("WIE_NGINX_SITIOS", "/etc/nginx/sites-available"))

CONFIG = ETC / "salvas.json"
CLAVE = ETC / "salvas.key"

# Dentro de la raíz del sitio. No se salvan; updraft y debug.log se conservan
# del sitio actual al restaurar.
EXCLUIDOS = (
    "wp-content/updraft",
    "wp-content/cache",
    "wp-content/et-cache",
    "wp-content/debug.log",
    ".maintenance",
)
CONSERVAR_AL_RESTAURAR = ("wp-content/updraft", "wp-content/debug.log")
TRABAJO = ".wie-restaurar"
NOMBRE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")
HORA_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
DOMINIO_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)
FALLOS_WEB = (
    b"Error establishing a database connection",
    b"There has been a critical error",
    "Ha habido un error crítico".encode(),
    b"Fatal error",
)


class Fallo(Exception):
    """Error con un mensaje que dice qué pasó y qué hacer."""


class Ocupado(Fallo):
    pass


def log(mensaje: str) -> None:
    try:
        print(mensaje, file=sys.stderr, flush=True)
    except OSError:  # se cortó la conexión SSH: se sigue trabajando
        pass


def humano(n: float) -> str:
    for unidad in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unidad}" if unidad == "B" else f"{n:.1f} {unidad}"
        n /= 1024
    return f"{n:.1f} TB"


def ejecutar(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, check=False, **kw)
    except FileNotFoundError as exc:
        raise Fallo(f"no se encontró el programa '{cmd[0]}' en el servidor.") from exc


def motivo(r: subprocess.CompletedProcess) -> str:
    texto = r.stderr or r.stdout or ""
    if isinstance(texto, bytes):
        texto = texto.decode("utf-8", "replace")
    lineas = [l.strip() for l in texto.splitlines() if l.strip()]
    return " | ".join(lineas[-3:]) if lineas else f"código {r.returncode}"


# ---------------------------------------------------------------------------
# Retención
# ---------------------------------------------------------------------------


def sumar_meses(fecha: datetime, meses: int) -> datetime:
    total = fecha.month - 1 + meses
    anio, mes = fecha.year + total // 12, total % 12 + 1
    bisiesto = anio % 4 == 0 and (anio % 100 != 0 or anio % 400 == 0)
    dias = [31, 29 if bisiesto else 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31][mes - 1]
    return fecha.replace(year=anio, month=mes, day=min(fecha.day, dias))


def clasificar(salvas: list[tuple[str, datetime]]) -> dict[str, str]:
    """{id: nivel} de las salvas que se conservan, en cascada 7 + 4 + 4.

    Las 7 diarias más recientes (la última de cada día); de lo anterior, una
    por semana; y de lo anterior a eso, una por mes. Lo que no aparece sobra.
    Se calcula solo con las fechas que existen: repetir salvas no reinicia nada.
    """
    pendientes = sorted(salvas, key=lambda s: s[1], reverse=True)
    niveles = (
        ("diaria", DIARIAS, lambda f: f.date()),
        ("semanal", SEMANALES, lambda f: f.isocalendar()[:2]),
        ("mensual", MENSUALES, lambda f: (f.year, f.month)),
    )
    conservar: dict[str, str] = {}
    for nivel, maximo, periodo in niveles:
        elegidas: list[tuple[str, datetime]] = []
        ultimo = None
        for ident, fecha in pendientes:
            if periodo(fecha) != ultimo:
                if len(elegidas) == maximo:
                    break
                elegidas.append((ident, fecha))
                ultimo = periodo(fecha)
        if not elegidas:
            break
        for ident, _ in elegidas:
            conservar[ident] = nivel
        corte = elegidas[-1][1].date()
        pendientes = [s for s in pendientes if s[1].date() < corte]
    return conservar


def sobran(salvas: list[dict], ahora: datetime) -> list[str]:
    """IDs a borrar: las programadas fuera de la cascada y las puntuales caducadas."""
    programadas = [(s["id"], s["fecha"]) for s in salvas if s["tag"] == TAG_SALVA]
    conservar = clasificar(programadas)
    fuera = [i for i, _ in programadas if i not in conservar]
    fuera += [
        s["id"]
        for s in salvas
        if s["tag"] == TAG_PUNTUAL and sumar_meses(s["fecha"], MESES_PUNTUAL) <= ahora
    ]
    return fuera


# ---------------------------------------------------------------------------
# Volúmenes y destino
# ---------------------------------------------------------------------------

_FS_DATOS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "nfs", "nfs4", "cifs"}
_MONTAJES_FUERA = ("/boot", "/snap", "/var/lib/docker", "/var/snap", "/proc", "/sys", "/run", "/dev")


def volumenes_de(findmnt_json: str) -> list[dict]:
    """Volúmenes donde se puede escribir, a partir de `findmnt --json --list`."""
    salida = []
    for fs in json.loads(findmnt_json or "{}").get("filesystems", []):
        destino = fs.get("target") or ""
        opciones = (fs.get("options") or "").split(",")
        if fs.get("fstype") not in _FS_DATOS or "ro" in opciones:
            continue
        if any(destino == m or destino.startswith(m + "/") for m in _MONTAJES_FUERA):
            continue
        salida.append(
            {
                "montaje": destino,
                "dispositivo": fs.get("source") or "",
                "libre": int(fs.get("avail") or 0),
                "tamano": int(fs.get("size") or 0),
                "uuid": fs.get("uuid") or "",
            }
        )
    return salida


def sin_montar_de(lsblk_json: str) -> list[dict]:
    """Discos o particiones sin montar: solo para mencionarlos."""
    libres = []

    def montados(nodo: dict) -> bool:
        puntos = nodo.get("mountpoints") or [nodo.get("mountpoint")]
        return any(puntos) or any(montados(h) for h in nodo.get("children") or [])

    def recorrer(nodo: dict) -> None:
        hijos = nodo.get("children") or []
        if nodo.get("type") in {"disk", "part"}:
            if not montados(nodo) and not hijos:
                libres.append({"nombre": nodo.get("name"), "tamano": nodo.get("size"), "fstype": nodo.get("fstype")})
        for h in hijos:
            recorrer(h)

    for disco in json.loads(lsblk_json or "{}").get("blockdevices", []):
        recorrer(disco)
    return libres


def volumenes(web: str = "/var/www") -> dict:
    r = ejecutar(
        ["findmnt", "--json", "--list", "--bytes", "--real", "-o", "TARGET,SOURCE,FSTYPE,SIZE,AVAIL,UUID,OPTIONS"],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise Fallo(f"no pude listar los volúmenes ({motivo(r)}).")
    lista = volumenes_de(r.stdout)
    sitios = montaje_de(web, lista)
    for v in lista:
        v["de_los_sitios"] = v["montaje"] == sitios
    l = ejecutar(["lsblk", "--json", "-o", "NAME,TYPE,FSTYPE,SIZE,MOUNTPOINT"], capture_output=True, text=True)
    return {
        "volumenes": lista,
        "sin_montar": sin_montar_de(l.stdout) if l.returncode == 0 else [],
        "predeterminado": DESTINO_PREDETERMINADO,
        "libre_predeterminado": libre_en(DESTINO_PREDETERMINADO),
        "zona": datetime.now().astimezone().tzname(),
    }


def montaje_de(ruta: str, lista: list[dict]) -> str:
    """El punto de montaje que contiene `ruta` (el más largo que coincida)."""
    real = os.path.realpath(ruta)
    candidatos = [
        v["montaje"] for v in lista
        if real == v["montaje"] or real.startswith(v["montaje"].rstrip("/") + "/")
    ]
    return max(candidatos, key=len, default="/")


def libre_en(ruta: str) -> int:
    actual = os.path.realpath(ruta)
    while not os.path.exists(actual):
        actual = os.path.dirname(actual)
    return shutil.disk_usage(actual).free


def validar_destino(destino: str, sitios: dict) -> str:
    """Ruta real del destino; falla si está dentro de un sitio (accesible por web)."""
    if not destino.startswith("/"):
        raise Fallo(f"la ubicación '{destino}' debe ser una ruta absoluta.")
    real = os.path.realpath(destino)
    if real == "/":
        raise Fallo("la raíz del sistema no sirve como ubicación de las salvas.")
    partes = Path(real).parts
    if "htdocs" in partes or "public_html" in partes:
        raise Fallo(f"'{destino}' está dentro de una carpeta web: las salvas quedarían expuestas.")
    for nombre, sitio in sitios.items():
        raiz = os.path.realpath(sitio["raiz"])
        carpeta = os.path.dirname(raiz)
        prohibidas = [raiz] + ([carpeta] if os.path.basename(carpeta) == nombre else [])
        for p in prohibidas:
            if real == p or real.startswith(p + "/"):
                raise Fallo(f"'{destino}' está dentro del sitio {nombre}; elige una ubicación fuera.")
    return real


def datos_de_volumen(destino: str) -> tuple[str, str]:
    """(punto de montaje, UUID) del volumen donde está el destino."""
    actual = destino
    while not os.path.ismount(actual):
        actual = os.path.dirname(actual)
    uuid = ""
    if shutil.which("findmnt"):
        r = ejecutar(["findmnt", "-n", "-o", "UUID", "--target", actual], capture_output=True, text=True)
        uuid = r.stdout.strip() if r.returncode == 0 else ""
    return actual, uuid


def comprobar_volumen(config: dict) -> None:
    """Si el volumen de las salvas no está montado, se falla: nada de llenar otro disco."""
    montaje = config.get("montaje") or "/"
    if montaje == "/":
        return
    if not os.path.ismount(montaje):
        raise Fallo(f"el volumen de las salvas ({montaje}) no está montado.")
    if config.get("uuid"):
        _, uuid = datos_de_volumen(montaje)
        if uuid and uuid != config["uuid"]:
            raise Fallo(f"en {montaje} hay un volumen distinto del de las salvas.")


# ---------------------------------------------------------------------------
# Configuración, estado y bloqueo
# ---------------------------------------------------------------------------


def leer_json(ruta: Path, defecto: dict) -> dict:
    try:
        return json.loads(ruta.read_text())
    except FileNotFoundError:
        return dict(defecto)
    except (OSError, ValueError) as exc:
        raise Fallo(f"no pude leer {ruta} ({exc}).") from exc


def escribir_json(ruta: Path, datos: dict) -> None:
    ruta.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporal = ruta.with_suffix(ruta.suffix + ".tmp")
    temporal.write_text(json.dumps(datos, ensure_ascii=False, indent=2))
    temporal.chmod(0o600)
    temporal.replace(ruta)


def leer_config() -> dict:
    config = leer_json(CONFIG, {})
    if not config:
        raise Fallo("las salvas no están configuradas: ejecuta `wie salva programar`.")
    return config


def sitio_de(config: dict, nombre: str) -> dict:
    if nombre not in config.get("sitios", {}):
        hay = ", ".join(sorted(config.get("sitios", {}))) or "ninguno"
        raise Fallo(f"'{nombre}' no está en las salvas. Sitios: {hay}.")
    return config["sitios"][nombre]


def anotar(nombre: str, **datos) -> None:
    ruta = ESTADO / "estado.json"
    estado = leer_json(ruta, {})
    estado.setdefault(nombre, {}).update(datos)
    escribir_json(ruta, estado)


class Bloqueo:
    """Solo una operación de salvas a la vez."""

    def __enter__(self):
        ESTADO.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.fichero = open(ESTADO / "candado", "w")
        try:
            fcntl.flock(self.fichero, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self.fichero.close()
            raise Ocupado("hay otra salva o restauración en marcha; inténtalo en unos minutos.") from None
        return self

    def __exit__(self, *_):
        self.fichero.close()


# ---------------------------------------------------------------------------
# restic
# ---------------------------------------------------------------------------


def repo_de(config: dict, nombre: str) -> str:
    return os.path.join(config["destino"], nombre)


def restic(repo: str, *args: str, **kw) -> subprocess.CompletedProcess:
    entorno = dict(os.environ)
    entorno.update(
        RESTIC_REPOSITORY=repo,
        RESTIC_PASSWORD_FILE=str(CLAVE),
        RESTIC_CACHE_DIR=str(CACHE),
    )
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    return ejecutar([RESTIC, *args], env=entorno, **kw)


def restic_ok(repo: str, accion: str, *args: str, **kw) -> subprocess.CompletedProcess:
    r = restic(repo, *args, **kw)
    if r.returncode != 0:
        raise Fallo(f"falló restic al {accion} ({motivo(r)}).")
    return r


def asegurar_repo(repo: str) -> None:
    if (Path(repo) / "config").is_file():
        restic(repo, "unlock")  # solo quita bloqueos huérfanos
        restic_ok(repo, "abrir las salvas (¿clave distinta?)", "cat", "config")
        return
    Path(repo).mkdir(parents=True, exist_ok=True, mode=0o700)
    restic_ok(repo, "crear el repositorio", "init")


def parsear_fecha(texto: str) -> datetime:
    """Fecha de restic (RFC 3339 con nanosegundos) en hora local."""
    limpio = re.sub(r"(\.\d{6})\d+", r"\1", texto.replace("Z", "+00:00"))
    return datetime.fromisoformat(limpio).astimezone()


def salvas_de(repo: str) -> list[dict]:
    if not (Path(repo) / "config").is_file():
        return []
    r = restic_ok(repo, "listar las salvas", "snapshots", "--json", "--no-lock")
    salida = []
    for s in json.loads(r.stdout or "[]") or []:
        etiquetas = s.get("tags") or []
        tag = TAG_PUNTUAL if TAG_PUNTUAL in etiquetas else TAG_SALVA
        salida.append(
            {
                "id": s["id"],
                "corto": s.get("short_id") or s["id"][:8],
                "fecha": parsear_fecha(s["time"]),
                "tag": tag,
                "bytes": (s.get("summary") or {}).get("total_bytes_processed"),
            }
        )
    return sorted(salida, key=lambda s: s["fecha"], reverse=True)


def buscar_salva(repo: str, ident: str) -> dict:
    coinciden = [s for s in salvas_de(repo) if s["id"].startswith(ident)]
    if len(coinciden) != 1 or len(ident) < 6:
        raise Fallo(f"no encuentro la salva '{ident}'.")
    return coinciden[0]


# ---------------------------------------------------------------------------
# WordPress y base de datos
# ---------------------------------------------------------------------------


def dueno_de(ruta: str) -> str:
    return pwd.getpwuid(os.stat(ruta).st_uid).pw_name


def wp(sitio: dict, *args: str, selectivo: bool = False, **kw) -> subprocess.CompletedProcess:
    """WP-CLI como el dueño del sitio.

    Con `selectivo`, Redis Object Cache solo borra las claves de su prefijo.
    """
    wpbin = os.environ.get("WIE_WP") or shutil.which("wp") or "/usr/local/bin/wp"
    cmd = [*shlex.split(wpbin), f"--path={sitio['raiz']}", "--skip-plugins", "--skip-themes", *args]
    if selectivo:  # dentro de sudo, que limpia el entorno
        cmd = ["env", "WP_REDIS_SELECTIVE_FLUSH=1", *cmd]
    if os.geteuid() == 0:
        dueno = dueno_de(sitio["raiz"])
        cmd = ["sudo", "-n", "-u", dueno, "-H", *cmd] if dueno != "root" else [*cmd, "--allow-root"]
    kw.setdefault("capture_output", True)
    kw.setdefault("text", True)
    return ejecutar(cmd, **kw)


def config_get(sitio: dict, constante: str) -> str:
    """Un dato no secreto de wp-config.php (nombre de la BD o prefijo)."""
    assert constante in {"DB_NAME", "table_prefix"}
    r = wp(sitio, "config", "get", constante)
    valor = r.stdout.strip().splitlines()[-1].strip() if r.stdout.strip() else ""
    if r.returncode != 0 or not valor:
        patron = (
            r"""^\s*\$table_prefix\s*=\s*(['"])(.*?)\1"""
            if constante == "table_prefix"
            else r"""^\s*define\(\s*(['"])DB_NAME\1\s*,\s*(['"])(.*?)\2"""
        )
        with open(sitio["config"], errors="replace") as fichero:
            for linea in fichero:
                m = re.match(patron, linea)
                if m:
                    return m.group(m.lastindex)
        raise Fallo(f"no pude leer {constante} del wp-config.php ({motivo(r)}).")
    return valor


def nombre_bd(sitio: dict) -> str:
    base = config_get(sitio, "DB_NAME")
    if not re.match(r"^[A-Za-z0-9_$-]{1,64}$", base):
        raise Fallo("el nombre de la base de datos tiene caracteres no admitidos.")
    return base


def _sql_cmd() -> list[str]:
    return shlex.split(os.environ.get("WIE_SQL") or shutil.which("mariadb") or "mysql")


def _dump_cmd() -> list[str]:
    return shlex.split(os.environ.get("WIE_DUMP") or shutil.which("mariadb-dump") or "mysqldump")


def sql(consulta: str, base: str | None = None) -> str:
    cmd = [*_sql_cmd(), "--batch", "--skip-column-names"] + ([base] if base else [])
    r = ejecutar(cmd, input=consulta, capture_output=True, text=True)
    if r.returncode != 0:
        raise Fallo(f"falló la base de datos ({motivo(r)}).")
    return r.stdout


def volcar(base: str, destino: Path) -> None:
    with open(destino, "wb") as salida:
        os.chmod(destino, 0o600)
        r = ejecutar(
            [*_dump_cmd(), "--single-transaction", "--quick", "--routines", "--triggers", "--events",
             "--hex-blob", "--default-character-set=utf8mb4", "--skip-dump-date", base],
            stdout=salida, stderr=subprocess.PIPE,
        )
    if r.returncode != 0:
        raise Fallo(f"falló el volcado de la base de datos ({motivo(r)}).")
    comprobar_volcado(destino)


def comprobar_volcado(ruta: Path) -> None:
    with open(ruta, "rb") as f:
        f.seek(0, os.SEEK_END)
        f.seek(max(0, f.tell() - 400))
        if b"-- Dump completed" not in f.read():
            raise Fallo("el volcado de la base de datos está incompleto.")


def comillas(nombre: str) -> str:
    return "`" + nombre.replace("`", "``") + "`"


def vaciar_bd(base: str) -> None:
    ordenes = ["SET FOREIGN_KEY_CHECKS=0;"]
    for linea in sql("SHOW FULL TABLES;", base).splitlines():
        nombre, _, tipo = linea.partition("\t")
        ordenes.append(f"DROP {'VIEW' if tipo == 'VIEW' else 'TABLE'} IF EXISTS {comillas(nombre)};")
    sql("\n".join(ordenes), base)


def importar_bd(base: str, volcado: Path) -> None:
    with open(volcado, "rb") as entrada:
        r = ejecutar([*_sql_cmd(), "--default-character-set=utf8mb4", base], stdin=entrada, capture_output=True)
    if r.returncode != 0:
        raise Fallo(f"falló al importar la base de datos ({motivo(r)}).")


def contar_tablas(base: str) -> int:
    return len(sql("SHOW FULL TABLES;", base).splitlines())


def version_wp(raiz: str) -> str:
    try:
        texto = (Path(raiz) / "wp-includes" / "version.php").read_text(errors="replace")
    except OSError:
        return ""
    m = re.search(r"\$wp_version = '([^']+)'", texto)
    return m.group(1) if m else ""


def contar_ficheros(raiz: str) -> tuple[int, int]:
    """(ficheros, bytes) de la raíz sin lo excluido."""
    ficheros = total = 0
    for carpeta, subcarpetas, nombres in os.walk(raiz):
        relativa = os.path.relpath(carpeta, raiz)
        relativa = "" if relativa == "." else relativa + "/"
        subcarpetas[:] = [d for d in subcarpetas if relativa + d not in EXCLUIDOS]
        for n in nombres:
            if relativa + n in EXCLUIDOS:
                continue
            try:
                total += os.lstat(os.path.join(carpeta, n)).st_size
                ficheros += 1
            except FileNotFoundError:
                pass
    return ficheros, total


# ---------------------------------------------------------------------------
# Salvar
# ---------------------------------------------------------------------------


def en_curso(sitio: dict) -> Path:
    """Marca de una restauración a medias."""
    return Path(os.path.realpath(sitio["raiz"])).parent / TRABAJO / "en-curso.json"


def salvar(config: dict, nombre: str, tag: str = TAG_SALVA, fecha: str | None = None) -> dict:
    sitio = sitio_de(config, nombre)
    if tag == TAG_SALVA and en_curso(sitio).exists():
        raise Fallo(f"hay una restauración a medias en {nombre}: ejecuta `wie salva recuperar`.")
    raiz = os.path.realpath(sitio["raiz"])
    cfg = os.path.realpath(sitio["config"])
    if not os.path.isfile(os.path.join(raiz, "wp-includes", "version.php")) or not os.path.isfile(cfg):
        raise Fallo(f"ya no hay un WordPress en {raiz}.")
    repo = repo_de(config, nombre)
    asegurar_repo(repo)
    etapa = ESTADO / "etapa" / nombre
    shutil.rmtree(etapa, ignore_errors=True)
    etapa.mkdir(parents=True, mode=0o700)
    etapa = Path(os.path.realpath(etapa))
    try:
        log(f"[{nombre}] volcando la base de datos...")
        base = nombre_bd(sitio)
        volcar(base, etapa / "database.sql")
        ficheros, total = contar_ficheros(raiz)
        conf = os.path.join(os.path.dirname(raiz), "conf")
        rutas = [raiz, str(etapa)]
        if not cfg.startswith(raiz + "/"):
            rutas.append(cfg)
        if os.path.isdir(conf):
            rutas.append(conf)
        manifiesto = {
            "sitio": nombre,
            "raiz": raiz,
            "config": cfg,
            "bd": str(etapa / "database.sql"),
            "wordpress": version_wp(raiz),
            "prefijo": config_get(sitio, "table_prefix"),
            "tablas": contar_tablas(base),
            "ficheros": ficheros,
            "bytes": total + (etapa / "database.sql").stat().st_size,
        }
        (etapa / "manifiesto.json").write_text(json.dumps(manifiesto))
        log(f"[{nombre}] guardando {ficheros} ficheros ({humano(total)}) y la base de datos...")
        args = ["backup", "--json", "--host", "wie", "--tag", tag]
        for ex in EXCLUIDOS:
            args += ["--exclude", f"{raiz}/{ex}"]
        if fecha:
            args += ["--time", fecha]
        r = restic(repo, *args, "--", *rutas)
        if r.returncode not in (0, 3):
            raise Fallo(f"falló restic al salvar ({motivo(r)}).")
        resumen = {}
        for linea in r.stdout.splitlines():
            try:
                dato = json.loads(linea)
            except ValueError:
                continue
            if dato.get("message_type") == "summary":
                resumen = dato
        ident = resumen.get("snapshot_id", "")
        if not ident:
            raise Fallo(f"restic no creó la salva ({motivo(r)}).")
        aviso = "" if r.returncode == 0 else "algunos ficheros no se pudieron leer"
        if aviso and tag == TAG_PUNTUAL:
            raise Fallo(f"la salva puntual quedó incompleta: {aviso}.")
        return {
            "sitio": nombre,
            "id": ident,
            "ficheros": ficheros,
            "bytes": manifiesto["bytes"],
            "nuevo": resumen.get("data_added_packed", resumen.get("data_added", 0)),
            "aviso": aviso,
        }
    finally:
        shutil.rmtree(etapa, ignore_errors=True)


def rotar(config: dict, nombre: str, ahora: datetime) -> int:
    repo = repo_de(config, nombre)
    fuera = sobran(salvas_de(repo), ahora)
    if fuera:
        restic_ok(repo, "borrar las salvas antiguas", "forget", "--prune", *fuera)
    return len(fuera)


def salvar_varios(config: dict, nombres: list[str], programada: bool, fecha: str | None = None) -> dict:
    """Salva cada sitio por separado: el fallo de uno no detiene a los demás."""
    resultados = []
    for nombre in nombres:
        try:
            r = salvar(config, nombre, fecha=fecha)
            if programada and not r["aviso"]:  # solo se borra tras una salva correcta
                ahora = (datetime.fromisoformat(fecha) if fecha else datetime.now()).astimezone()
                r["borradas"] = rotar(config, nombre, ahora)
            anotar(nombre, ultima_ok=datetime.now().astimezone().isoformat(timespec="seconds"), error="")
        except Fallo as exc:
            log(f"[{nombre}] ERROR: {exc}")
            r = {"sitio": nombre, "error": str(exc)}
            anotar(nombre, ultimo_error=datetime.now().astimezone().isoformat(timespec="seconds"), error=str(exc))
        resultados.append(r)
    return {"resultados": resultados}


def activos(config: dict) -> list[str]:
    return [n for n, s in config.get("sitios", {}).items() if s.get("activo", True)]


def comprobar(config: dict, nombres: list[str]) -> dict:
    resultados = []
    for nombre in nombres:
        repo = repo_de(config, nombre)
        if not (Path(repo) / "config").is_file():
            continue
        log(f"[{nombre}] verificando las salvas...")
        r = restic(repo, "check", "--read-data-subset=10%")
        anotar(nombre, comprobada=datetime.now().astimezone().isoformat(timespec="seconds"),
               comprobacion_ok=r.returncode == 0)
        resultados.append({"sitio": nombre, "ok": r.returncode == 0, "detalle": "" if r.returncode == 0 else motivo(r)})
    return {"resultados": resultados}


def programada(config: dict) -> dict:
    """Lo que ejecuta el temporizador: salvar, rotar y, cada semana, verificar."""
    try:
        comprobar_volumen(config)
    except Fallo as exc:
        for nombre in activos(config):
            anotar(nombre, ultimo_error=datetime.now().astimezone().isoformat(timespec="seconds"), error=str(exc))
        raise
    salida = salvar_varios(config, activos(config), programada=True)
    estado = leer_json(ESTADO / "estado.json", {})
    ahora = datetime.now().astimezone()
    for nombre in activos(config):
        ultima = estado.get(nombre, {}).get("comprobada")
        if not ultima or (ahora - datetime.fromisoformat(ultima)).days >= 7:
            comprobar(config, [nombre])
    return salida


# ---------------------------------------------------------------------------
# Listar y estado
# ---------------------------------------------------------------------------


def lista(config: dict, nombres: list[str]) -> dict:
    sitios = []
    for nombre in nombres:
        repo = repo_de(config, nombre)
        salvas = salvas_de(repo)
        niveles = clasificar([(s["id"], s["fecha"]) for s in salvas if s["tag"] == TAG_SALVA])
        filas = []
        for s in salvas:
            puntual = s["tag"] == TAG_PUNTUAL
            filas.append(
                {
                    "id": s["corto"],
                    "fecha": s["fecha"].isoformat(timespec="minutes"),
                    "tipo": "puntual" if puntual else niveles.get(s["id"], "por rotar"),
                    "bytes": s["bytes"],
                    "caduca": sumar_meses(s["fecha"], MESES_PUNTUAL).date().isoformat() if puntual else None,
                }
            )
        sitios.append(
            {
                "sitio": nombre,
                "activo": config["sitios"][nombre].get("activo", True),
                "salvas": filas,
                "ocupa": tamano_carpeta(repo),
                "a_medias": en_curso(config["sitios"][nombre]).exists(),
            }
        )
    return {"destino": config["destino"], "sitios": sitios}


def tamano_carpeta(ruta: str) -> int:
    total = 0
    for carpeta, _, nombres in os.walk(ruta):
        for n in nombres:
            try:
                total += os.lstat(os.path.join(carpeta, n)).st_size
            except FileNotFoundError:
                pass
    return total


def estado_general(config: dict) -> dict:
    anotado = leer_json(ESTADO / "estado.json", {})
    ahora = datetime.now().astimezone()
    sitios = []
    for nombre, sitio in config.get("sitios", {}).items():
        datos = anotado.get(nombre, {})
        ultima = datos.get("ultima_ok")
        horas = (ahora - datetime.fromisoformat(ultima)).total_seconds() / 3600 if ultima else None
        sitios.append(
            {
                "sitio": nombre,
                "activo": sitio.get("activo", True),
                "ultima": ultima,
                "atrasada": sitio.get("activo", True) and (horas is None or horas > 48),
                "error": datos.get("error", ""),
                "comprobada": datos.get("comprobada"),
                "comprobacion_ok": datos.get("comprobacion_ok"),
                "ocupa": tamano_carpeta(repo_de(config, nombre)),
                "a_medias": en_curso(sitio).exists(),
            }
        )
    try:
        comprobar_volumen(config)
        volumen_error = ""
    except Fallo as exc:
        volumen_error = str(exc)
    temporizador = ""
    if shutil.which("systemctl"):
        r = ejecutar(["systemctl", "is-active", "wie-salva.timer"], capture_output=True, text=True)
        temporizador = r.stdout.strip()
    return {
        "destino": config["destino"],
        "hora": config.get("hora"),
        "zona": datetime.now().astimezone().tzname(),
        "libre": libre_en(config["destino"]),
        "volumen_error": volumen_error,
        "temporizador": temporizador,
        "sitios": sitios,
    }


def info() -> dict:
    """Lo que ya hay configurado (para `programar`); vacío si es la primera vez."""
    config = leer_json(CONFIG, {})
    if not config:
        return {"version": VERSION, "configurado": False, "sitios": {}, "clave": CLAVE.is_file()}
    estado = leer_json(ESTADO / "estado.json", {})
    hoy = datetime.now().astimezone().date()
    sitios = {}
    for nombre, sitio in config.get("sitios", {}).items():
        ultima = estado.get(nombre, {}).get("ultima_ok")
        sitios[nombre] = {
            **sitio,
            "ultima": ultima,
            "salva_de_hoy": bool(ultima) and datetime.fromisoformat(ultima).date() == hoy,
        }
    return {
        "version": VERSION,
        "configurado": True,
        "destino": config["destino"],
        "hora": config.get("hora"),
        "sitios": sitios,
        "clave": CLAVE.is_file(),
    }


# ---------------------------------------------------------------------------
# Configurar, temporizador, mover y quitar
# ---------------------------------------------------------------------------


def instalar_restic() -> dict:
    binario = Path(RESTIC)
    if binario.is_file():
        r = ejecutar([str(binario), "version"], capture_output=True, text=True)
        if f"restic {RESTIC_VERSION} " in r.stdout:
            return {"restic": RESTIC_VERSION, "instalado": False}
    maquina = platform.machine()
    if maquina not in RESTIC_SHA256:
        raise Fallo(f"no hay un restic previsto para la arquitectura {maquina}.")
    arquitectura, huella = RESTIC_SHA256[maquina]
    url = (
        f"https://github.com/restic/restic/releases/download/v{RESTIC_VERSION}/"
        f"restic_{RESTIC_VERSION}_linux_{arquitectura}.bz2"
    )
    log(f"Descargando restic {RESTIC_VERSION} ({arquitectura})...")
    try:
        with urllib.request.urlopen(url, timeout=120) as respuesta:
            datos = respuesta.read()
    except OSError as exc:
        raise Fallo(f"no pude descargar restic ({exc}).") from exc
    if hashlib.sha256(datos).hexdigest() != huella:
        raise Fallo("el restic descargado no coincide con su suma SHA-256; no se instala.")
    binario.parent.mkdir(parents=True, exist_ok=True)
    temporal = binario.with_suffix(".tmp")
    temporal.write_bytes(bz2.decompress(datos))
    temporal.chmod(0o755)
    temporal.replace(binario)
    return {"restic": RESTIC_VERSION, "instalado": True}


def hay_repositorios(destino: str) -> bool:
    return os.path.isdir(destino) and any((Path(destino) / n / "config").is_file() for n in os.listdir(destino))


def asegurar_clave(clave: str, destinos: list[str]) -> bool:
    """Crea la clave una sola vez. Devuelve True si es nueva."""
    if CLAVE.is_file():
        return False
    ETC.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not clave:
        for destino in destinos:
            if hay_repositorios(destino):
                raise Fallo(f"falta la clave: en {destino} ya hay salvas cifradas y sin su clave no se abren.")
        clave = secrets.token_hex(32)
        nueva = True
    else:
        nueva = False
    descriptor = os.open(CLAVE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as f:
        f.write(clave + "\n")
    return nueva


def escribir_temporizador(hora: str) -> None:
    SYSTEMD.mkdir(parents=True, exist_ok=True)
    (SYSTEMD / "wie-salva.service").write_text(
        "[Unit]\nDescription=Salvas de sitios WordPress (wie)\nAfter=mariadb.service mysql.service\n\n"
        f"[Service]\nType=oneshot\nExecStart=/usr/bin/python3 {PROGRAMA} programada\n"
        "Nice=10\nIOSchedulingClass=idle\nTimeoutStartSec=6h\n"
    )
    (SYSTEMD / "wie-salva.timer").write_text(
        "[Unit]\nDescription=Salva diaria de sitios WordPress (wie)\n\n"
        f"[Timer]\nOnCalendar=*-*-* {hora}:00\nPersistent=true\n\n[Install]\nWantedBy=timers.target\n"
    )
    if os.environ.get("WIE_SYSTEMD") is None:
        for orden in (["daemon-reload"], ["enable", "--now", "wie-salva.timer"], ["restart", "wie-salva.timer"]):
            r = ejecutar(["systemctl", *orden], capture_output=True, text=True)
            if r.returncode != 0:
                raise Fallo(f"no pude activar el temporizador ({motivo(r)}).")


def mover_repositorios(viejo: str, nuevo: str, nombres: list[str]) -> list[str]:
    """Copia y verifica cada repositorio en la nueva ubicación; no borra el viejo."""
    movidos = []
    for nombre in nombres:
        origen, destino = Path(viejo) / nombre, Path(nuevo) / nombre
        if not (origen / "config").is_file():
            continue
        if destino.exists():
            raise Fallo(f"{destino} ya existe; no se sobrescribe nada.")
        if libre_en(nuevo) < tamano_carpeta(str(origen)) * 1.1:
            raise Fallo(f"no hay espacio en {nuevo} para las salvas de {nombre}.")
        log(f"[{nombre}] copiando las salvas a {nuevo}...")
        shutil.copytree(origen, destino)
        restic_ok(str(destino), "verificar la copia", "check")
        movidos.append(nombre)
    return movidos


def configurar(datos: dict) -> dict:
    """Guarda los sitios elegidos sin quitar los que ya estaban."""
    actual = leer_json(CONFIG, {})
    sitios = dict(actual.get("sitios", {}))
    for s in datos.get("sitios", []):
        nombre = s["nombre"]
        if not NOMBRE_RE.match(nombre):
            raise Fallo(f"nombre de sitio no válido: {nombre!r}.")
        sitios[nombre] = {"raiz": s["raiz"], "config": s["config"], "activo": True}
    if not sitios:
        raise Fallo("no hay ningún sitio que salvar.")
    hora = datos.get("hora") or actual.get("hora") or "03:00"
    if not HORA_RE.match(hora):
        raise Fallo(f"hora no válida: {hora!r} (usa HH:MM).")
    destino = validar_destino(datos.get("destino") or actual.get("destino") or DESTINO_PREDETERMINADO, sitios)
    viejo = actual.get("destino")
    # Antes de crear nada: sin el volumen montado, la carpeta nacería en el disco del sistema
    # y quedaría guardado como si fuera el de las salvas.
    if viejo and (destino == viejo or datos.get("mover")):
        comprobar_volumen(actual)
    clave_nueva = asegurar_clave(datos.get("clave") or "", [d for d in (viejo, destino) if d])
    Path(destino).mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(destino, 0o700)
    movidos: list[str] = []
    if viejo and viejo != destino and datos.get("mover"):
        movidos = mover_repositorios(viejo, destino, list(sitios))
    montaje, uuid = datos_de_volumen(destino)
    config = {"destino": destino, "montaje": montaje, "uuid": uuid, "hora": hora, "sitios": sitios}
    for nombre in sitios:
        asegurar_repo(repo_de(config, nombre))
    escribir_json(CONFIG, config)
    escribir_temporizador(hora)
    return {
        "destino": destino,
        "hora": hora,
        "clave_nueva": clave_nueva,
        "movidos": movidos,
        "anterior": viejo if viejo and viejo != destino else None,
    }


def borrar_antiguas(config: dict, viejo: str) -> dict:
    """Borra de la ubicación anterior solo los repositorios ya copiados a la actual."""
    viejo = os.path.realpath(viejo)
    if viejo == config["destino"]:
        raise Fallo("esa es la ubicación actual de las salvas.")
    borrados = []
    for nombre in config.get("sitios", {}):
        repo_viejo = Path(viejo) / nombre
        if (repo_viejo / "config").is_file() and (Path(config["destino"]) / nombre / "config").is_file():
            shutil.rmtree(repo_viejo)
            borrados.append(nombre)
    if os.path.isdir(viejo) and not os.listdir(viejo):
        os.rmdir(viejo)
    return {"borrados": borrados}


def quitar(config: dict, nombre: str, borrar: bool) -> dict:
    sitio = sitio_de(config, nombre)
    if borrar:
        repo = repo_de(config, nombre)
        if en_curso(sitio).exists():
            raise Fallo("hay una restauración a medias en ese sitio; recupérala antes de borrar.")
        if (Path(repo) / "config").is_file():
            shutil.rmtree(repo)
        del config["sitios"][nombre]
    else:
        sitio["activo"] = False
    escribir_json(CONFIG, config)
    return {"sitio": nombre, "borradas": borrar}


def olvidar(config: dict, nombre: str, ident: str) -> dict:
    """Borra una salva puntual concreta (las programadas solo las retira la rotación)."""
    repo = repo_de(config, nombre)
    salva = buscar_salva(repo, ident)
    if salva["tag"] != TAG_PUNTUAL:
        raise Fallo("solo se pueden borrar a mano las salvas puntuales.")
    restic_ok(repo, "borrar la salva", "forget", "--prune", salva["id"])
    return {"borrada": salva["corto"]}


# ---------------------------------------------------------------------------
# Probar y restaurar
# ---------------------------------------------------------------------------


def manifiesto_de(repo: str, ident: str, nombre: str) -> dict:
    ruta = os.path.join(os.path.realpath(ESTADO), "etapa", nombre, "manifiesto.json")
    r = restic(repo, "dump", "--no-lock", ident, ruta)
    if r.returncode != 0:
        raise Fallo(f"esa salva no tiene manifiesto: no está completa ({motivo(r)}).")
    return json.loads(r.stdout)


def extraer(repo: str, ident: str, manifiesto: dict, carpeta: Path, verificar: bool = False) -> None:
    """Deja en `carpeta` htdocs/ y database.sql de la salva. No toca el sitio."""
    log("Extrayendo los ficheros...")
    args = ["restore", f"{ident}:{manifiesto['raiz']}", "--target", str(carpeta / "htdocs")]
    restic_ok(repo, "extraer los ficheros", *args, *(["--verify"] if verificar else []))
    log("Extrayendo la base de datos...")
    with open(carpeta / "database.sql", "wb") as salida:
        os.chmod(carpeta / "database.sql", 0o600)
        r = restic(repo, "dump", ident, manifiesto["bd"], stdout=salida, stderr=subprocess.PIPE,
                   capture_output=False, text=False)
    if r.returncode != 0:
        raise Fallo(f"no pude extraer la base de datos ({motivo(r)}).")
    comprobar_volcado(carpeta / "database.sql")


def probar(config: dict, nombre: str, ident: str | None) -> dict:
    """Restaura en una carpeta y una BD temporales, comprueba y borra todo."""
    sitio_de(config, nombre)
    repo = repo_de(config, nombre)
    salvas = salvas_de(repo)
    if not salvas:
        raise Fallo(f"{nombre} todavía no tiene ninguna salva.")
    salva = buscar_salva(repo, ident) if ident else salvas[0]
    manifiesto = manifiesto_de(repo, salva["id"], nombre)
    carpeta = Path(config["destino"]) / f".prueba-{nombre}"
    shutil.rmtree(carpeta, ignore_errors=True)
    if libre_en(config["destino"]) < manifiesto["bytes"] * 1.3:
        raise Fallo(f"no hay espacio para la prueba (hacen falta {humano(manifiesto['bytes'] * 1.3)}).")
    base = f"wie_prueba_{secrets.token_hex(4)}"
    creada = False
    try:
        carpeta.mkdir(mode=0o700)
        extraer(repo, salva["id"], manifiesto, carpeta, verificar=True)
        log("Importando en una base de datos temporal...")
        sql(f"CREATE DATABASE {comillas(base)};")
        creada = True
        importar_bd(base, carpeta / "database.sql")
        tablas = contar_tablas(base)
        ficheros, _ = contar_ficheros(str(carpeta / "htdocs"))
        problemas = []
        if tablas != manifiesto["tablas"]:
            problemas.append(f"la salva tenía {manifiesto['tablas']} tablas y se importaron {tablas}")
        if ficheros < manifiesto["ficheros"] * 0.99:
            problemas.append(f"la salva tenía {manifiesto['ficheros']} ficheros y salieron {ficheros}")
        if not (carpeta / "htdocs" / "wp-includes" / "version.php").is_file():
            problemas.append("faltan los ficheros de WordPress")
        return {
            "sitio": nombre,
            "id": salva["corto"],
            "fecha": salva["fecha"].isoformat(timespec="minutes"),
            "ok": not problemas,
            "problemas": problemas,
            "tablas": tablas,
            "ficheros": ficheros,
        }
    finally:
        if creada:
            sql(f"DROP DATABASE IF EXISTS {comillas(base)};")
        shutil.rmtree(carpeta, ignore_errors=True)


def trabajo_de(sitio: dict) -> Path:
    return Path(os.path.realpath(sitio["raiz"])).parent / TRABAJO


def preparar(config: dict, nombre: str, ident: str) -> dict:
    """Extrae la salva junto al sitio. La web sigue funcionando y nada cambia."""
    sitio = sitio_de(config, nombre)
    if en_curso(sitio).exists():
        raise Fallo("hay una restauración a medias: ejecuta antes `wie salva recuperar`.")
    repo = repo_de(config, nombre)
    salva = buscar_salva(repo, ident)
    manifiesto = manifiesto_de(repo, salva["id"], nombre)
    raiz = os.path.realpath(sitio["raiz"])
    if manifiesto["raiz"] != raiz:
        log(f"Aviso: la salva es de {manifiesto['raiz']} y el sitio está ahora en {raiz}.")
    if os.path.ismount(raiz):
        raise Fallo(f"{raiz} es un punto de montaje: no se puede intercambiar.")
    necesario = manifiesto["bytes"] * 1.3
    if libre_en(os.path.dirname(raiz)) < necesario:
        raise Fallo(f"no hay espacio junto al sitio (hacen falta {humano(necesario)}).")
    carpeta = trabajo_de(sitio)
    shutil.rmtree(carpeta, ignore_errors=True)
    carpeta.mkdir(mode=0o700)
    try:
        extraer(repo, salva["id"], manifiesto, carpeta)
        # La carpeta de destino la crea restic como root: se iguala a la del sitio.
        actual = os.stat(raiz)
        os.chown(carpeta / "htdocs", actual.st_uid, actual.st_gid)
        os.chmod(carpeta / "htdocs", stat.S_IMODE(actual.st_mode))
        (carpeta / "preparada.json").write_text(json.dumps({"id": salva["id"], "manifiesto": manifiesto}))
    except BaseException:
        shutil.rmtree(carpeta, ignore_errors=True)
        raise
    return {
        "sitio": nombre,
        "id": salva["corto"],
        "fecha": salva["fecha"].isoformat(timespec="minutes"),
        "wordpress": manifiesto["wordpress"],
        "wordpress_actual": version_wp(raiz),
        "prefijo": manifiesto["prefijo"],
        "tablas": manifiesto["tablas"],
        "ficheros": manifiesto["ficheros"],
    }


def descartar(config: dict, nombre: str) -> dict:
    sitio = sitio_de(config, nombre)
    if en_curso(sitio).exists():
        raise Fallo("hay una restauración a medias: no se descarta, usa `recuperar`.")
    shutil.rmtree(trabajo_de(sitio), ignore_errors=True)
    return {"sitio": nombre, "descartada": True}


def probar_web(dominio: str) -> bool | None:
    """¿Responde la web en este mismo servidor? None si no se puede saber."""
    if not shutil.which("curl") or os.environ.get("WIE_SIN_WEB"):
        return None
    respondio = False
    for esquema, puerto in (("https", 443), ("http", 80)):
        r = ejecutar(
            ["curl", "-sS", "-k", "--max-time", "60", "--resolve", f"{dominio}:{puerto}:127.0.0.1",
             "-o", "-", "-w", "\n%{http_code}", f"{esquema}://{dominio}/"],
            capture_output=True,
        )
        cuerpo, _, codigo = r.stdout.rpartition(b"\n")
        codigo = codigo.decode(errors="replace").strip()
        if codigo in {"", "000"}:
            continue
        if any(f in cuerpo for f in FALLOS_WEB) or codigo.startswith("5"):
            return False
        if codigo[0] in "23":
            respondio = True
    return True if respondio else None


def carga_wordpress(sitio: dict) -> str:
    """'' si WordPress carga; si no, el motivo."""
    r = wp(sitio, "eval", "echo 'WIE_CARGA_OK';")
    return "" if "WIE_CARGA_OK" in r.stdout else motivo(r)


def poner_mantenimiento(raiz: str) -> None:
    # time() en cada petición: el aviso no caduca a los 10 minutos.
    ruta = Path(raiz) / ".maintenance"
    ruta.write_text("<?php $upgrading = time(); ?>")
    ruta.chmod(0o644)


def quitar_mantenimiento(raiz: str) -> None:
    Path(raiz, ".maintenance").unlink(missing_ok=True)


# El mismo PHP que usa `_vaciar_objetos` en wie/importar.py. Del prefijo solo se dice si
# lo hay: puede salir de una clave de wp-config.php.
_PHP_CONTENIDO = r'echo "\nWIE_C=", WP_CONTENT_DIR, "\n";'
_PHP_PREFIJO = (
    '$p = defined("WP_REDIS_PREFIX") && trim((string) WP_REDIS_PREFIX) !== ""; '
    '$s = defined("WP_REDIS_SELECTIVE_FLUSH") && WP_REDIS_SELECTIVE_FLUSH; '
    r'echo "WIE_P=", $p ? ($s ? "si" : "total") : "no", "\n";'
)


def marca_de(sitio: dict, php: str, nombre: str) -> str:
    """El valor de la línea «nombre=…» que imprime ese PHP; vacío si no respondió."""
    r = wp(sitio, "eval", php, selectivo=True, errors="replace")
    valores = [l[len(nombre) + 1:] for l in r.stdout.split("\n") if l.startswith(nombre + "=")]
    return valores[-1] if valores else ""


def vaciar_objetos(sitio: dict, dominio: str, poner_prefijo: bool) -> None:
    """Vacía la caché de objetos solo si no arrastra la de otros sitios.

    Con `poner_prefijo`, si Redis no tiene ninguno se añade a wp-config.php.
    Sin el texto de los errores de WordPress: puede llevar el prefijo de Redis.
    """
    contenido = marca_de(sitio, _PHP_CONTENIDO, "WIE_C")
    dropin = Path(contenido or Path(sitio["raiz"]) / "wp-content") / "object-cache.php"
    if not dropin.is_file():
        if not contenido:
            log("No vacío la caché de objetos: WordPress no dice dónde está wp-content.")
            return
    elif b"Redis Object Cache" not in dropin.read_bytes():
        log("No vacío la caché de objetos: object-cache.php es de otro plugin.")
        return
    else:
        prefijo = marca_de(sitio, _PHP_PREFIJO, "WIE_P")
        if prefijo == "no" and not poner_prefijo:
            log("No vacío la caché de objetos: Redis no tiene prefijo y vaciarla arrastraría la "
                "de otros sitios.")
            return
        if prefijo == "no":
            config = Path(sitio["config"])
            antes = config.read_bytes()
            r = wp(
                sitio, "config", "set", "WP_REDIS_PREFIX", f"{dominio}:", "--type=constant",
                selectivo=True, errors="replace",
            )
            if r.returncode == 0:
                log(f"Redis: añadido el prefijo {dominio}:")
                return
            if config.read_bytes() != antes:  # se quedó a medias de escribir
                config.write_bytes(antes)
            log("No pude vaciar la caché de objetos: no se pudo añadir el prefijo de Redis.")
            return
        if prefijo != "si":
            log("No vacío la caché de objetos: no puedo asegurar que solo sea la de este sitio "
                "(falta WP_REDIS_SELECTIVE_FLUSH o WordPress no responde).")
            return
    if wp(sitio, "cache", "flush", selectivo=True, errors="replace").returncode != 0:
        log("No pude vaciar la caché de objetos.")


def vaciar_paginas_nginx(clave: bytes) -> None:
    """De cada fichero manda su primera línea KEY:, no lo que diga el cuerpo de la página."""
    if not NGINX_CACHE.is_dir():
        return
    patron = re.compile(rb"KEY: " + clave)
    fallos: list[OSError] = []
    for carpeta, _, ficheros in os.walk(NGINX_CACHE, onerror=fallos.append):
        for nombre in ficheros:
            ruta = os.path.join(carpeta, nombre)
            try:
                if not stat.S_ISREG(os.lstat(ruta).st_mode):
                    continue
                with open(ruta, "rb") as fichero:
                    linea = re.search(rb"^KEY: .*", fichero.read(2000), re.MULTILINE)
                if linea and patron.match(linea.group()):
                    os.unlink(ruta)
            except FileNotFoundError:  # la ha quitado nginx
                continue
            except OSError as exc:
                fallos.append(exc)
    if fallos:
        log("No pude vaciar todas las páginas guardadas en nginx.")


def vaciar_paginas_redis(host: str, clave: bytes) -> None:
    """Las páginas de los sitios `--wpredis`, que están en Redis."""
    try:
        if b"include common/redis-php" not in (NGINX_SITIOS / host).read_bytes():
            return
    except FileNotFoundError:
        return

    def redis(*args) -> bytes:
        r = ejecutar(["redis-cli", *args], capture_output=True)
        if r.returncode != 0:
            raise Fallo("redis-cli ha fallado.")
        return r.stdout

    if redis("ping").strip() != b"PONG":
        raise Fallo("Redis no responde.")
    patron = re.compile(rb"nginx-cache:" + clave)
    for k in redis("--scan", "--pattern", f"nginx-cache:http*{host}/*").split(b"\n"):
        if patron.match(k):
            redis("unlink", k)


def vaciar_paginas(dominio: str) -> None:
    """Las páginas guardadas de ese dominio, con o sin www, y de ningún otro."""
    host = dominio.lower()
    if not DOMINIO_RE.match(host):
        log(f"No vacío las páginas guardadas: '{dominio}' no es un dominio.")
        return
    # La clave es <esquema><método><host><uri>; la «/» final deja fuera a ejemplo.com.mx.
    clave = rf"https?(GET|HEAD)(www\.)?{re.escape(host)}/".encode()
    try:
        vaciar_paginas_nginx(clave)
    except OSError:
        log("No pude vaciar las páginas guardadas en nginx.")
    try:
        vaciar_paginas_redis(host, clave)
    except (Fallo, OSError):
        log("No pude vaciar las páginas guardadas en Redis.")


def vaciar_caches(sitio: dict, dominio: str, *, poner_prefijo: bool = True) -> None:
    """Vacía las cachés de ese sitio, y de ningún otro: Redis y nginx son de todos.

    Una capa que falla se apunta y no corta la restauración.
    """
    try:
        vaciar_objetos(sitio, dominio, poner_prefijo)
    except (Fallo, OSError):
        log("No pude vaciar la caché de objetos.")
    wp(sitio, "transient", "delete", "--all")
    shutil.rmtree(Path(sitio["raiz"]) / "wp-content" / "et-cache", ignore_errors=True)
    vaciar_paginas(dominio)


def marcar(carpeta: Path, datos: dict) -> None:
    escribir = carpeta / "en-curso.json.tmp"
    escribir.write_text(json.dumps(datos))
    escribir.replace(carpeta / "en-curso.json")


def fallo_forzado(paso: str) -> None:
    """Solo para las pruebas: simula un fallo en el paso indicado."""
    if os.environ.get("WIE_FALLAR_EN") == paso:
        raise Fallo(f"fallo forzado en {paso}")


def mover_conservados(origen: Path, destino: Path) -> None:
    """updraft/ y debug.log pasan del sitio actual al que queda en servicio."""
    for relativo in CONSERVAR_AL_RESTAURAR:
        actual, nuevo = origen / relativo, destino / relativo
        if os.path.lexists(actual) and not os.path.lexists(nuevo) and nuevo.parent.is_dir():
            os.rename(actual, nuevo)


def volver_atras(sitio: dict, carpeta: Path, nombre: str) -> None:
    """Deja el sitio como antes de restaurar, sin depender de restic."""
    marca = json.loads((carpeta / "en-curso.json").read_text())
    raiz = Path(os.path.realpath(sitio["raiz"])) if os.path.exists(sitio["raiz"]) else Path(marca["raiz"])
    anterior = carpeta / "anterior"
    if marca.get("bd_tocada"):
        log("Volviendo atrás: base de datos...")
        vaciar_bd(marca["bd"])
        importar_bd(marca["bd"], carpeta / "database.anterior.sql")
    if anterior.is_dir():
        log("Volviendo atrás: ficheros...")
        if raiz.exists():
            mover_conservados(raiz, anterior)
            os.rename(raiz, carpeta / f"descartada-{secrets.token_hex(3)}")
        os.rename(anterior, raiz)
    if marca.get("config_tocada"):
        shutil.copy2(carpeta / "wp-config.anterior", sitio["config"])
        os.chown(sitio["config"], marca["config_uid"], marca["config_gid"])
    quitar_mantenimiento(str(raiz))
    # Sin poner prefijo: wp-config.php tiene que quedar como estaba.
    vaciar_caches(sitio, nombre, poner_prefijo=False)


def aplicar(config: dict, nombre: str, ident: str) -> dict:
    """Restaura la salva preparada, con salva puntual obligatoria y vuelta atrás."""
    sitio = sitio_de(config, nombre)
    carpeta = trabajo_de(sitio)
    repo = repo_de(config, nombre)
    salva = buscar_salva(repo, ident)
    preparada = leer_json(carpeta / "preparada.json", {})
    if preparada.get("id") != salva["id"] or en_curso(sitio).exists():
        raise Fallo("la salva no está preparada; vuelve a empezar la restauración.")
    manifiesto = preparada["manifiesto"]
    raiz = Path(os.path.realpath(sitio["raiz"]))
    base = nombre_bd(sitio)
    prefijo_actual = config_get(sitio, "table_prefix")
    cargaba = not carga_wordpress(sitio)
    web_antes = probar_web(nombre)

    log("Poniendo el sitio en mantenimiento y haciendo la salva puntual...")
    poner_mantenimiento(str(raiz))
    try:
        puntual = salvar(config, nombre, tag=TAG_PUNTUAL)
        volcar(base, carpeta / "database.anterior.sql")
        st = os.stat(sitio["config"])
        shutil.copy2(sitio["config"], carpeta / "wp-config.anterior")
    except BaseException as exc:
        quitar_mantenimiento(str(raiz))
        shutil.rmtree(carpeta, ignore_errors=True)
        raise Fallo(f"no se pudo hacer la salva puntual; no se ha cambiado nada ({exc}).") from exc

    marca = {
        "id": salva["id"], "puntual": puntual["id"], "raiz": str(raiz), "bd": base,
        "config_uid": st.st_uid, "config_gid": st.st_gid, "bd_tocada": False, "config_tocada": False,
    }
    marcar(carpeta, marca)
    try:
        log("Importando la base de datos de la salva...")
        marca["bd_tocada"] = True
        marcar(carpeta, marca)
        vaciar_bd(base)
        fallo_forzado("importar")
        importar_bd(base, carpeta / "database.sql")

        log("Intercambiando los ficheros...")
        nuevo = carpeta / "htdocs"
        cfg_real = os.path.realpath(sitio["config"])
        if cfg_real.startswith(str(raiz) + "/"):
            # cPanel: el wp-config.php actual se queda (contraseña de la BD vigente).
            destino_cfg = nuevo / os.path.relpath(cfg_real, raiz)
            shutil.copy2(cfg_real, destino_cfg)
            os.chown(destino_cfg, st.st_uid, st.st_gid)
        poner_mantenimiento(str(nuevo))
        os.rename(raiz, carpeta / "anterior")
        os.rename(nuevo, raiz)
        mover_conservados(carpeta / "anterior", raiz)
        fallo_forzado("ficheros")

        if manifiesto["prefijo"] != prefijo_actual:
            marca["config_tocada"] = True
            marcar(carpeta, marca)
            r = wp(sitio, "config", "set", "table_prefix", manifiesto["prefijo"], "--type=variable")
            if r.returncode != 0:
                raise Fallo(f"no pude cambiar el prefijo en wp-config.php ({motivo(r)}).")

        log("Comprobando que el sitio funciona...")
        quitar_mantenimiento(str(raiz))
        marca["config_tocada"] = True  # las cachés pueden añadir el prefijo de Redis
        marcar(carpeta, marca)
        vaciar_caches(sitio, nombre)
        fallo_forzado("comprobar")
        error = carga_wordpress(sitio)
        if error and cargaba:
            raise Fallo(f"WordPress no carga con esa salva ({error}).")
        web_despues = probar_web(nombre)
        if web_antes is True and web_despues is False:
            raise Fallo("la web no responde bien con esa salva.")
    except BaseException as exc:
        log(f"Error: {exc}. Volviendo al estado de antes de restaurar...")
        try:
            volver_atras(sitio, carpeta, nombre)
        except BaseException as otro:
            raise Fallo(
                f"falló la restauración ({exc}) y también la vuelta atrás ({otro}). No borres {carpeta}: "
                f"ejecuta `wie salva recuperar`. La salva puntual es {puntual['id'][:8]}."
            ) from otro
        shutil.rmtree(carpeta, ignore_errors=True)
        raise Fallo(f"no se restauró: {exc}. El sitio ha vuelto a como estaba.") from exc
    shutil.rmtree(carpeta, ignore_errors=True)
    return {
        "sitio": nombre,
        "restaurada": salva["corto"],
        "fecha": salva["fecha"].isoformat(timespec="minutes"),
        "puntual": puntual["id"][:8],
        "carga": not error,
        "web": web_despues,
    }


def recuperar(config: dict, nombre: str) -> dict:
    """Termina de volver atrás una restauración interrumpida (reinicio, corte)."""
    sitio = sitio_de(config, nombre)
    carpeta = trabajo_de(sitio)
    if not (carpeta / "en-curso.json").is_file():
        # El intercambio pudo quedarse sin la carpeta del sitio: se busca la marca.
        raise Fallo("no hay ninguna restauración a medias en ese sitio.")
    puntual = json.loads((carpeta / "en-curso.json").read_text()).get("puntual", "")
    volver_atras(sitio, carpeta, nombre)
    shutil.rmtree(carpeta, ignore_errors=True)
    return {"sitio": nombre, "recuperado": True, "puntual": puntual[:8]}


# ---------------------------------------------------------------------------
# Línea de órdenes
# ---------------------------------------------------------------------------


def _interrumpir(signum, _frame):
    raise KeyboardInterrupt(f"señal {signum}")


def analizar(argv: list[str]) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="wie-salva", description="Salvas de sitios WordPress (wie).")
    sub = p.add_subparsers(dest="orden", required=True)
    for orden in ("version", "volumenes", "info", "instalar-restic", "configurar", "programada", "estado", "clave"):
        sub.add_parser(orden)
    for orden in ("salvar", "lista", "comprobar"):
        sub.add_parser(orden).add_argument("--sitio", action="append", default=[])
    for orden in ("probar", "preparar", "aplicar", "olvidar", "descartar", "recuperar", "quitar"):
        s = sub.add_parser(orden)
        s.add_argument("--sitio", required=True)
        if orden in ("probar", "preparar", "aplicar", "olvidar"):
            s.add_argument("--salva", required=orden != "probar")
        if orden == "quitar":
            s.add_argument("--borrar", action="store_true")
    sub.add_parser("borrar-antiguas").add_argument("--ruta", required=True)
    return p.parse_args(argv)


def despachar(a: argparse.Namespace) -> dict:
    if a.orden == "version":
        return {"version": VERSION}
    if a.orden == "volumenes":
        return volumenes()
    if a.orden == "info":
        return info()
    if a.orden == "instalar-restic":
        return instalar_restic()
    if a.orden == "configurar":
        with Bloqueo():
            return configurar(json.loads(sys.stdin.read() or "{}"))
    if a.orden == "clave":
        return {"clave": CLAVE.read_text().strip()}
    config = leer_config()
    if a.orden == "estado":
        return estado_general(config)
    nombres = getattr(a, "sitio", None)
    if a.orden == "lista":
        comprobar_volumen(config)
        for n in nombres:
            sitio_de(config, n)
        return lista(config, nombres or list(config["sitios"]))
    with Bloqueo():
        if a.orden == "programada":
            return programada(config)
        if a.orden != "quitar":
            comprobar_volumen(config)
        if a.orden == "salvar":
            for n in nombres:
                sitio_de(config, n)
            return salvar_varios(config, nombres or activos(config), programada=False)
        if a.orden == "comprobar":
            return comprobar(config, nombres or list(config["sitios"]))
        if a.orden == "probar":
            return probar(config, a.sitio, a.salva)
        if a.orden == "preparar":
            return preparar(config, a.sitio, a.salva)
        if a.orden == "aplicar":
            return aplicar(config, a.sitio, a.salva)
        if a.orden == "olvidar":
            return olvidar(config, a.sitio, a.salva)
        if a.orden == "descartar":
            return descartar(config, a.sitio)
        if a.orden == "recuperar":
            return recuperar(config, a.sitio)
        if a.orden == "quitar":
            return quitar(config, a.sitio, a.borrar)
        return borrar_antiguas(config, a.ruta)


def main(argv: list[str] | None = None) -> int:
    a = analizar(sys.argv[1:] if argv is None else argv)
    os.umask(0o077)
    # Si se corta la conexión SSH, el trabajo termina igualmente.
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, _interrumpir)
    try:
        salida, codigo = despachar(a), 0
        # El temporizador queda como fallido en systemd si algún sitio no se salvó.
        if a.orden == "programada" and any(r.get("error") for r in salida["resultados"]):
            codigo = 1
    except Ocupado as exc:
        salida, codigo = {"error": str(exc)}, 3
    except Fallo as exc:
        salida, codigo = {"error": str(exc)}, 1
    except KeyboardInterrupt:
        salida, codigo = {"error": "operación interrumpida."}, 1
    except (OSError, ValueError, KeyError) as exc:
        salida, codigo = {"error": f"error inesperado: {exc!r}"}, 1
    try:
        print(json.dumps(salida, ensure_ascii=False), flush=True)
    except OSError:
        pass
    return codigo


if __name__ == "__main__":
    sys.exit(main())
