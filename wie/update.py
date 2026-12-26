"""`wie update`: plugins, temas y WordPress.

El comando lista lo pendiente, pregunta qué actualizar y va uno a uno:
`actualizar_uno` repone el plugin o el tema si la web empeora, y
`actualizar_core`, al final, reinstala la versión anterior de WordPress. Las
bases de datos de Elementor y WooCommerce se actualizan si se actualizaron ellos.

`--only` y `--minor` acortan la lista. `--version` cambia un solo elemento a una
versión exacta, también anterior: los plugins y temas, con la de wordpress.org.
"""

from __future__ import annotations

import posixpath
import re
import shlex
import subprocess
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import typer

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
from wie.cli import (
    _aviso_echo,
    _error_echo,
    _exito_echo,
    _preguntar,
    _secundario_echo,
    _texto_echo,
    app,
)
# Quizá a medio importar.
from wie import finding, importar, inspectors, snapshot, undo, vulnerabilities
from wie.importar import _ImportarError as WieError  # una sola clase de error

if TYPE_CHECKING:
    from wie.session import Sitio
    from wie.undo import Copia

_CAMPOS = "name,title,status,version,update,update_version,requires_php"
# El nombre es el de una carpeta del sitio y acabará en una orden de WP-CLI: una que se
# llame «--all» sería una opción.
_NOMBRE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")
_VERSION = re.compile(r"\d+(\.\d+)*(-[A-Za-z0-9.]+)?")
_PHP_PEDIDO = re.compile(r"(\d{1,3})(?:\.(\d{1,3}))?(?!\d)")
_WP_CLI = re.compile(r"^WP-CLI (\d+)\.", re.MULTILINE)
# OPcache tarda unos 5 s en ver un fichero cambiado: antes, la web sigue con lo de antes.
_ESPERA_OPCACHE = 6

# Control de versiones en la carpeta de cada uno (`propia`) o en una superior
# (`arriba`), como lo busca WP-CLI 3. Solo mira. Sin respuesta: no se sabe.
_VCS_SCRIPT = r"""
marca() { for m in .git .svn .hg; do [ -e "$1/$m" ] && { printf %s "$m"; return 0; }; done; return 1; }
superior() {
  d=$1
  while case $d in /*) :;; *) false;; esac; do
    d=${d%/*}
    marca "${d:-/}" >/dev/null && return 0
  done
  return 1
}
mira() {
  case $2 in /*) [ -d "$2" ] || return 0;; *) return 0;; esac
  F=$(cd -P "$2/$3" 2>/dev/null && pwd -P) || F=$2/$3
  if M=$(marca "$2/$3"); then R_=$M
  elif superior "$2/$3" || superior "$F"; then R_=arriba
  else R_=no; fi
  printf 'WIE\tvcs%s\t%s\n' "$1" "$R_"
}
P=$(wpx plugin path --skip-plugins --skip-themes 2>/dev/null | tail -n 1)
T=$(wpx theme path --skip-plugins --skip-themes 2>/dev/null | tail -n 1)
"""

# Si hay otra actualización en marcha: WordPress ignora un `.maintenance` de más de 10 minutos.
_MANTENIMIENTO = r"""
[ -z "$(find "$R/.maintenance" -prune -mmin -10 2>/dev/null)" ] || printf 'WIE\tmantenimiento\tsi\n'
"""

# Qué carpeta (o fichero) va a cambiar, relativa a la raíz del sitio. Necesita TIPO y S.
_LOCALIZAR_SCRIPT = _MANTENIMIENTO + r"""
D=$(wpx "$TIPO" path --skip-plugins --skip-themes 2>/dev/null | tail -n 1)
D=${D%/}
case $D in /*) :;; *) D=;; esac
N=
if [ -n "$D" ]; then
  if [ -e "$D/$S" ] || [ -L "$D/$S" ]; then
    [ "$TIPO" = plugin ] && [ -e "$D/$S.php" ] || N=$S
  elif [ "$TIPO" = plugin ] && [ -f "$D/$S.php" ]; then N=$S.php
  fi
fi
if [ -n "$N" ]; then
  case $D in
    "$R"/*) printf 'WIE\truta\t%s/%s\n' "${D#"$R"/}" "$N";;
    *) A=$(cd -P "$R" && pwd -P) && B=$(cd -P "$D" && pwd -P) &&
       case $B in "$A"/*) printf 'WIE\truta\t%s/%s\n' "${B#"$A"/}" "$N";; esac;;
  esac
fi
"""

# Lo que ocupan las carpetas que se van a copiar, para decirlo antes de preguntar.
_MEDIR_SCRIPT = r"""
P=$(wpx plugin path --skip-plugins --skip-themes 2>/dev/null | tail -n 1)
T=$(wpx theme path --skip-plugins --skip-themes 2>/dev/null | tail -n 1)
mide() {
  for F in "$2/$3" "$2/$3.php"; do
    case $F in /*) [ -e "$F" ] || continue;; *) continue;; esac
    printf 'WIE\tkb%s\t%s\n' "$1" "$(du -sk "$F" | cut -f1)"; return
  done
}
"""


# Para lo que escribe en WordPress o en su base: cortarlo a medias es peor que esperar.
_LIMITE_ESCRITURA = 1800  # segundos
_CERROJO = "core_updater.lock"  # la opción con la hora en que empezó una actualización
_CERROJO_DURA = 15 * 60  # lo que WordPress lo respeta
# Tras `core update`: si la orden murió (cortada por `timeout`, matada o con un error
# fatal de PHP) su cerrojo sigue puesto e impide reintentar o reinstalar. Si WP-CLI
# terminó con un error suyo, no se toca: puede ser el de otra actualización.
_SOLTAR_CERROJO = (
    '{ [ "$C" -ne 124 ] && [ "$C" -lt 128 ]; } || '
    f"wpx option delete {_CERROJO} {importar._WP_RAPIDO} >/dev/null 2>&1\n"
)
# La orden que pone al día la base de datos de cada plugin. Cargan los plugins.
_BASES = {"elementor": "elementor update db", "woocommerce": "wc update"}
_SUMAS_MAL = re.compile(
    r"^Warning: File (?:doesn't verify against checksum|doesn't exist):", re.MULTILINE
)


@dataclass
class Pendiente:
    tipo: str  # "plugin", "theme" o "core"
    slug: str
    titulo: str
    ahora: str
    nueva: str
    salta: str = ""  # por qué no se actualiza; vacío: se puede
    en_git: bool = False  # hay control de versiones en una carpeta superior


@dataclass
class Resultado:
    estado: str  # "hecho", "repuesto" o "grave" (no se puede dar la web por buena)
    foto: snapshot.Foto  # la última que vale: la de antes para el siguiente
    motivo: str = ""  # por qué no está hecho; ya limpio: se muestra entero, sin recortar
    en_marcha: bool = False  # la orden no terminó: puede seguir escribiendo en el servidor
    anterior: str = ""  # solo WordPress: la versión que había justo antes


def _session():
    """`wie.session`, al usarlo: importa `salva`, que puede estar a medio cargar arriba."""
    from wie import session

    return session


def _listado(s: Sitio, que: str, orden: str, clave: str) -> list[dict[str, str]]:
    """Lo que lista WP-CLI, todo en texto. Lo que no se pueda leer entero es un error:
    nunca se confunde con no tener nada pendiente."""
    wordpress = inspectors.wordpress
    hecho = wordpress._correr(s, f"wpx {orden} --format=json {importar._WP_RAPIDO}")
    if hecho is None:
        motivo = "se cortó la conexión o no terminó a tiempo"
    else:
        codigo, salida, errores = hecho
        if codigo:
            fallo = subprocess.CompletedProcess([], codigo, "", errores)
            motivo = finding.limpio(importar._detalle(fallo))
        else:
            lista = wordpress._lista(salida, clave)
            if lista:
                return [{k: wordpress._texto(v) for k, v in e.items()} for e in lista]
            # Sin nada que listar: vacío, `[]` o, en `core check-update`, una frase.
            ultima = salida.replace("\ufeff", "").strip().split("\n")[-1].strip()
            if ultima in ("", "[]") or (clave == "version" and ultima.startswith("Success:")):
                return []
            motivo = "la respuesta de WP-CLI no se entiende"
    raise WieError(
        f"no pude leer {que} ({motivo}). Revisa el sitio con `wie check` y vuelve a intentarlo."
    )


def _version_php(s: Sitio) -> str | None:
    try:
        return inspectors.php.recoger(s)["version"]
    except Exception:  # sin ella solo falta ese aviso
        return None


def _exige_php(pedido: str, hay: str) -> str:
    """El motivo para saltarlo si pide un PHP mayor que el del sitio; si no, vacío."""
    m = _PHP_PEDIDO.match(pedido)
    if not m or (int(m[1]), int(m[2] or 0)) <= tuple(map(int, hay.split("."))):
        return ""
    return f"exige PHP {m[0]} y el sitio usa {hay}"


def _mirar_versiones(s: Sitio, lista: list[Pendiente]) -> None:
    """Salta los que tienen control de versiones propio y marca los que lo tienen encima."""
    miradas = [p for p in lista if p.tipo != "core" and not p.salta]
    if not miradas:
        return
    ordenes = "".join(
        f'mira {i} "${"T" if p.tipo == "theme" else "P"}" {shlex.quote(p.slug)}\n'
        for i, p in enumerate(miradas)
    )
    hecho = inspectors.wordpress._correr(s, _VCS_SCRIPT + ordenes)
    claves = importar._parse_claves(hecho[1]) if hecho else {}
    for i, p in enumerate(miradas):
        visto = claves.get(f"vcs{i}")
        if visto in (".git", ".svn", ".hg"):
            p.salta = f"su carpeta tiene {visto}"
        elif visto == "arriba":
            p.en_git = True
        elif visto != "no":
            p.salta = "no pude comprobar si está bajo control de versiones"


def _instalados(s: Sitio, solo: list[str] | None) -> dict[str, list[dict[str, str]]]:
    """Todos los plugins y temas. `WieError` si `solo` nombra algo que no está."""
    listados = {
        tipo: _listado(s, que, f"{tipo} list --fields={_CAMPOS}", "name")
        for tipo, que in (("plugin", "la lista de plugins"), ("theme", "la lista de temas"))
    }
    hay = {"core"} | {e["name"] for elementos in listados.values() for e in elementos}
    if faltan := [n for n in solo or () if n not in hay]:
        raise WieError(
            f"no está instalado: {', '.join(faltan)}. No toco nada. Escribe el nombre de su "
            "carpeta (en el servidor, `wp plugin list` y `wp theme list`) o `core` para "
            "WordPress."
        )
    return listados


def _es_menor(ahora: str, nueva: str) -> bool:
    """¿Las dos son de la misma rama X.Y? 5.3 → 5.3.4, sí; a 5.4 o a 6.0, no.

    Si alguna no se entiende, no.
    """
    if not (_VERSION.fullmatch(ahora) and _VERSION.fullmatch(nueva)):
        return False
    ramas = (".".join(v.partition("-")[0].split(".")[:2]) for v in (ahora, nueva))
    return not vulnerabilities.comparar_versiones(*ramas)


def pendientes(
    s: Sitio, solo: list[str] | None = None, *, menores: bool = False
) -> list[Pendiente]:
    """Plugins, temas y WordPress con versión nueva, en ese orden. Solo lectura.

    Con `solo`, nada más los nombrados (`core` es WordPress). Con `menores`, nada más
    lo que no cambia de rama; en WordPress, la mayor versión de la suya.
    """
    listados = _instalados(s, solo)
    nucleo = []
    if not solo or "core" in solo:
        nucleo = _listado(s, "las actualizaciones de WordPress", "core check-update", "version")

    lista, pedidos, fuera = [], [], []
    for tipo, elementos in listados.items():
        for e in elementos:
            if e.get("update") not in ("available", "unavailable"):
                continue
            # `core` es WordPress, no un plugin que se llame así.
            if solo and (e["name"] == "core" or e["name"] not in solo):
                continue
            p = Pendiente(
                tipo, e["name"], e.get("title", ""), e.get("version", ""),
                e.get("update_version", ""),
            )
            if menores and not _es_menor(p.ahora, p.nueva):
                fuera.append(p)
                continue
            if not _NOMBRE.fullmatch(p.slug):
                p.salta = "nombre de carpeta raro: actualízalo a mano"
            elif e["update"] == "unavailable":
                p.salta = "no disponible: pide un WordPress o un PHP más nuevo, o es de pago sin paquete"
            lista.append(p)
            pedidos.append((p, e.get("requires_php", "")))

    if any(pedido for _, pedido in pedidos):
        php = _version_php(s)
        if php is None:
            _aviso_echo(
                "Aviso: no pude saber qué PHP usa el sitio, así que no he comprobado qué PHP "
                "exige cada actualización.",
                err=True,
            )
        else:
            for p, pedido in pedidos:
                p.salta = _exige_php(pedido, php) or p.salta

    _mirar_versiones(s, lista)

    if nucleo:
        versiones = [e["version"] for e in nucleo]
        validas = [v for v in versiones if _VERSION.fullmatch(v)]
        p = Pendiente(
            "core", "core", "WordPress", s.info.get("wp_version") or "?",
            vulnerabilities.ordenar(validas or versiones)[-1],
            "" if validas else "no entiendo la versión que ofrece WordPress",
        )
        rama = [v for v in validas if _es_menor(p.ahora, v)] if menores else []
        if rama:
            p.nueva = vulnerabilities.ordenar(rama)[-1]
        (fuera if menores and not rama else lista).append(p)

    if fuera:
        dichos = ", ".join(
            f"{_nombre(p)} {finding.limpio(p.ahora) or '-'} → {finding.limpio(p.nueva) or '-'}"
            for p in fuera
        )
        _aviso_echo(f"Fuera por --minor: {dichos}", err=True)
    vistos = {p.slug for p in [*lista, *fuera]}
    if sin := [finding.limpio(n) for n in solo or () if n not in vistos]:
        _aviso_echo(f"Sin nada pendiente: {', '.join(sin)}.", err=True)
    return lista


def version_pedida(s: Sitio, nombre: str, version: str) -> list[Pendiente]:
    """Lo de `--version`: ese plugin, tema o WordPress en esa versión, tenga o no algo
    pendiente. Vacía si ya está en ella. Solo lectura.
    """
    if nombre == "core":
        p = Pendiente("core", "core", "WordPress", s.info.get("wp_version") or "?", version)
    else:
        listados = _instalados(s, [nombre])
        hay = [(tipo, e) for tipo, es in listados.items() for e in es if e["name"] == nombre]
        sueltos = [(t, e) for t, e in hay if e.get("status") not in ("must-use", "dropin")]
        if len(sueltos) > 1:
            raise WieError(
                f"«{nombre}» es a la vez un plugin y un tema: no sé cuál quieres cambiar, así "
                "que no toco nada. Hazlo a mano."
            )
        tipo, e = (sueltos or hay)[0]
        p = Pendiente(tipo, nombre, e.get("title", ""), e.get("version", ""), version)
        if not sueltos:
            p.salta = "es un must-use o un drop-in: cámbialo a mano"
        elif not _NOMBRE.fullmatch(nombre):
            p.salta = "nombre de carpeta raro: cámbialo a mano"
    if p.ahora and not vulnerabilities.comparar_versiones(p.ahora, version):
        return []
    _mirar_versiones(s, [p])
    return [p]


def _activos(s: Sitio) -> set[str]:
    """Los plugins activos. `WieError` si no se puede saber."""
    lista = _listado(s, "el estado de los plugins", "plugin list --fields=name,status", "name")
    return {e["name"] for e in lista if e.get("status") in ("active", "active-network")}


def _desactivados(s: Sitio, activos: set[str]) -> str:
    """Qué plugins de `activos` han dejado de estarlo; "" si ninguno."""
    try:
        ahora = _activos(s)
    except WieError:
        return "no pude comprobar si los plugins siguen activos"
    perdidos = ", ".join(finding.limpio(n) for n in sorted(activos - ahora))
    return f"se ha desactivado: {perdidos}" if perdidos else ""


def _exigir_comparable(antes: snapshot.Foto) -> None:
    if antes.carga and not any(p.codigo[:1] in ("2", "3") for p in antes.paginas):
        raise WieError(
            "la web ya no responde antes de actualizar: no habría con qué comparar, así que no "
            "toco nada. Arréglala primero; `wie check` dice qué pasa."
        )


def _wp_cli_3(s: Sitio) -> bool:
    hecho = inspectors.wordpress._correr(s, f"wpx cli version {importar._WP_RAPIDO}")
    visto = _WP_CLI.search(hecho[1]) if hecho and not hecho[0] else None
    if not visto:
        raise WieError(
            "no pude saber la versión de WP-CLI, así que no actualizo. Compruébala en el "
            "servidor con `wp cli version`."
        )
    return int(visto[1]) >= 3


def _exigir_sin_mantenimiento(datos: dict[str, str]) -> None:
    if "mantenimiento" in datos:
        raise WieError(
            "hay un .maintenance reciente: otra actualización está en marcha o se acaba de "
            "cortar. No toco nada; vuelve a intentarlo en 10 minutos."
        )


def _localizar(s: Sitio, p: Pendiente) -> str:
    """La ruta que hay que copiar antes de actualizar `p`."""
    variables = f"TIPO={p.tipo}\nS={shlex.quote(p.slug)}\n"
    hecho = inspectors.wordpress._correr(s, variables + _LOCALIZAR_SCRIPT)
    datos = importar._parse_claves(hecho[1]) if hecho else {}
    _exigir_sin_mantenimiento(datos)
    if "ruta" not in datos:
        raise WieError(
            f"no sé qué copiar antes de actualizar «{p.slug}» (se cortó la conexión, no está, "
            "hay dos con ese nombre o está fuera de la raíz del sitio): no lo actualizo."
        )
    return datos["ruta"]


def _lanzar(
    s: Sitio, orden: str, ruta: str | None = None, *, largo: bool = False, cerrojo: bool = False
) -> tuple[int, str, str] | None:
    """La orden de actualizar. El `.maintenance` que escriba se borra en el mismo script,
    para que pase aunque se corte la conexión; uno de antes que no cambie no es suyo.

    Con `ruta`, apunta también lo que aparezca nuevo junto a ella y si sigue ahí.
    Con `largo`, puede durar mucho más. Con `cerrojo` (es `core update`), suelta el suyo
    si muere.
    """
    mirar = apuntar = ""
    if ruta is not None:
        junto = shlex.quote(posixpath.dirname(ruta))
        mirar = f'D="$R/"{junto}\nA=$(ls -A "$D")\n'
        apuntar = (
            'ls -A "$D" | while IFS= read -r N; do\n'
            '  printf \'%s\\n\' "$A" | grep -qxF -- "$N" || printf \'\\nWIE\\tnueva\\t%s\\n\' "$N"\n'
            'done\n'
            f'Q=no; [ ! -e "$R/"{shlex.quote(ruta)} ] || Q=si\n'
            "printf '\\nWIE\\tqueda\\t%s\\n' \"$Q\"\n"
        )
    soltar = _SOLTAR_CERROJO if cerrojo else ""
    limite = {"limite": _LIMITE_ESCRITURA} if largo else {}
    return inspectors.wordpress._correr(
        s,
        # Lo que dice y si está en vigor: WordPress ignora el de más de 10 minutos.
        'estado() { [ ! -e "$R/.maintenance" ] || '
        '{ cksum < "$R/.maintenance"; find "$R/.maintenance" -prune -mmin -10; }; }\n'
        'M=$(estado)\n'
        f"{mirar}{orden}\nC=$?\n{soltar}"
        '[ "$(estado)" = "$M" ] || rm -f "$R/.maintenance"\n'
        f"{apuntar}(exit $C)",
        **limite,
    )


def _lanzar_wp(
    s: Sitio, argumentos: str, ruta: str | None = None, **como: bool
) -> tuple[tuple[int, str, str] | None, str]:
    """`wpx argumentos`, repetido con más memoria si le faltó. Devuelve también la
    salida del primer intento, si hubo dos."""
    hecho = _lanzar(s, f"wpx {argumentos}", ruta, **como)
    anterior = ""
    if hecho and hecho[0] and "Allowed memory size" in hecho[1] + hecho[2]:
        anterior = hecho[1]
        php = '$L php -d memory_limit=512M "$WPBIN" --path="$R" $ALLOWROOT'
        hecho = _lanzar(s, f"{php} {argumentos}", ruta, **como)
    return hecho, anterior


def _fallo_al_instalar(s: Sitio, p: Pendiente, codigo: int, salida: str, errores: str) -> str:
    """Tras `install --version`: "" si ha quedado esa versión; si no, el motivo. Se
    pregunta qué hay: que WP-CLI salga con 0 no lo dice."""
    pedida = finding.limpio(p.nueva)
    if codigo:
        fallo = subprocess.CompletedProcess([], codigo, salida, errores)
        return f"WP-CLI no ha instalado la {pedida} ({finding.limpio(importar._detalle(fallo))})"
    hecho = inspectors.wordpress._correr(
        s, f"wpx {p.tipo} get {shlex.quote(p.slug)} --field=version {importar._WP_RAPIDO}"
    )
    hay = _ultima_linea(hecho[1]) if hecho and not hecho[0] else ""
    if not hay:
        return f"no pude comprobar que haya quedado la {pedida}"
    if vulnerabilities.comparar_versiones(hay, p.nueva):
        return f"no ha quedado en la {pedida}: está en {finding.limpio(hay)}"
    return ""


def _cambiar(
    s: Sitio, p: Pendiente, ruta: str, opciones: str, exacta: bool
) -> tuple[str, list[str]] | None:
    """Actualiza o, con `exacta`, instala `p.nueva`. Devuelve el motivo del fallo ("" si
    está hecho) y las rutas nuevas que han aparecido; None si la orden no terminó y puede
    seguir en marcha."""
    slug = shlex.quote(p.slug)
    if exacta:
        argumentos = f"{p.tipo} install {slug} --version={shlex.quote(p.nueva)} --force"
    else:
        argumentos = f"{p.tipo} update {slug}{opciones} --format=json"
    hecho, anterior = _lanzar_wp(s, argumentos, ruta)
    if hecho is None:
        return None
    codigo, salida, errores = hecho
    marca = "WIE\tnueva\t"
    nuevas = [
        posixpath.join(posixpath.dirname(ruta), linea.removeprefix(marca))
        for linea in f"{anterior}\n{salida}".split("\n")
        if linea.startswith(marca)
    ]
    salida = "\n".join(l for l in salida.split("\n") if not l.startswith(marca))
    salida, _, queda = salida.rpartition("\nWIE\tqueda\t")
    if queda.strip() != "si":
        return "su carpeta ya no está", nuevas
    if exacta:
        return _fallo_al_instalar(s, p, codigo, salida, errores), nuevas
    wordpress = inspectors.wordpress
    estados = {
        wordpress._texto(e.get("name")): e["status"]
        for e in wordpress._lista(salida, "status") or []
    }
    if not codigo and estados.get(p.slug) == "Updated":
        return "", nuevas
    fallo = subprocess.CompletedProcess([], codigo, salida, errores)
    detalle = finding.limpio(importar._detalle(fallo))
    return f"WP-CLI no lo ha actualizado ({detalle})", nuevas


def actualizar_uno(
    s: Sitio, copia: Copia, pendiente: Pendiente, antes: snapshot.Foto, *, exacta: bool = False
) -> Resultado:
    """Actualiza un plugin o un tema; si falla, la web empeora o se desactiva un plugin
    que estaba activo, repone su carpeta. Nunca activa ni desactiva nada.

    Con `exacta`, instala `pendiente.nueva` desde wordpress.org en vez de la última.

    `WieError`: no se ha actualizado nada. Una vez lanzada la orden, siempre
    devuelve un `Resultado`. No termina la copia ni vacía la caché.
    """
    slug = pendiente.slug
    if (
        pendiente.tipo not in ("plugin", "theme")
        or not _NOMBRE.fullmatch(slug)
        or pendiente.salta
        or (exacta and not _VERSION.fullmatch(pendiente.nueva))
    ):
        raise WieError(f"«{finding.limpio(slug)}» no se puede actualizar así: no toco nada.")
    _exigir_comparable(antes)
    # `install` no conoce `--include-vcs`.
    opciones = " --include-vcs" if pendiente.en_git and not exacta and _wp_cli_3(s) else ""
    ruta = _localizar(s, pendiente)
    if exacta and pendiente.tipo == "plugin" and ruta.endswith(f"/{slug}.php"):
        raise WieError(
            f"«{slug}» es un plugin de un solo fichero: pedir una versión suya a wordpress.org "
            "podría instalar otro distinto. No lo toco; cámbialo a mano."
        )
    activos = _activos(s)
    elemento = copia.carpeta(ruta)
    try:
        copia.exigir_reponible(elemento)
    except WieError as exc:
        raise WieError(
            f"no podría reponer «{slug}» si la actualización fallara, así que no lo "
            f"actualizo: {exc}"
        ) from exc
    volver = f"`wie undo {s.dominio}` (copia en {finding.limpio(copia.ruta)})"
    urls = [p.url for p in antes.paginas]
    try:
        cambio = _cambiar(s, pendiente, ruta, opciones, exacta)
        if cambio is None:
            return Resultado(
                "grave", antes,
                "la actualización no terminó (se cortó la conexión o tardó demasiado) y puede "
                "seguir en marcha en el servidor, así que no repongo encima. Espera unos "
                f"minutos, mira la web y vuelve atrás con {volver}.",
                en_marcha=True,
            )
        fallo, nuevas = cambio
        time.sleep(_ESPERA_OPCACHE)
        despues = snapshot.tomar(s, urls)
        peor = snapshot.comparar(antes, despues)
        # Después de la foto: un plugin puede desactivarse al cargar la web.
        if apagados := _desactivados(s, activos):
            peor.append(apagados)
        if not fallo and not peor:
            return Resultado("hecho", despues)
        if nuevas:
            dichas = ", ".join(finding.limpio(n) for n in nuevas)
            peor.append(f"ha quedado además una carpeta nueva, que no borro: {dichas}")
        motivo = "; ".join(filter(None, [fallo, *peor]))
        try:
            copia.restaurar_uno(elemento)
        except WieError as exc:
            return Resultado(
                "grave", despues,
                f"{motivo}. Y no pude reponer la versión anterior: {finding.limpio(str(exc))} "
                f"Vuelve atrás con {volver}.",
            )
        time.sleep(_ESPERA_OPCACHE)
        despues = snapshot.tomar(s, urls)
        sigue = snapshot.comparar(antes, despues)
        if apagados := _desactivados(s, activos):
            # Reactivarlo ejecutaría su código y escribiría en la base de datos: no se hace solo.
            sigue.append(f"{apagados} (wie no activa plugins: hazlo desde WordPress)")
        if sigue:
            return Resultado(
                "grave", despues,
                f"{motivo}. He repuesto la versión anterior y sigue mal: {'; '.join(sigue)}. "
                f"Vuelve atrás con {volver}.",
            )
        return Resultado("repuesto", despues, motivo)
    except KeyboardInterrupt:
        _aviso_echo(
            f"Interrumpido: «{slug}» puede haber quedado a medio actualizar o de reponer, y la "
            "orden puede seguir en el servidor. Espera unos minutos, mira la web y vuelve atrás "
            f"con {volver}.",
            err=True,
        )
        raise


def _ultima_linea(salida: str) -> str:
    return salida.strip().split("\n")[-1].strip()


def _version_de_partida(s: Sitio, nueva: str, exacta: bool) -> str:
    """La versión de WordPress que hay justo antes, a la que habría que volver."""
    hecho = inspectors.wordpress._correr(
        s,
        _MANTENIMIENTO
        + f"B=$(wpx option get {_CERROJO} {importar._WP_RAPIDO} 2>/dev/null | tail -n 1)\n"
        + 'case $B in \'\'|*[!0-9]*) ;; *) '
        + f'[ $(($(date +%s) - B)) -ge {_CERROJO_DURA} ] || '
        + "printf 'WIE\\tcerrojo\\tsi\\n';; esac\n"
        + f"V=$(wpx core version {importar._WP_RAPIDO} 2>/dev/null | tail -n 1)\n"
        + "printf 'WIE\\tversion\\t%s\\n' \"$V\"",
    )
    datos = importar._parse_claves(hecho[1]) if hecho else {}
    _exigir_sin_mantenimiento(datos)
    if "cerrojo" in datos:
        raise WieError(
            f"hay una actualización de WordPress en marcha, o cortada hace menos de 15 minutos "
            f"({_CERROJO}): no toco nada. Espera; si seguro que no hay ninguna, en el servidor: "
            f"`wp option delete {_CERROJO} {importar._WP_RAPIDO}`."
        )
    version = datos.get("version", "")
    if not _VERSION.fullmatch(version):
        raise WieError(
            "no pude saber qué versión de WordPress hay, así que no sabría volver a ella: no "
            "la actualizo."
        )
    # Pedir una versión anterior la instalaría encima y WP-CLI no avisa: solo con `--version`.
    comparada = vulnerabilities.comparar_versiones(version, nueva)
    if comparada == 0 or (comparada > 0 and not exacta):
        raise WieError(f"WordPress ya está en {version}: no toco nada.")
    return version


def _orden_de_reinstalar(version: str) -> str:
    return f"`wp core update --version={version} --force {importar._WP_RAPIDO}`"


def _instalar_core(s: Sitio, version: str, *, exigir_exito: bool) -> str | None:
    """Instala los ficheros oficiales de `version` y comprueba cómo ha quedado.

    Devuelve "" si está bien, el motivo si no, y None si la orden no terminó y puede
    seguir en marcha. Sin `exigir_exito` (al reinstalar) decide lo que haya en disco.
    """
    argumentos = (
        f"core update --version={shlex.quote(version)} --force {importar._WP_RAPIDO}"
    )
    hecho, _ = _lanzar_wp(s, argumentos, largo=True, cerrojo=True)
    if hecho is None:
        return None
    codigo, salida, errores = hecho
    detalle = ""
    if codigo:
        fallo = subprocess.CompletedProcess([], codigo, salida, errores)
        detalle = f" (WP-CLI: {finding.limpio(importar._detalle(fallo))})"
    correr = inspectors.wordpress._correr
    visto = correr(s, f"wpx core version {importar._WP_RAPIDO}")
    hay = _ultima_linea(visto[1]) if visto and not visto[0] else ""
    if hay != version:
        esta = f"está en {finding.limpio(hay)}" if hay else "no pude saber en cuál está"
        return f"WordPress no ha quedado en la {version}: {esta}{detalle}"
    sumas = correr(s, f"wpx core verify-checksums {importar._WP_RAPIDO}")
    if sumas and _SUMAS_MAL.search(sumas[2]):
        return f"los ficheros de WordPress {version} no coinciden con los oficiales{detalle}"
    verificado = sumas is not None and not sumas[0]
    if codigo and (exigir_exito or not verificado):
        return f"WP-CLI no ha terminado bien de instalar WordPress {version}{detalle}"
    if not verificado:
        _aviso_echo(
            f"Aviso: no pude comprobar los ficheros de WordPress {version} contra las sumas "
            "oficiales: solo la versión y la web."
        )
    return ""


def _base_de_wordpress(s: Sitio) -> str | None:
    """`core update-db`. Como `_instalar_core`: "", el motivo o None."""
    hecho, _ = _lanzar_wp(s, f"core update-db {importar._WP_RAPIDO}", largo=True)
    if hecho is None:
        return None
    if not hecho[0]:
        return ""
    fallo = subprocess.CompletedProcess([], *hecho)
    return f"`core update-db` ha fallado ({finding.limpio(importar._detalle(fallo))})"


def actualizar_core(
    s: Sitio, copia: Copia, pendiente: Pendiente, antes: snapshot.Foto, *, exacta: bool = False
) -> Resultado:
    """Actualiza WordPress; si falla, la web empeora o se desactiva un plugin, reinstala
    la versión que había. `core update-db` corre solo con los ficheros nuevos ya mirados,
    y otra vez tras reinstalar: `core update` puede haber migrado la base por su cuenta.
    Las tablas no se restauran aquí: es otra pregunta. Con `exacta`, `pendiente.nueva`
    puede ser anterior a la que hay.

    `WieError`: no se ha cambiado nada. Una vez lanzada la orden, siempre devuelve un
    `Resultado`. `copia` debe tener ya las tablas: no guarda ficheros de WordPress.
    """
    nueva = pendiente.nueva
    if pendiente.tipo != "core" or not _VERSION.fullmatch(nueva) or pendiente.salta:
        raise WieError("WordPress no se puede actualizar así: no toco nada.")
    _exigir_comparable(antes)
    anterior = _version_de_partida(s, nueva, exacta)
    activos = _activos(s)
    ficheros = _orden_de_reinstalar(anterior)
    volver = (
        f"reinstala los ficheros en el servidor con {ficheros} y, si hace falta, repón la "
        f"base de datos con `wie undo {s.dominio}` (copia en {finding.limpio(copia.ruta or '')}); "
        "si WP-CLI responde «Another update is currently in progress» y no hay otra en marcha, "
        f"quita antes el cerrojo con `wp option delete {_CERROJO} {importar._WP_RAPIDO}`"
    )
    urls = [p.url for p in antes.paginas]

    def resultado(estado, foto, motivo="", **otros):
        return Resultado(estado, foto, motivo, anterior=anterior, **otros)

    def sin_terminar(orden, foto, motivo=""):
        previo = f"{motivo}. " if motivo else ""
        return resultado(
            "grave", foto,
            f"{previo}{orden} no terminó (se cortó la conexión o tardó demasiado) y puede "
            "seguir en marcha en el servidor, así que no instalo nada encima. Espera unos "
            f"minutos, mira la web y, si está mal, {volver}.",
            en_marcha=True,
        )

    def mirar() -> tuple[snapshot.Foto, list[str]]:
        time.sleep(_ESPERA_OPCACHE)
        despues = snapshot.tomar(s, urls)
        peor = snapshot.comparar(antes, despues)
        if apagados := _desactivados(s, activos):
            peor.append(apagados)
        return despues, peor

    try:
        fallo = _instalar_core(s, nueva, exigir_exito=True)
        if fallo is None:
            return sin_terminar("la actualización", antes)
        despues, peor = mirar()
        if not fallo and not peor:
            fallo = _base_de_wordpress(s)
            if fallo is None:
                return sin_terminar("`core update-db`", despues)
            despues, peor = mirar()
            if not fallo and not peor:
                return resultado("hecho", despues)
        motivo = "; ".join(filter(None, [fallo, *peor]))
        # `core update` llama a upgrade.php por HTTP: la base puede haber cambiado siempre.
        motivo += (
            f". La base de datos puede haber cambiado: si algo va raro, `wie undo {s.dominio}` "
            "repone las tablas"
        )

        vuelta = _instalar_core(s, anterior, exigir_exito=False)
        if vuelta is None:
            return sin_terminar(f"reinstalar la {anterior}", despues, motivo)
        sigue = [vuelta] if vuelta else []
        if not vuelta:
            ajuste = _base_de_wordpress(s)
            if ajuste is None:
                return sin_terminar("`core update-db`", despues, motivo)
            if ajuste:
                sigue.append(ajuste)
        despues, mal = mirar()
        sigue += mal
        if sigue:
            return resultado(
                "grave", despues,
                f"{motivo}. He intentado volver a la {anterior} y sigue mal: {'; '.join(sigue)}. "
                f"Para arreglarlo, {volver}. Si WordPress no arranca, repón wp-admin y "
                "wp-includes desde su ZIP oficial.",
            )
        return resultado("repuesto", despues, motivo)
    except KeyboardInterrupt:
        _aviso_echo(
            "Interrumpido: WordPress puede haber quedado a medio actualizar o de reinstalar, y "
            "la orden puede seguir en el servidor. Espera unos minutos, mira la web y, si está "
            f"mal, {volver}.",
            err=True,
        )
        raise


def _baja(p: Pendiente) -> bool:
    """¿Se pide una versión anterior a la que hay? Solo pasa con `--version`."""
    return vulnerabilities.comparar_versiones(p.nueva, p.ahora) < 0


def _con_base(resultados: list[tuple[Pendiente, Resultado]]) -> list[str]:
    """Los plugins actualizados que tienen que poner al día su base de datos. Al bajar
    de versión no hay nada que poner al día."""
    return [
        p.slug for p, r in resultados
        if p.tipo == "plugin" and r.estado == "hecho" and p.slug in _BASES and not _baja(p)
    ]


def _actualizar_bases(
    s: Sitio, resultados: list[tuple[Pendiente, Resultado]]
) -> tuple[bool, bool]:
    """Las bases de datos de Elementor y WooCommerce, solo si se han actualizado.

    Devuelve (hay algo que atender, una orden puede seguir en marcha).
    """
    slugs = _con_base(resultados)
    if not slugs:
        return False, False
    try:
        activos = _activos(s)
    except WieError:
        _pedir_bases(slugs, "no pude saber si está activo")
        return True, False
    atender = False
    for i, slug in enumerate(slugs):
        orden = _BASES[slug]
        if slug not in activos:  # sin cargarlo, su orden no existe
            _pedir_bases([slug], "está inactivo")
            continue
        _secundario_echo(f"Actualizando la base de datos de {slug}…")
        hecho = inspectors.wordpress._correr(s, f"wpx {orden}", limite=_LIMITE_ESCRITURA)
        if hecho is None:
            _aviso_echo(
                f"`wp {orden}` no terminó y puede seguir en marcha en el servidor: espera unos "
                "minutos y mira la web."
            )
            _pedir_bases(slugs[i + 1:], "no la he lanzado")
            return True, True
        if hecho[0]:
            atender = True
            fallo = subprocess.CompletedProcess([], *hecho)
            _pedir_bases([slug], f"ha fallado: {finding.limpio(importar._detalle(fallo))}")
        else:
            _exito_echo(f"✓ Base de datos de {slug}")
    return atender, False


def _pedir_bases(slugs: list[str], motivo: str) -> None:
    for slug in slugs:
        _aviso_echo(
            f"Falta la base de datos de {slug} ({motivo}). Cuando puedas, en el servidor: "
            f"`wp {_BASES[slug]}`."
        )


def _mostrar(lista: list[Pendiente]) -> None:
    """Una fila por pendiente, numeradas. Con `typer.echo`: los corchetes no son formato."""
    filas = [("#", "Qué", "Ahora", "Nueva", "")]
    for n, p in enumerate(lista, 1):
        que = {"core": "WordPress", "theme": f"{p.slug} (tema)"}.get(p.tipo, p.slug)
        salta = f"{p.salta}: se salta" if p.salta else ""
        filas.append(
            (str(n), *(finding.limpio(x) or "-" for x in (que, p.ahora, p.nueva)), salta)
        )
    anchos = [max(len(fila[i]) for fila in filas) for i in range(4)]
    for *celdas, salta in filas:
        linea = "  ".join(f"{celda:<{ancho}}" for celda, ancho in zip(celdas, anchos, strict=True))
        typer.echo(f" {linea}  {finding.limpio(salta)}".rstrip())


def _nombre(p: Pendiente) -> str:
    if p.tipo == "core":
        return "WordPress"
    return finding.limpio(p.slug) + (" (tema)" if p.tipo == "theme" else "")


def _elegir(lista: list[Pendiente]) -> list[Pendiente]:
    """Los elegidos de la tabla; vacío si no se elige ninguno."""
    while True:
        try:
            respuesta = _preguntar(
                "¿Cuáles? (números, «todos» o vacío para salir)", default="", show_default=False
            ).strip().lower()
        except typer.Abort:
            return []
        if not respuesta:
            return []
        if respuesta == "todos":
            return list(lista)
        partes = respuesta.replace(",", " ").split()
        if partes and all(x.isdecimal() and 1 <= int(x) <= len(lista) for x in partes):
            return [lista[n - 1] for n in dict.fromkeys(map(int, partes))]
        _error_echo(f"Error: escribe números del 1 al {len(lista)}, «todos» o nada.")


def _cancelar() -> None:
    _aviso_echo("Cancelado: no se ha cambiado nada.")
    raise typer.Exit(code=2)


def _tamano(s: Sitio, elegidos: list[Pendiente]) -> str:
    """Lo que ocupan la base de datos y las carpetas elegidas. Solo lectura."""
    medidor = undo.Copia.crear(s, "update")  # no crea nada: la carpeta nace al guardar
    tamanos = medidor._tamanos()
    base = sum(tamanos.get(tabla, 0) for tabla in medidor._tablas_del_sitio())
    ordenes = "".join(
        f'mide {i} "${"T" if p.tipo == "theme" else "P"}" {shlex.quote(p.slug)}\n'
        for i, p in enumerate(elegidos)
    )
    hecho = inspectors.wordpress._correr(s, _MEDIR_SCRIPT + ordenes)
    claves = importar._parse_claves(hecho[1]) if hecho else {}
    carpetas = [claves.get(f"kb{i}", "") for i in range(len(elegidos))]
    if not all(kb.isdigit() for kb in carpetas):
        return "no pude medir cuánto ocupan"
    return importar._humano(base + 1024 * sum(map(int, carpetas)))


def _preparar(
    s: Sitio, lista: list[Pendiente], exacta: bool
) -> tuple[list[Pendiente], snapshot.Foto, Copia]:
    """Elegir, confirmar, foto y copia de la base de datos. En el sitio no cambia nada.

    Con `exacta` no hay que elegir: ya se ha nombrado el único.
    """
    elegidos = [p for p in (lista if exacta else _elegir(lista)) if not p.salta]
    if not elegidos:
        _cancelar()
    # Primero los inactivos, luego los activos, los temas y al final WordPress.
    activos = _activos(s)
    elegidos.sort(
        key=lambda p: (
            p.tipo == "core", p.tipo == "theme", p.tipo == "plugin" and p.slug in activos
        )
    )

    _texto_echo("Se va a actualizar:")
    for p in elegidos:
        _texto_echo(f"  {_nombre(p)}: {finding.limpio(p.ahora)} → {finding.limpio(p.nueva)}")
    copiados = [p for p in elegidos if p.tipo != "core"]
    carpetas = "1 carpeta" if len(copiados) == 1 else f"{len(copiados)} carpetas"
    que = f"{carpetas} y la base de datos" if copiados else "la base de datos"
    _texto_echo(f"Copia: {que} ({_tamano(s, copiados)}).")
    if copiados:
        _secundario_echo(
            "Si uno falla repongo su carpeta; eso no deshace sus cambios en la base de datos."
        )
    if len(copiados) < len(elegidos):
        _secundario_echo(
            "De WordPress no guardo ficheros: si falla, reinstalo los oficiales de la versión "
            "que hay ahora; eso no deshace sus cambios en la base de datos."
        )
    if exacta and copiados:
        _secundario_echo(
            "Se descarga de wordpress.org y sustituye la que hay: si no se publica allí (de "
            "pago o propio), responde «n»."
        )
    if exacta and _baja(elegidos[0]):
        _aviso_echo(
            "Es una versión anterior: lo que la de ahora cambió en la base de datos se queda."
        )
    if not importar._si("¿Actualizar? [s/n]"):
        _cancelar()

    antes = snapshot.tomar(s)
    _exigir_comparable(antes)
    copia = undo.Copia.crear(s, "update")
    _secundario_echo("Guardando la base de datos…")
    copia.tablas(None)
    return elegidos, antes, copia


def _apuntar(s: Sitio, resultados: list[tuple[Pendiente, Resultado]], extra: str = "") -> None:
    partes = []
    for estado, titulo in (("hecho", "actualizados"), ("repuesto", "repuestos"), ("grave", "mal")):
        suyos = [
            f"{p.slug} {p.nueva}" if estado == "hecho" else p.slug
            for p, r in resultados
            if r.estado == estado
        ]
        if suyos:
            partes.append(f"{titulo}: {', '.join(suyos)}")
    _session().anotar(s, "update", "; ".join(filter(None, [*partes, extra])))


def _recorrer(
    s: Sitio, copia: Copia, elegidos: list[Pendiente], antes: snapshot.Foto, exacta: bool
) -> tuple[list[tuple[Pendiente, Resultado]], list[Pendiente]]:
    """Uno a uno hasta el final o hasta uno `grave`. Devuelve (resultados, sin actualizar)."""
    resultados, sin = [], []
    foto = antes
    try:
        for p in elegidos:
            actualizar = actualizar_core if p.tipo == "core" else actualizar_uno
            try:
                r = actualizar(s, copia, p, foto, exacta=exacta)
            except WieError as exc:  # de este no se ha cambiado nada
                sin.append(p)
                _aviso_echo(f"- {_nombre(p)}: sin actualizar. {_session()._sanear(str(exc))}")
                continue
            resultados.append((p, r))
            nueva = f"{_nombre(p)} {finding.limpio(p.nueva)}"
            if r.estado == "hecho":
                _exito_echo(f"✓ {nueva}")
                foto = r.foto
            elif r.estado == "repuesto":
                repuesta = finding.limpio(r.anterior or p.ahora)
                _aviso_echo(f"✗ {nueva}: {r.motivo}. Repuesta la {repuesta}.")
                foto = r.foto
            else:
                _error_echo(f"✗ {nueva}: {r.motivo}")
                _texto_echo("Paro aquí: no sigo actualizando.")
                break
    except KeyboardInterrupt:
        _apuntar(s, resultados, "interrumpido")
        _error_echo(f"Interrumpido: no sigo. Para volver atrás: `wie undo {s.dominio}`.")
        raise typer.Exit(code=1) from None
    return resultados, sin


def _ya_mal(antes: snapshot.Foto) -> list[str]:
    """Lo que daba error antes de actualizar: eso no se compara."""
    mal = []
    for p in antes.paginas:
        if p.codigo[:1] not in ("2", "3"):
            mal.append(f"{snapshot._ruta(p.url)} ({finding.limpio(p.codigo)})")
        elif p.error:
            mal.append(f'{snapshot._ruta(p.url)} muestra "{finding.limpio(p.error)}"')
    if antes.carga:
        mal.append(f"WordPress no cargaba ({finding.limpio(antes.carga)})")
    return mal


def _terminar(copia: Copia) -> None:
    try:
        copia.terminar()
    except WieError as exc:
        _aviso_echo(f"Aviso: no pude dar la copia por terminada: {_session()._sanear(str(exc))}")


def _ofrecer_vuelta(
    s: Sitio, copia: Copia, antes: snapshot.Foto, en_marcha: bool, core: str
) -> bool:
    """Ofrece restaurar la copia entera, tablas incluidas: por defecto, no. True si lo hace.

    `core`: la versión de WordPress de antes, si se ha tocado y la copia no la devuelve.
    """
    elementos = copia.contenido()
    _aviso_echo("Puedes volver atrás del todo: también se deshace lo que había ido bien.")
    undo._resumir(s, copia, elementos)
    if core:
        _aviso_echo(_sin_core(core))
    if en_marcha:
        _aviso_echo(
            "La actualización puede seguir en marcha en el servidor: espera unos minutos antes "
            "de contestar «s», o seguiría escribiendo encima de lo repuesto."
        )
    if not importar._si("¿Restaurar la copia? [s/n]"):
        _aviso_echo(f"No la restauro. Cuando quieras: `wie undo {s.dominio}`.")
        return False
    _texto_echo("Restaurando...")
    try:
        copia.restaurar()
    except WieError:
        if copia.tablas_tocadas:  # WordPress seguiría sirviendo lo de antes de importar
            try:
                undo._vaciar_cache(s, tablas=True)
            except KeyboardInterrupt:  # que no tape por qué no se pudo restaurar
                _aviso_echo(undo._CACHE_SIN_VACIAR)
        raise
    apartado = finding.limpio(copia.apartado)
    try:
        _exito_echo(f"Restaurada. Lo que había quedó apartado en {apartado}.")
        _session().anotar(s, "update", "vuelta atrás completa tras actualizar")
        undo._vaciar_cache(s, tablas=True)
        undo._comprobar_web(s, antes)
    except KeyboardInterrupt:  # ya no hay que repetir nada: solo lo que falta
        _error_echo(
            "Interrumpido: la copia ya está restaurada, pero falta vaciar la caché "
            f"(`wie cache flush {s.dominio}`) y comprobar la web. Lo que había está en {apartado}."
        )
        raise typer.Exit(code=1) from None
    return True


def _sin_core(version: str) -> str:
    return (
        "La copia no guarda los ficheros de WordPress: restaurarla no cambia su versión. Para "
        f"volver a la {version}, en el servidor: {_orden_de_reinstalar(version)}."
    )


def _actualizar(s: Sitio, lista: list[Pendiente], exacta: bool) -> None:
    """Pregunta, actualiza, resume y sale con su código."""
    try:
        elegidos, antes, copia = _preparar(s, lista, exacta)
    except KeyboardInterrupt:
        _aviso_echo("Interrumpido: no se ha actualizado nada.")
        raise typer.Exit(code=2) from None
    resultados, sin = _recorrer(s, copia, elegidos, antes, exacta)
    if not resultados:
        _terminar(copia)
        _aviso_echo("No se ha actualizado nada.")
        raise typer.Exit(code=2)

    ultimo = resultados[-1][1]
    grave = ultimo.estado == "grave"
    atender, en_marcha = False, ultimo.en_marcha
    # WordPress actualizado o a medias: `wie undo` no devuelve su versión.
    core = next(
        (r.anterior for p, r in resultados if p.tipo == "core" and r.estado != "repuesto"), ""
    )

    def interrumpido(que: str) -> None:
        _error_echo(f"Interrumpido: {que}")
        if core:
            _aviso_echo(_sin_core(core), err=True)

    if grave:
        _pedir_bases(_con_base(resultados), "no toco nada más con la web mal")
    else:
        try:
            atender, en_marcha = _actualizar_bases(s, resultados)
        except KeyboardInterrupt:
            _apuntar(s, resultados, "interrumpido")
            interrumpido(
                "la actualización de una base de datos puede seguir en el servidor. Espera unos "
                f"minutos, mira la web y, para volver atrás: `wie undo {s.dominio}`."
            )
            raise typer.Exit(code=1) from None
    if not en_marcha:  # si la orden sigue, la copia se queda «en curso»
        _terminar(copia)
    _apuntar(s, resultados)

    peor = []
    try:
        # Con uno grave no se vacía: las páginas guardadas pueden ser lo único que se ve.
        if not grave:
            atender = undo._vaciar_cache(s, tablas=False) or atender
            despues = snapshot.tomar(s, [p.url for p in antes.paginas])
            peor = snapshot.comparar(antes, despues)
    except WieError as exc:
        atender = True
        _aviso_echo(f"No pude terminar de comprobar: {_session()._sanear(str(exc))}")
    except KeyboardInterrupt:
        interrumpido(
            "no he terminado de vaciar la caché ni de comprobar la web. Para volver atrás: "
            f"`wie undo {s.dominio}`."
        )
        raise typer.Exit(code=1) from None
    for frase in peor:
        _aviso_echo(f"Ha empeorado: {frase}")

    cuenta = [r.estado for _, r in resultados]
    partes = [f"Hechos {cuenta.count('hecho')}", f"repuestos {cuenta.count('repuesto')}"]
    for texto, n in (
        ("mal", cuenta.count("grave")),
        ("sin actualizar", len(sin)),
        ("sin intentar", len(elegidos) - len(resultados) - len(sin)),
    ):
        if n:
            partes.append(f"{texto} {n}")
    _texto_echo(f"{', '.join(partes)}. Volver atrás: wie undo {s.dominio}")
    if core and not (grave or peor):
        _secundario_echo(_sin_core(core))
    if grave or cuenta.count("repuesto"):
        _aviso_echo(
            "Reponer una carpeta no deshace los cambios que hiciera en la base de datos. Suele "
            "funcionar, pero compruébalo."
        )
    if ya := _ya_mal(antes):
        _aviso_echo(f"Ya fallaba antes de actualizar: {', '.join(ya)}. Mira la web.")

    restaurada = False
    if grave or peor:
        try:
            restaurada = _ofrecer_vuelta(s, copia, antes, en_marcha, core)
        except KeyboardInterrupt:
            _error_echo(f"Interrumpido. Repite la vuelta atrás con `wie undo {s.dominio}`.")
            raise typer.Exit(code=1) from None
    if grave and not restaurada:
        _aviso_echo(
            f"No he vaciado las cachés: cuando la web esté bien, `wie cache flush {s.dominio}`."
        )
    mal = sin or peor or ya or atender or any(e != "hecho" for e in cuenta)
    raise typer.Exit(code=2 if mal else 0)


def _opciones(only: list[str] | None, minor: bool, version: str | None) -> list[str] | None:
    """Los nombres de `--only`; None sin él. `ValueError` si las opciones no cuadran."""
    nombres = None
    if only:
        nombres = list(dict.fromkeys(n.strip() for n in ",".join(only).split(",") if n.strip()))
        if not nombres:
            raise ValueError("--only está vacío: escribe los nombres separados por comas.")
    if version is not None:
        if len(nombres or ()) != 1:
            raise ValueError(
                "--version necesita exactamente un --only, por ejemplo "
                "`--only akismet --version 5.3`."
            )
        if minor:
            raise ValueError("--version ya dice la versión: quita --minor.")
        if not _VERSION.fullmatch(version):
            raise ValueError(
                f"--version «{finding.limpio(version)}» no parece una versión: escribe algo como 5.3.4."
            )
    return nombres


@app.command("update")
def actualizar_command(
    servidor: str = typer.Argument(None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config."),
    sitio: str = typer.Argument(None, help="Dominio del sitio; si falta, se pregunta."),
    identity: Path = typer.Option(None, "-i", "--identity", help="Clave privada SSH."),
    port: int = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535),
    only: list[str] = typer.Option(
        None, "--only", help="Solo estos plugins o temas, separados por comas; `core` es WordPress."
    ),
    minor: bool = typer.Option(
        False, "--minor", help="Solo versiones menores: de 5.3 a 5.3.4, no a 5.4 ni a 6.0."
    ),
    version: str = typer.Option(
        None, "--version", help="Versión exacta de un único --only; también para bajar."
    ),
    as_json: bool = typer.Option(False, "--json", help="Salida JSON; no cambia nada."),
) -> None:
    """Actualiza plugins, temas y WordPress uno a uno, con confirmación y vuelta atrás."""
    try:
        nombres = _opciones(only, minor, version)  # antes de conectar
    except ValueError as exc:
        if as_json:
            _session().emitir("update", error=str(exc))
        else:
            _error_echo(f"Error: {exc}")
        raise typer.Exit(code=1) from None
    with _session().abrir_sitio(
        servidor, sitio, identity, port, comando="update", as_json=as_json, escribe=not as_json
    ) as s:
        exacta = version is not None
        if exacta:
            lista = version_pedida(s, nombres[0], version)
        else:
            lista = pendientes(s, nombres, menores=minor)
        if any(p.en_git for p in lista):
            _aviso_echo(
                "Aviso: hay control de versiones en una carpeta superior: actualizar dejará "
                "cambios sin guardar en git.",
                err=True,
            )
        if as_json:
            _session().emitir(
                "update",
                sitio=s.dominio,
                pendientes=[
                    {k: finding.limpio(v) if isinstance(v, str) else v for k, v in asdict(p).items()}
                    for p in lista
                ],
            )
        elif not lista and exacta:
            que = "WordPress" if nombres == ["core"] else finding.limpio(nombres[0])
            _exito_echo(f"{que} ya está en la {version}: no hay nada que cambiar.")
        elif not lista:
            _exito_echo("Nada que actualizar." if nombres or minor else "Todo al día.")
        else:
            _mostrar(lista)
            if all(p.salta for p in lista):
                _aviso_echo("wie no puede actualizar nada de esto: no se ha cambiado nada.")
                raise typer.Exit(code=2)
            _actualizar(s, lista, exacta)
