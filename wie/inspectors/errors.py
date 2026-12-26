"""Los errores de PHP que dicen los registros de nginx y `wp-content/debug.log`.

Las líneas llevan IP, URL y datos personales: de ellas solo salen el tipo, el
componente, el fichero, la línea, las veces y la fecha.
"""

from __future__ import annotations

import posixpath
import re
import shlex
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
import wie.cli  # noqa: F401
from wie import finding, importar  # módulos: pueden estar aún a medio importar
from wie.inspectors import wordpress

if TYPE_CHECKING:
    from wie.session import Sitio

NOMBRE = "errors"
_LIMITE = 90  # segundos

# Las líneas salen marcadas con «L» para que ninguna pase por una marca del script.
# De una muy larga se guardan el principio (el tipo) y el final (dónde fue).
_LEER = r"""export LC_ALL=C
printf 'WIE\tahora\t%s\n' "$(date +%s)"
printf 'WIE\tzona\t%s\n' "$(date +%z)"
leer() {
  tail -c 20000000 "$1" | tail -n "$2" | awk '{
    if (length($0) > 4000) $0 = substr($0, 1, 1000) " " substr($0, length($0) - 2999)
    print "L\t" $0
  }'
}
"""
# Recorre los bloques `server` de un fichero de nginx, con sus `location`. Quien lo usa
# define `es_el_sitio(nombre)`, `abre()`, `directiva()` (las palabras en s[1..n]) y
# `cierra()`, que solo debe decir algo si `mio`: así no cuentan los vecinos de fichero.
RECORRIDO = r"""
{
  sub(/#.*/, ""); gsub(/\r/, " "); gsub(/[{};]/, " & ")
  for (i = 1; i <= NF; i++) {
    if ($i == "{") {
      if (!base && n == 1 && s[1] == "server") {
        base = nivel + 1; mio = 0; abre()
      }
      nivel++; n = 0
    } else if ($i == "}") {
      if (base && nivel == base) {
        cierra()
        base = 0
      }
      nivel--; n = 0
    } else if ($i == ";") {
      if (base && s[1] == "server_name")
        for (j = 2; j <= n; j++) if (es_el_sitio(tolower(s[j]))) mio = 1
      if (base) directiva()
      n = 0
    } else s[++n] = $i
  }
}
"""
# Los `error_log` de los bloques del dominio. «-»: uno sirve el sitio sin registro propio.
_BLOQUES = RECORRIDO + r"""
function es_el_sitio(nombre) { return nombre == D }
function abre() { redirige = 0; rutas = "" }
function directiva() {
  if (nivel == base && s[1] == "return") redirige = 1
  if (n > 1 && s[1] == "error_log") {
    ruta = s[2]; gsub(/["\047]/, "", ruta)
    if (ruta ~ /^\// && ruta != "/dev/null") rutas = rutas ruta "\n"
  }
}
function cierra() {
  if (mio && rutas != "") printf "%s", rutas
  else if (mio && !redirige) print "-"
}
"""
# El registro de WordOps es solo de este sitio («propio»); el del vhost puede ser de
# varios. Como root solo se lee lo que, resueltos los enlaces, está en /var/log.
_SCRIPT_NGINX = r"""
estado=; VISTOS=
mirar() {
  if [ ! -e "$1" ]; then estado=no_existe; return 0; fi
  T=$(readlink -f "$1" 2>/dev/null)
  [ -n "$T" ] && printf '%s\n' "$VISTOS" | grep -qxF -- "$T" && return 0
  VISTOS=$(printf '%s\n%s' "$VISTOS" "$T")
  case "$T" in
    /var/log/*)
      if [ -f "$T" ] && [ -r "$T" ]; then
        printf 'WIE\tregistro\t%s\n' "$2"; leer "$T" 5000; [ -n "$estado" ] || estado=ok
      else estado=ilegible
      fi;;
    *) estado=fuera;;
  esac
}
if [ "$W" = 1 ] && [ -e "/var/log/nginx/$D.error.log" ]; then
  mirar "/var/log/nginx/$D.error.log" 1
else
  rutas=$(for F in /etc/nginx/sites-enabled/* /etc/nginx/conf.d/*.conf; do
    [ -f "$F" ] && [ -r "$F" ] && awk -v D="$D" "$BLOQUES" "$F"
  done)
  while IFS= read -r L; do
    case "${L##*/}" in "$D"[._-]error[._]log) P=1;; *) P=0;; esac
    case "$L" in
      '') ;;
      -) estado=sin_registro;;
      *) mirar "$L" "$P";;
    esac
  done <<FIN_RUTAS
$rutas
FIN_RUTAS
fi
printf 'WIE\testado\t%s\n' "${estado:-sin_registro}"
"""
# En la carpeta del sitio: va como el dueño, nunca como root.
_SCRIPT_DEBUG = r"""
printf 'WIE\traiz\t%s\n' "$(cd "$R" 2>/dev/null && pwd -P)"
f="$R/wp-content/debug.log"
P=1
[ -h "$f" ] && P=0
if [ ! -e "$f" ]; then estado=no_existe
elif [ -f "$f" ] && [ -r "$f" ]; then
  printf 'WIE\tregistro\t%s\n' "$P"; leer "$f" 2000; estado=ok
else estado=ilegible
fi
printf 'WIE\testado\t%s\n' "$estado"
"""
# Sin esta marca el script no terminó: lo leído a medias no vale.
_FIN = "printf 'WIE\\tfin\\tok\\n'\n"

_TIPO = r"PHP (Fatal error|Parse error|Warning): +"
# La fecha solo cuenta al principio: una URL metida en otro mensaje no inventa errores.
_NGINX = re.compile(
    r"(20\d\d)/(\d\d)/(\d\d) (\d\d):(\d\d):(\d\d) \[[a-z]+\] \d+#\d+: (?:\*\d+ )?"
)
_STDERR = 'FastCGI sent in stderr: "'
_DEBUG = re.compile(
    r"\[(\d\d)-([A-Z][a-z]{2})-(20\d\d) (\d\d):(\d\d):(\d\d)(?: ([\w+/:-]{1,40}))?\] "
)
_MESES = {
    nombre: n for n, nombre in enumerate(
        "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), start=1
    )
}
# «in /ruta:12», «in /ruta on line 12» o «in /ruta(3) : eval()'d code on line 1».
_DONDE = re.compile(
    r" in (/[^:]{1,500}?)(?:\((\d{1,7})\) : [^:]{0,40}?code)?(?::| on line )(\d{1,7})(?!\d)"
)
_PHP = re.compile(r"\.(?:php\d?|phtml|phar|inc|module)$", re.IGNORECASE)
_COMPONENTE = re.compile(r"wp-content/(plugins|themes|mu-plugins)/([^/]+)(?:/(.+))?")
_CLASES = {"plugins": "plugin", "themes": "tema", "mu-plugins": "mu-plugin"}
# Un nombre de fichero o carpeta que se puede enseñar: sin «@», «:», «%» ni «?».
_NOMBRES = re.compile(r"[\w .+()/…-]{1,200}")
_IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)")


def _epoca(partes: tuple, desfase: int) -> int | None:
    """Fecha Unix de (año, mes, día, hora, minuto, segundo) a `desfase` s de UTC."""
    try:
        cuando = datetime(*(int(p) for p in partes), tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None
    return int(cuando.timestamp()) - desfase


def _donde(mensaje: str) -> tuple[str, int | None]:
    """La ruta y la línea que PHP pone al final; ("", None) si no están."""
    inicio = mensaje.rfind(" in /")  # lo de antes es el mensaje, con datos de cualquiera
    hallado = _DONDE.match(mensaje, inicio) if inicio >= 0 else None
    if not hallado or not _PHP.search(hallado[1]):
        return "", None
    ruta, evaluada, numero = hallado.groups()
    return ruta, int(evaluada or numero)


def _entradas(lineas: list[str], desfase: int) -> list[dict]:
    """Cada error de las líneas, con su ruta tal como la da PHP."""
    errores = []
    fecha = None
    dentro = False  # en un mensaje de nginx que sigue en las líneas siguientes
    sin_sitio = None  # el último fatal aún sin ruta: la puede dar «thrown in»

    def apuntar(tipo: str, mensaje: str) -> None:
        nonlocal sin_sitio
        ruta, numero = _donde(mensaje)
        error = {"tipo": tipo, "ruta": ruta, "linea": numero, "fecha": fecha}
        errores.append(error)
        sin_sitio = error if not ruta and tipo != "Warning" else None

    for linea in lineas:
        texto = linea
        if nginx := _NGINX.match(linea):
            sin_sitio = None
            resto = linea[nginx.end():]
            dentro = resto.startswith(_STDERR)
            if not dentro:
                continue
            texto = resto[len(_STDERR):]
            fecha = _epoca(nginx.groups(), desfase)
        elif debug := _DEBUG.match(linea):
            dentro, sin_sitio = False, None
            dia, mes, anio, hora, minuto, segundo, zona = debug.groups()
            # WordPress escribe en UTC; otra zona se toma por la del servidor.
            fecha = _epoca(
                (anio, _MESES.get(mes), dia, hora, minuto, segundo),
                0 if zona == "UTC" else desfase,
            )
            if hallado := re.match(_TIPO, linea[debug.end():]):
                apuntar(hallado[1], linea[debug.end() + hallado.end():])
            continue
        if dentro:
            texto, cierre, _ = texto.partition('" while reading ')
            dentro = not cierre
            for trozo in texto.split("PHP message: ")[1:]:
                if hallado := re.match(_TIPO, trozo):
                    apuntar(hallado[1], trozo[hallado.end():])
                else:
                    sin_sitio = None  # un aviso de otro tipo: su «thrown in» no es nuestro
        if sin_sitio is not None and texto.lstrip().startswith("thrown in /"):
            ruta, numero = _donde(" " + texto.lstrip().removeprefix("thrown "))
            sin_sitio["ruta"], sin_sitio["linea"] = ruta, numero
    return errores


def _visible(nombre: str) -> str:
    """El nombre, o «?» si puede llevar un correo, una IP o una URL."""
    if not nombre or (_NOMBRES.fullmatch(nombre) and not _IPV4.search(nombre)):
        return nombre
    return "?"


def _ubicar(ruta: str, raices: tuple, propio: bool) -> tuple[str, str, str, str] | None:
    """(clase, componente, fichero) relativos al sitio; None si puede ser de otro.

    El cuarto es la ruta real cuando con los otros tres no se distingue el fichero:
    solo sirve para agrupar, no se enseña.

    En un registro compartido solo vale lo que está en las carpetas de WordPress de
    la raíz: fuera, o en una subcarpeta, puede haber otro sitio.
    """
    relativa = ""
    if ruta:
        ruta = posixpath.normpath(ruta)
        for raiz in filter(None, raices):
            if ruta.startswith(raiz.rstrip("/") + "/"):
                relativa = ruta[len(raiz.rstrip("/")) + 1:]
                break
    de_wordpress = "/" not in relativa or relativa.startswith(
        ("wp-content/", "wp-includes/", "wp-admin/")
    )
    if not relativa or not de_wordpress:
        if not propio:
            return None
        # Un plugin enlazado desde fuera: solo desde su carpeta «wp-content».
        _, marca, resto = ruta.partition("/wp-content/")
        relativa = f"wp-content/{resto}" if marca else ""

    if componente := _COMPONENTE.match(relativa):
        carpeta, fichero = componente[2], componente[3] or ""
        lugar = _CLASES[componente[1]], _visible(carpeta), _visible(fichero)
    else:
        partes = relativa.split("/")
        if partes[0] == "wp-content" and len(partes) > 2:
            # Subidas y cachés: los nombres pueden ser de clientes o de direcciones web.
            lugar = "", "", _visible(f"wp-content/{partes[1]}/…")
        else:
            lugar = "", "", _visible(relativa)
    return (*lugar, ruta if not relativa or "?" in lugar else "")


def agrupar(lineas: list[str], desfase: int = 0, raices: tuple = (), propio: bool = True) -> list[dict]:
    """Un grupo por tipo, componente, fichero y línea, con sus veces y la última fecha.

    `ruta` separa los ficheros que no se enseñan; `recoger` la quita.

    `desfase` son los segundos de la hora del servidor respecto a UTC, `raices` la
    carpeta del sitio y `propio` si el registro es solo de este sitio.
    """
    grupos: dict[tuple, dict] = {}
    for error in _entradas(lineas, desfase):
        lugar = _ubicar(error["ruta"], raices, propio)
        if lugar is None:
            continue
        clave = (error["tipo"], *lugar, error["linea"])
        grupo = grupos.setdefault(clave, {
            "tipo": error["tipo"], "clase": lugar[0], "componente": lugar[1],
            "fichero": lugar[2], "ruta": lugar[3], "linea": error["linea"], "veces": 0,
            "fecha": None,
        })
        grupo["veces"] += 1
        if error["fecha"] is not None:
            grupo["fecha"] = max(grupo["fecha"] or error["fecha"], error["fecha"])
    return list(grupos.values())


def _leido(r) -> tuple[dict, list[tuple[bool, list[str]]]] | None:
    """Las claves y las líneas de un script que terminó; None si no.

    Las líneas van por registro, cada uno con si es solo de este sitio.

    No vale `_parse_claves`: corta también en «\\r», que un registro puede traer.
    """
    claves, registros = {}, []
    for linea in r.stdout.split("\n"):
        if linea.startswith("L\t") and registros:
            registros[-1][1].append(linea[2:])
        elif linea.startswith("WIE\t"):
            partes = linea.split("\t", 2)
            if len(partes) == 3 and partes[1] == "registro":
                registros.append((partes[2] == "1", []))
            elif len(partes) == 3:
                claves[partes[1]] = partes[2]
    # El error no lleva la salida: son líneas del registro.
    return (claves, registros) if r.returncode == 0 and "fin" in claves else None


def _desfase(zona: str) -> int:
    """«+0530» en segundos; 0 si no es eso."""
    if not (hallado := re.fullmatch(r"([+-])(\d\d)(\d\d)", zona)):
        return 0
    segundos = int(hallado[2]) * 3600 + int(hallado[3]) * 60
    return -segundos if hallado[1] == "-" else segundos


def recoger(s: Sitio) -> dict:
    """Cada registro por separado: el que no se pueda leer queda en None."""
    nginx = (
        f"D={shlex.quote(s.dominio)}\nW={int(s.wordops)}\nBLOQUES={shlex.quote(_BLOQUES)}\n"
        f"{_LEER}{_SCRIPT_NGINX}{_FIN}"
    )
    ordenes = {
        "nginx": lambda: (
            s.remoto.como_root(nginx, timeout=_LIMITE) if s.root
            else s.remoto.run(nginx, como_dueno=False, sitio=False, timeout=_LIMITE)
        ),
        "debug": lambda: s.remoto.run(f"{_LEER}{_SCRIPT_DEBUG}{_FIN}", timeout=_LIMITE),
    }
    leidos = {}
    for nombre, orden in ordenes.items():
        try:
            leidos[nombre] = _leido(orden())
        except importar._ImportarError:
            leidos[nombre] = None

    # PHP da las rutas con los enlaces resueltos.
    raices = (s.remoto.root, leidos["debug"][0].get("raiz", "") if leidos["debug"] else "")
    ahora, estados, lineas_de = None, {}, []
    for nombre, leido in leidos.items():
        estados[nombre] = leido[0].get("estado") if leido else None
        if leido is None:
            continue
        claves, registros = leido
        if claves.get("ahora", "").isdecimal() and len(claves["ahora"]) < 12:
            ahora = int(claves["ahora"])
        desfase = _desfase(claves.get("zona", ""))
        lineas_de += [(lineas, desfase, propio) for propio, lineas in registros]

    # El mismo fallo puede estar en los dos registros.
    grupos: dict[tuple, dict] = {}
    for lineas, desfase, propio in lineas_de:
        for grupo in agrupar(lineas, desfase, raices, propio):
            campos = ("tipo", "clase", "componente", "fichero", "ruta", "linea")
            clave = tuple(grupo[c] for c in campos)
            if clave not in grupos:
                grupos[clave] = grupo
                continue
            grupos[clave]["veces"] += grupo["veces"]
            fechas = [f for f in (grupos[clave]["fecha"], grupo["fecha"]) if f is not None]
            grupos[clave]["fecha"] = max(fechas, default=None)

    errores = sorted(grupos.values(), key=lambda g: (-g["veces"], -(g["fecha"] or 0)))
    for grupo in errores:
        del grupo["ruta"]  # puede llevar datos personales o ser de otra carpeta
        fecha = grupo.pop("fecha")
        grupo["ultima"] = (
            None if fecha is None
            else datetime.fromtimestamp(fecha, timezone.utc).isoformat()
        )
    return {
        "sitio": s.dominio,
        "root": s.root,
        "ahora": ahora,
        "registros": estados,
        "errores": errores,
    }


# Por qué no se ha leído cada registro. Sin `debug.log` no pasa nada: viene apagado.
_MOTIVOS = {
    "sin_registro": "no encontré en nginx el registro de errores del sitio",
    "no_existe": "no encontré el fichero del registro de errores de nginx del sitio",
    "ilegible": "no pude leer {}",
    "fuera": "el registro de errores de nginx del sitio está fuera de /var/log: no lo leo",
    None: "no pude leer {}: la orden no terminó",
}
_REGISTROS = {"nginx": "el registro de errores de nginx", "debug": "wp-content/debug.log"}


def interpretar(datos: dict, hoy: date) -> list[finding.Hallazgo]:
    hallazgos = []

    def apuntar(recurso, tipo, evidencia, riesgo, recomendacion, confianza="confirmado"):
        hallazgos.append(
            finding.Hallazgo(recurso, tipo, evidencia, confianza, riesgo, recomendacion)
        )

    def apuntar_error(error, riesgo, recomendacion):
        clase = error["clase"]
        donde = [error["fichero"]] if error["fichero"] else []
        if error["fichero"] == "?":
            donde = ["un fichero cuyo nombre no muestro"]
        elif not donde and not clase and error["linea"] is not None:
            donde = ["un fichero fuera de las carpetas de WordPress"]
        if error["linea"] is not None:
            donde.append(f"línea {error['linea']}")
        evidencia = f"PHP {error['tipo']}"
        evidencia += f" en {', '.join(donde)}" if donde else ", sin saber en qué fichero"
        evidencia += f": {wordpress._cuantos(error['veces'], 'vez', 'veces')}"
        if error["ultima"]:
            cuando = datetime.fromisoformat(error["ultima"])
            evidencia += f", la última el {cuando:%d-%m-%Y %H:%M} UTC"
        apuntar(
            f"{clase} {error['componente']}" if clase else "PHP", f"PHP {error['tipo']}",
            evidencia, riesgo, recomendacion,
        )

    ahora = datos["ahora"]
    avisos = []
    for error in datos["errores"]:  # ya vienen de más a menos repetido
        if error["tipo"] == "Warning":
            avisos.append(error)
        elif error["ultima"] and ahora is not None:
            reciente = datetime.fromtimestamp(ahora, timezone.utc) - timedelta(hours=24)
            if datetime.fromisoformat(error["ultima"]) >= reciente:
                apuntar_error(
                    error, "alto", "Actualiza o desactiva lo que falla y avisa a su autor.",
                )
    for error in avisos[:3]:
        apuntar_error(error, "bajo", "Actualiza lo que avisa o díselo a su autor.")

    for nombre, estado in datos["registros"].items():
        if estado == "ok" or (nombre == "debug" and estado == "no_existe"):
            continue
        motivo = _MOTIVOS.get(estado, _MOTIVOS[None]).format(_REGISTROS[nombre])
        if nombre == "nginx" and not datos["root"]:
            motivo += " (sin root)"
        apuntar(
            "registros", "sin comprobar", motivo, "info",
            "Vuelve a intentarlo con `wie check --only errors`.", confianza="desconocido",
        )
    return hallazgos
