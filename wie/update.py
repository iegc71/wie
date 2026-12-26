"""`wie update`: plugins, temas y WordPress.

El comando, por ahora, solo lista lo pendiente. `actualizar_uno` actualiza un
plugin o un tema y lo repone si la web empeora.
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
from wie.cli import _aviso_echo, _exito_echo, app
from wie import finding, importar, inspectors, snapshot, vulnerabilities  # quizá a medio importar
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

# Qué carpeta (o fichero) va a cambiar, relativa a la raíz del sitio, y si hay otra
# actualización en marcha: WordPress ignora un `.maintenance` de más de 10 minutos.
# Necesita TIPO y S.
_LOCALIZAR_SCRIPT = r"""
[ -z "$(find "$R/.maintenance" -prune -mmin -10 2>/dev/null)" ] || printf 'WIE\tmantenimiento\tsi\n'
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


def pendientes(s: Sitio) -> list[Pendiente]:
    """Plugins, temas y WordPress con versión nueva, en ese orden. Solo lectura."""
    listados = {
        tipo: _listado(s, que, f"{tipo} list --fields={_CAMPOS}", "name")
        for tipo, que in (("plugin", "la lista de plugins"), ("theme", "la lista de temas"))
    }
    nucleo = _listado(s, "las actualizaciones de WordPress", "core check-update", "version")

    lista, pedidos = [], []
    for tipo, elementos in listados.items():
        for e in elementos:
            if e.get("update") not in ("available", "unavailable"):
                continue
            p = Pendiente(
                tipo, e["name"], e.get("title", ""), e.get("version", ""),
                e.get("update_version", ""),
            )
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
        lista.append(
            Pendiente(
                "core", "core", "WordPress", s.info.get("wp_version") or "?",
                vulnerabilities.ordenar(validas or versiones)[-1],
                "" if validas else "no entiendo la versión que ofrece WordPress",
            )
        )
    return lista


def _wp_cli_3(s: Sitio) -> bool:
    hecho = inspectors.wordpress._correr(s, f"wpx cli version {importar._WP_RAPIDO}")
    visto = _WP_CLI.search(hecho[1]) if hecho and not hecho[0] else None
    if not visto:
        raise WieError(
            "no pude saber la versión de WP-CLI, así que no actualizo. Compruébala en el "
            "servidor con `wp cli version`."
        )
    return int(visto[1]) >= 3


def _localizar(s: Sitio, p: Pendiente) -> str:
    """La ruta que hay que copiar antes de actualizar `p`."""
    variables = f"TIPO={p.tipo}\nS={shlex.quote(p.slug)}\n"
    hecho = inspectors.wordpress._correr(s, variables + _LOCALIZAR_SCRIPT)
    datos = importar._parse_claves(hecho[1]) if hecho else {}
    if "mantenimiento" in datos:
        raise WieError(
            "hay un .maintenance reciente: otra actualización está en marcha o se acaba de "
            "cortar. No toco nada; vuelve a intentarlo en 10 minutos."
        )
    if "ruta" not in datos:
        raise WieError(
            f"no sé qué copiar antes de actualizar «{p.slug}» (se cortó la conexión, no está, "
            "hay dos con ese nombre o está fuera de la raíz del sitio): no lo actualizo."
        )
    return datos["ruta"]


def _lanzar(s: Sitio, orden: str, ruta: str) -> tuple[int, str, str] | None:
    """La orden de actualizar. El `.maintenance` que escriba se borra en el mismo script,
    para que pase aunque se corte la conexión; uno de antes que no cambie no es suyo.

    Apunta también lo que aparezca nuevo junto a `ruta` y si `ruta` sigue ahí.
    """
    junto = shlex.quote(posixpath.dirname(ruta))
    return inspectors.wordpress._correr(
        s,
        # Lo que dice y si está en vigor: WordPress ignora el de más de 10 minutos.
        'estado() { [ ! -e "$R/.maintenance" ] || '
        '{ cksum < "$R/.maintenance"; find "$R/.maintenance" -prune -mmin -10; }; }\n'
        'M=$(estado)\n'
        f'D="$R/"{junto}\n'
        'A=$(ls -A "$D")\n'
        f"{orden}\nC=$?\n"
        '[ "$(estado)" = "$M" ] || rm -f "$R/.maintenance"\n'
        'ls -A "$D" | while IFS= read -r N; do\n'
        '  printf \'%s\\n\' "$A" | grep -qxF -- "$N" || printf \'\\nWIE\\tnueva\\t%s\\n\' "$N"\n'
        'done\n'
        f'Q=no; [ ! -e "$R/"{shlex.quote(ruta)} ] || Q=si\n'
        "printf '\\nWIE\\tqueda\\t%s\\n' \"$Q\"\n"
        "(exit $C)",
    )


def _cambiar(s: Sitio, p: Pendiente, ruta: str, opciones: str) -> tuple[str, list[str]] | None:
    """Actualiza. Devuelve el motivo del fallo ("" si WP-CLI dice que está hecho) y las
    rutas nuevas que han aparecido; None si la orden no terminó y puede seguir en marcha."""
    argumentos = f"{p.tipo} update {shlex.quote(p.slug)}{opciones} --format=json"
    hecho = _lanzar(s, f"wpx {argumentos}", ruta)
    anterior = ""
    if hecho and hecho[0] and "Allowed memory size" in hecho[1] + hecho[2]:
        anterior = hecho[1]
        php = '$L php -d memory_limit=512M "$WPBIN" --path="$R" $ALLOWROOT'
        hecho = _lanzar(s, f"{php} {argumentos}", ruta)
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


def actualizar_uno(s: Sitio, copia: Copia, pendiente: Pendiente, antes: snapshot.Foto) -> Resultado:
    """Actualiza un plugin o un tema; si falla o la web empeora, repone su carpeta.

    `WieError`: no se ha actualizado nada. Una vez lanzada la orden, siempre
    devuelve un `Resultado`. No termina la copia ni vacía la caché.
    """
    slug = pendiente.slug
    if pendiente.tipo not in ("plugin", "theme") or not _NOMBRE.fullmatch(slug) or pendiente.salta:
        raise WieError(f"«{finding.limpio(slug)}» no se puede actualizar así: no toco nada.")
    if antes.carga and not any(p.codigo[:1] in ("2", "3") for p in antes.paginas):
        raise WieError(
            "la web ya no responde antes de actualizar: no habría con qué comparar, así que no "
            "toco nada. Arréglala primero; `wie check` dice qué pasa."
        )
    opciones = " --include-vcs" if pendiente.en_git and _wp_cli_3(s) else ""
    ruta = _localizar(s, pendiente)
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
        cambio = _cambiar(s, pendiente, ruta, opciones)
        if cambio is None:
            return Resultado(
                "grave", antes,
                "la actualización no terminó (se cortó la conexión o tardó demasiado) y puede "
                "seguir en marcha en el servidor, así que no repongo encima. Espera unos "
                f"minutos, mira la web y vuelve atrás con {volver}.",
            )
        fallo, nuevas = cambio
        time.sleep(_ESPERA_OPCACHE)
        despues = snapshot.tomar(s, urls)
        peor = snapshot.comparar(antes, despues)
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
        if sigue := snapshot.comparar(antes, despues):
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


@app.command("update")
def actualizar_command(
    servidor: str = typer.Argument(None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config."),
    sitio: str = typer.Argument(None, help="Dominio del sitio; si falta, se pregunta."),
    identity: Path = typer.Option(None, "-i", "--identity", help="Clave privada SSH."),
    port: int = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535),
    as_json: bool = typer.Option(False, "--json", help="Salida JSON; no cambia nada."),
) -> None:
    """Lista los plugins, temas y WordPress con versión nueva. No cambia nada."""
    with _session().abrir_sitio(
        servidor, sitio, identity, port, comando="update", as_json=as_json
    ) as s:
        lista = pendientes(s)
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
        elif not lista:
            _exito_echo("Todo al día.")
        else:
            _mostrar(lista)
