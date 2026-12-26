"""Copias antes de cambiar algo y vuelta atrás.

Cada copia es una carpeta fuera de la web con un `manifiesto.json`. Al volver
atrás, lo que hay en ese momento se aparta en `vuelta-<fecha>`, dentro de la
propia copia: no se borra.

Nada que pueda escribir el usuario web decide qué hace root:
- WordPress nunca se ejecuta como root: `abrir_sitio` se niega si el dueño del
  sitio tiene uid 0 y, entrando como root, lo del sitio va como su dueño.
- La carpeta de la copia es suya, así que todo lo que la toca se ejecuta como
  él.
- Los ficheros de root, con su ruta y lo apartado al volver atrás, van a un
  almacén que solo root puede escribir (`_ALMACEN`). El manifiesto del sitio
  solo guarda su número, para conservar el orden.

El manifiesto y los nombres que devuelve el servidor son datos: se validan
antes de usarlos y todo entra en los scripts con `shlex.quote`.

Aquí está también el comando `wie undo`.
"""

from __future__ import annotations

import base64
import json
import posixpath
import re
import shlex
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from rich.table import Table
from rich.text import Text

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
from wie.cli import (
    _aviso_echo,
    _error_echo,
    _exito_echo,
    _preguntar,
    _secundario_echo,
    _texto_echo,
    app,
    console,
)
from wie import finding, snapshot  # módulos: pueden estar aún a medio importar
from wie.importar import (
    _DOMINIO_RE,
    _WP_RAPIDO,
    _carpeta_respaldos,
    _detalle,
    _humano,
    _parse_claves,
    _si,
)
from wie.importar import _ImportarError as WieError  # una sola clase de error

if TYPE_CHECKING:
    from wie.session import Sitio

_ALMACEN = "/var/backups/wie"  # las copias de los ficheros de root
_UID_ROOT = 0
_AUTOLOAD = ("yes", "no", "on", "off", "auto", "auto-on", "auto-off")
_TABLA_RE = re.compile(r"[\w$][\w$-]*")
_MODO_RE = re.compile(r"[0-7]{3,4}")
_NUMERO_RE = re.compile(r"([0-9]+)(?:\.|$)")  # el de un nombre de copia
_CARPETA_RE = re.compile(r"([0-9]{8}-[0-9]{6})(?:-([0-9]+))?")
_COPIAS = {
    "carpeta": re.compile(r"[0-9]+\.tar\.gz"),
    "tablas": re.compile(r"[0-9]+\.sql\.gz"),
    "fichero": re.compile(r"[0-9]+"),
    "movido": re.compile(r"[0-9]+"),
}

# Espacio libre donde está (o estará) la copia. Necesita B.
_LIBRE = r"""
D=$B
while [ ! -d "$D" ]; do D=$(dirname "$D"); done
printf 'WIE\tlibre_kb\t%s\n' "$(df -Pk "$D" | awk 'NR==2{print $4}')"
"""

# Crea $D, o $D-2, $D-3… si ya existe: dos copias nunca comparten carpeta.
_CREAR = r"""
N=1; C=$D
while [ -e "$C" ] || ! mkdir "$C"; do
  [ -e "$C" ] || exit 3
  N=$((N+1)); C="$D-$N"
done
"""

# Aparta $R/$P en $T/sustituido sin meterlo dentro de algo ya apartado. Deja en S
# dónde ha quedado. Necesita R, P, T y N (número de la copia).
_APARTAR = r"""
S=""
if [ -e "$R/$P" ] || [ -L "$R/$P" ]; then
  S="$T/sustituido/$P"
  if [ -e "$S" ] || [ -L "$S" ]; then S="$T/sustituido/_$N/$P"; fi
  mkdir -p "$(dirname "$S")"
  mv "$R/$P" "$S"
fi
"""

# Del almacén: de root ($U), sin ser un enlace y sin que otros puedan escribir.
_SEGURO = r"""seguro() {
  [ ! -L "$2" ] && [ "$1" "$2" ] &&
  ls -ldn "$2" | awk -v u="$U" '{ exit !($3 == u && substr($1,6,1) != "w" && substr($1,9,1) != "w") }'
}
"""

# Root no se fía de la ruta: entra en la carpeta de $F, comprueba dónde está de
# verdad y desde ahí usa nombres relativos, que un cambio posterior no desvía.
# ESPERADA es la ruta real guardada; vacía, al copiar.
_EN_SU_CARPETA = r"""
cd -P "$(dirname "$F")" 2>/dev/null || { echo "wie: no existe la carpeta de $F o no puedo entrar en ella" >&2; exit 3; }
DIR=$(pwd -P); NOMBRE=$(basename "$F"); REAL="${DIR%/}/$NOMBRE"
[ -z "$ESPERADA" ] || [ "$REAL" = "$ESPERADA" ] || { echo "wie: la ruta real de $F ya no es $ESPERADA sino $REAL" >&2; exit 3; }
[ ! -L "./$NOMBRE" ] || { echo "wie: $F es un enlace simbólico" >&2; exit 3; }
[ ! -e "./$NOMBRE" ] || [ -f "./$NOMBRE" ] || { echo "wie: $F no es un fichero" >&2; exit 3; }
"""

# Lo recién leído con `cp -P` tiene que ser un fichero: un enlace sigue siéndolo.
_NORMAL = r"""normal() {
  [ ! -L "$1" ] && [ -f "$1" ] && return 0
  rm -rf "$1"; echo "wie: $F no es un fichero normal" >&2; exit 3
}
"""

# Una subcarpeta solo de root dentro de la verificada. Lo nuevo se escribe en
# ella y entra con un renombrado que no sigue enlaces ni entra en carpetas (-T en
# GNU, -h en BSD): el fichero activo nunca queda a medias. Necesita `seguro`.
_EN_PRIVADO = r"""
TMP=$(mktemp -d ./.wie.XXXXXX)
cd -P "$TMP"
{ [ "$(pwd -P)" = "${DIR%/}/${TMP#./}" ] && seguro -d .; } || { echo "wie: la subcarpeta temporal de $F no es la que he creado" >&2; exit 3; }
trap 'rm -f ./nuevo; cd -P .. && rmdir "$TMP" || :' EXIT
renombrar() {
  if mv --help 2>&1 | grep -q -e '-T'; then mv -fT "$1" "$2"
  else { [ -L "$2" ] || [ ! -d "$2" ]; } && mv -fh "$1" "$2"; fi
}
poner() { cp -p "$1" ./nuevo && renombrar ./nuevo "../$NOMBRE"; }
"""

# Lo que pide copiar $F (0 si no existe).
_MEDIR_FICHERO = r"""if [ -e "$F" ]; then
  [ -f "$F" ] || { echo "wie: $F no es un fichero" >&2; exit 3; }
  K=$(du -skL "$F" | cut -f1)
else
  D=$(dirname "$F")
  [ ! -d "$D" ] || [ -x "$D" ] || { echo "wie: no puedo mirar dentro de $D" >&2; exit 3; }
  K=0
fi
printf 'WIE\tnecesita_kb\t%s\n' "$K"
"""

# Lo que habrá que escribir al reponer la carpeta $P. Apartar lo que hay es
# renombrarlo, que no ocupa, salvo que la copia ($B) esté en otro disco: entonces
# apartar y poner son copias, y además tiene que caber en el disco de la web.
# `df` sigue los enlaces y distingue los montajes, que `mv` tampoco cruza.
_MEDIR_CARPETA = r"""gzip -t "$B/$K" || { echo "wie: la copia $K está dañada" >&2; exit 3; }
N=$(($(gzip -dc "$B/$K" | wc -c) / 1024 + 1))
D=$(dirname "$R/$P")
while [ ! -d "$D" ]; do D=$(dirname "$D"); done
disco() { df -P "$1" | awk 'NR==2{$2=$3=$4=$5=""; print}'; }
A=0
X=$(disco "$D")
if [ -z "$X" ] || [ "$X" != "$(disco "$B")" ]; then
  [ ! -e "$R/$P" ] || A=$(du -sk "$R/$P" | cut -f1)
  L=$(df -Pk "$D" | awk 'NR==2{print $4}')
  [ "$(((${L:-0} + A) * 2))" -ge "$((N * 3))" ] ||
    { echo "wie: no hay espacio en el disco de la web para reponer $P" >&2; exit 3; }
fi
printf 'WIE\tnecesita_kb\t%s\n' "$((A + N))"
"""

# Lo que ocupa lo que hay ahora en $F y habrá que apartar.
_MEDIR_APARTADO = r"""KB=0
[ ! -e "$F" ] || KB=$(du -skL "$F" | cut -f1)
printf 'WIE\tnecesita_kb\t%s\n' "$KB"
"""

# Ctrl+C corta el `ssh` de aquí, no lo que ya esté corriendo allí.
_INTERRUMPIDO = (
    "lo has interrumpido. La orden que estaba en marcha puede seguir en el servidor: espera "
    "unos minutos antes de repetir."
)

_AUTOLOAD_PHP = r"""<?php
// $args[0] = JSON {"opcion": "valor de autoload anterior"}, en base64.
global $wpdb;
$mal = [];
foreach (json_decode(base64_decode($args[0]), true) as $opcion => $antes) {
    if (!in_array($antes, ['yes', 'no', 'on', 'off', 'auto', 'auto-on', 'auto-off'], true)) { $mal[] = $opcion; continue; }
    $r = $wpdb->update($wpdb->options, ['autoload' => $antes], ['option_name' => $opcion]);
    if ($r === false) { $mal[] = $opcion; }
    wp_cache_delete($opcion, 'options');
}
wp_cache_delete('alloptions', 'options');
wp_cache_delete('notoptions', 'options');
echo 'WIE_JSON ' . wp_json_encode(['fallos' => $mal]) . "\n";
"""


def _ahora() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S")


def _variables(**valores: str) -> str:
    return "".join(f"{nombre}={shlex.quote(valor)}\n" for nombre, valor in valores.items())


def _ejecutar(
    s: Sitio, script: str, accion: str, *, root: bool = False, entrada: bytes | None = None
) -> str:
    """Ejecuta como el dueño del sitio (o como root) y falla si el script falla."""
    if root:
        r = s.remoto.como_root(script, entrada=entrada)
    else:
        r = s.remoto.run(script, entrada=entrada)
    if r.returncode != 0:
        raise WieError(f"falló al {accion} en el VPS ({_detalle(r)}).")
    return r.stdout


def _base(s: Sitio) -> str:
    """La carpeta donde van las copias de este sitio."""
    r = s.remoto
    home = s.info.get("home_dir", "")
    return posixpath.dirname(_carpeta_respaldos(r.root, r.cfg, home, s.dominio, "x"))


def _ruta_valida(ruta, *, root: bool = False) -> bool:
    """Relativa a la raíz del sitio (absoluta si es de root), sin `.` ni `..`."""
    if not isinstance(ruta, str) or any(c in ruta for c in "\0\n\r"):
        return False
    if root:
        if not ruta.startswith("/"):
            return False
        ruta = ruta[1:]
    return all(parte not in ("", ".", "..") for parte in ruta.split("/"))


def _exigir_ruta(ruta: str, *, root: bool = False) -> None:
    if not _ruta_valida(ruta, root=root):
        forma = "absoluta" if root else "relativa a la raíz del sitio"
        raise WieError(f"ruta no válida para una copia: «{ruta}» (tiene que ser {forma}, sin «..»).")


def _tablas_validas(tablas) -> bool:
    return (
        isinstance(tablas, list)
        and bool(tablas)
        and all(isinstance(t, str) and _TABLA_RE.fullmatch(t) for t in tablas)
    )


def _modo_valido(modo) -> bool:
    """Tres o cuatro dígitos octales, sin escritura para otros."""
    return isinstance(modo, str) and bool(_MODO_RE.fullmatch(modo)) and not int(modo, 8) & 0o002


def _numero_valido(numero) -> bool:
    return type(numero) is int and numero > 0  # `True` no es un número


def _elemento_valido(e: dict, cfg: str) -> bool:
    """¿Se puede usar un elemento del manifiesto del sitio? `cfg`, el wp-config.php de ahora."""
    tipo = e.get("tipo")
    if tipo == "autoload":
        return isinstance(e.get("opcion"), str) and bool(e["opcion"]) and e.get("antes") in _AUTOLOAD
    if not isinstance(tipo, str) or tipo not in _COPIAS:
        return False
    if tipo == "fichero" and e.get("root") is True:
        return _numero_valido(e.get("id"))  # lo demás sale del almacén de root
    copia = e.get("copia")
    if not isinstance(copia, str) or not _COPIAS[tipo].fullmatch(copia):
        return False
    if tipo == "tablas":
        return _tablas_validas(e.get("tablas"))
    if tipo == "fichero":
        if e.get("root") is not False or not isinstance(e.get("existia"), bool):
            return False
        if "modo" in e and not _modo_valido(e["modo"]):
            return False
        ruta = e.get("ruta")
        return _ruta_valida(ruta) or (ruta == cfg and _ruta_valida(cfg, root=True))
    return _ruta_valida(e.get("ruta"))


def _entrada_de_root(e) -> bool:
    return (
        isinstance(e, dict)
        and _numero_valido(e.get("id"))
        and _ruta_valida(e.get("ruta"), root=True)
        and _ruta_valida(e.get("real"), root=True)
        and isinstance(e.get("existia"), bool)
        and isinstance(e.get("pendiente", False), bool)
    )


def _es_de_root(e: dict) -> bool:
    return e.get("tipo") == "fichero" and e.get("root") is True


def _nombre(e: dict) -> str:
    if e["tipo"] == "tablas":
        return "las tablas " + ", ".join(e["tablas"][:3]) + ("…" if len(e["tablas"]) > 3 else "")
    if e["tipo"] == "autoload":
        return f"el autoload de «{e['opcion']}»"
    return f"«{e['ruta']}»"


def _variable_fichero(ruta: str) -> str:
    # Relativa: cuelga de $R, que solo existe en los scripts del sitio.
    return f"F={shlex.quote(ruta)}\n" if ruta.startswith("/") else f'F="$R/"{shlex.quote(ruta)}\n'


@dataclass
class Copia:
    """Lo que se guarda antes de un cambio. La carpeta nace con el primer elemento."""

    s: Sitio
    comando: str
    fecha: str
    raiz: str  # la web: varias pueden compartir dominio y carpeta de copias
    base: str | None = None  # donde van las copias del sitio; se sabe al usarla
    ruta: str | None = None  # carpeta de la copia en el servidor
    estado: str = "en curso"  # → hecha → deshecha
    elementos: list[dict] = field(default_factory=list)
    bytes: int = 0  # tamaño en disco (sin lo de root); solo al listar
    _numero: int = 0
    _de_root: list[dict] | None = None  # lo escrito en el almacén; None: sin crear
    _listada: bool = False  # leída del servidor: puede tener cosas sin apuntar
    apartado: str = ""  # tras `restaurar`: dónde queda lo que había
    tablas_tocadas: bool = False  # `restaurar` ha llegado a importar, entero o no
    avisos: list[str] = field(default_factory=list)  # de `restaurar`: lo que queda por hacer

    # --- Crear y listar -----------------------------------------------------

    @classmethod
    def crear(cls, s: Sitio, comando: str) -> Copia:
        """No pide nada al servidor: la carpeta nace con el primer elemento."""
        return cls(s, comando, _ahora(), s.remoto.root)

    @classmethod
    def listar(cls, s: Sitio) -> list[Copia]:
        """Las copias de este sitio con manifiesto, de la más nueva a la más vieja."""
        base = _base(s)
        salida = _ejecutar(
            s,
            _variables(B=base)
            + r"""for d in "$B"/*/; do
  d=${d%/}; m="$d/manifiesto.json"
  [ -f "$m" ] || continue
  printf 'WIE\t%s\t%s\t%s\n' "${d##*/}" "$(du -sk "$d" 2>/dev/null | cut -f1)" "$(tr -d '\t\r\n' < "$m")"
done
""",
            "leer las copias",
        )
        copias = []
        for linea in salida.split("\n"):
            partes = linea.split("\t", 3)
            if len(partes) != 4 or partes[0] != "WIE":
                continue
            _, nombre, kb, texto = partes
            orden = _CARPETA_RE.fullmatch(nombre)
            if not orden:
                continue
            try:
                m = json.loads(texto)
                if m["version"] != 1:
                    raise ValueError
                sitio, raiz, elementos = m["sitio"], m["raiz"], m["elementos"]
                datos = [m["comando"], m["fecha"], m["estado"], raiz]
                if not all(isinstance(d, str) for d in datos) or not isinstance(elementos, list):
                    raise ValueError
                if not all(isinstance(e, dict) and isinstance(e.get("tipo"), str) for e in elementos):
                    raise ValueError
            except (ValueError, KeyError, TypeError, RecursionError):
                _aviso_echo(
                    f"Aviso: ignoro la copia {finding.limpio(base)}/{nombre}: su manifiesto no "
                    "se entiende.",
                    err=True,
                )
                continue
            # La carpeta puede ser común a varios sitios, hasta del mismo dominio.
            if sitio != s.dominio or raiz != s.remoto.root:
                continue
            copia = cls(
                s, datos[0], datos[1], raiz, base=base, ruta=f"{base}/{nombre}", estado=datos[2],
                elementos=elementos, bytes=int(kb) * 1024 if kb.isdigit() else 0, _listada=True,
            )
            copias.append(((orden[1], int(orden[2] or 1)), copia))
        return [copia for _, copia in sorted(copias, key=lambda par: par[0], reverse=True)]

    def borrar(self) -> None:
        """Borra la copia entera, también lo apartado al volver atrás.

        Primero la parte de root: si falla, la otra se queda como está.
        """
        if self.ruta is None:
            return
        self._exigir_misma_web()
        if self.s.root or any(map(_es_de_root, self.elementos)):
            # Así lo escribe `_escribir_en_root`.
            suyo = " && ".join(
                f'grep -qF -- {shlex.quote(texto)} "$A/manifiesto.json"'
                for texto in ('"copia": ' + json.dumps(self.ruta), '"raiz": ' + json.dumps(self.raiz))
            )
            _ejecutar(
                self.s,
                _variables(A=self._almacen())
                + '[ -e "$A" ] || [ -L "$A" ] || exit 0\n'
                + '{ [ ! -L "$A" ] && [ -d "$A" ]; } || exit 3\n'
                + f'[ ! -f "$A/manifiesto.json" ] || {{ {suyo}; }} '
                + '|| { echo "wie: la parte de root es de otra copia o de otra web" >&2; exit 3; }\n'
                + 'rm -rf "$A"\n',
                "borrar la parte de root de la copia",
                root=True,
            )
        _ejecutar(
            self.s, _variables(B=self.ruta) + '[ -d "$B" ] || exit 3\nrm -rf "$B"\n', "borrar la copia"
        )

    # --- Piezas -------------------------------------------------------------

    def _donde(self) -> str:
        """La carpeta de la copia, o donde va a estar."""
        if self.ruta is not None:
            return self.ruta
        if self.base is None:
            self.base = _base(self.s)
        return self.base

    def _exigir_misma_web(self) -> None:
        if self.raiz != self.s.remoto.root:
            raise WieError(
                f"la copia {self.ruta} es de otra web ({self.raiz}), no de {self.s.remoto.root}: "
                "no toco nada."
            )

    def _almacen(self) -> str:
        """La carpeta de root de esta copia."""
        nombre = posixpath.basename(self.ruta)
        if not _DOMINIO_RE.match(self.s.dominio) or not _CARPETA_RE.fullmatch(nombre):
            raise WieError(f"no puedo formar la carpeta de root de la copia {self.ruta}.")
        return f"{_ALMACEN}/{self.s.dominio}/{nombre}"

    def _medir(
        self, script: str, *, carpeta: str, root: bool = False, accion: str = "medir el espacio"
    ) -> tuple[int, int]:
        """(KB que pide `script`, KB libres). Sin `script` solo mide lo libre."""
        salida = _ejecutar(self.s, _variables(B=carpeta) + script + _LIBRE, accion, root=root)
        datos = _parse_claves(salida)
        necesita = datos.get("necesita_kb", "" if script else "0")
        libre = datos.get("libre_kb", "")
        if not necesita.isdigit() or not libre.isdigit():
            raise WieError("no pude medir el espacio en el servidor: no hago la copia sin saberlo.")
        return int(necesita), int(libre)

    @staticmethod
    def _exigir_espacio(necesita: int, libre: int) -> None:
        if libre * 2 < necesita * 3:  # 1,5 veces
            raise WieError(
                f"no hay espacio suficiente para la copia: hacen falta "
                f"{_humano(necesita * 1536)} libres y quedan {_humano(libre * 1024)}."
            )

    def _nueva_carpeta(self, destino: str, script: str = "", *, root: bool = False) -> str:
        """Crea `destino`, o con sufijo si ya existe, y devuelve cuál ha sido."""
        salida = _ejecutar(
            self.s,
            "set -e\n" + ("umask 077\n" if root else "") + _variables(D=destino)
            + 'mkdir -p "$(dirname "$D")"\n' + _CREAR + script + "printf 'WIE\\tn\\t%s\\n' \"$N\"\n",
            "crear la carpeta de la copia",
            root=root,
        )
        n = _parse_claves(salida).get("n", "")
        if not n.isdigit():
            raise WieError("no pude crear la carpeta de la copia en el servidor.")
        return destino if n == "1" else f"{destino}-{n}"

    def _abrir_carpeta(self) -> None:
        if self.ruta is None:
            self.ruta = self._nueva_carpeta(
                f"{self._donde()}/{self.fecha}", 'chmod 700 "$(dirname "$C")" "$C"\n'
            )

    def _abrir_almacen(self) -> str:
        """Crea, como root y solo para root, la carpeta de root de esta copia."""
        self._abrir_carpeta()
        almacen = self._almacen()
        if self._de_root is None and self._listada:
            self._de_root = self._entradas_de_root()
        if self._de_root is None:
            dominio = posixpath.dirname(almacen)
            _ejecutar(
                self.s,
                "set -e\n" + _variables(U=str(_UID_ROOT), B=_ALMACEN, D=dominio, A=almacen) + _SEGURO
                + 'mkdir -p "$(dirname "$B")"\numask 077\nmkdir -p "$D"\n'
                + '{ seguro -d "$B" && seguro -d "$D"; } '
                + '|| { echo "wie: $D no es solo de root" >&2; exit 3; }\n'
                + 'mkdir "$A"\n',  # si ya existe es de otra copia: no se reutiliza
                "crear la carpeta de root de la copia",
                root=True,
            )
            self._de_root = []
        return almacen

    def _reservar(self, sufijo: str = "") -> str:
        """Crea la carpeta si falta y da el nombre de la siguiente copia."""
        self._abrir_carpeta()
        # El número no se reutiliza aunque el intento falle: puede haber algo dentro.
        self._numero = max([self._numero, *self._numeros_usados()]) + 1
        return f"{self._numero}{sufijo}"

    def _numeros_usados(self) -> list[int]:
        nombres = [e.get("copia") for e in self.elementos]
        if self._listada:  # un intento fallido deja su fichero sin apuntar
            salida = _ejecutar(self.s, _variables(B=self.ruta) + 'ls -1 "$B"\n', "mirar la copia")
            nombres += salida.split("\n")
        usados = [int(m[1]) for n in nombres if isinstance(n, str) and (m := _NUMERO_RE.match(n))]
        de_root = [*self.elementos, *(self._de_root or [])]
        return usados + [e["id"] for e in de_root if _numero_valido(e.get("id"))]

    def _copiar(self, script: str, que: str, *, root: bool = False) -> str:
        try:
            return _ejecutar(self.s, script, f"copiar {que}", root=root)
        except WieError as exc:
            raise WieError(f"{exc} La copia queda sin terminar en {self.ruta}.") from exc

    def _escribir(self, carpeta: str, datos: dict, *, root: bool = False) -> None:
        """Sustituye de una vez el `manifiesto.json` de `carpeta`."""
        texto = json.dumps(datos).encode()  # solo ASCII
        _ejecutar(
            self.s,
            "set -e\n" + ("umask 077\n" if root else "") + _variables(B=carpeta)
            + 'cat > "$B/manifiesto.json.tmp"\n'
            # Si la conexión se corta, `cat` acaba bien con medio manifiesto.
            + f'[ "$(wc -c < "$B/manifiesto.json.tmp")" -eq {len(texto)} ]\n'
            + 'mv "$B/manifiesto.json.tmp" "$B/manifiesto.json"\n',
            f"apuntar la copia en {carpeta}",
            root=root,
            entrada=texto,
        )

    def _escribir_manifiesto(self) -> None:
        self._escribir(
            self.ruta,
            {
                "version": 1,
                "comando": self.comando,
                "sitio": self.s.dominio,
                "fecha": self.fecha,
                "raiz": self.raiz,
                "estado": self.estado,
                "elementos": self.elementos,
            },
        )

    def _escribir_en_root(self, elementos: list[dict]) -> None:
        self._escribir(
            self._almacen(),
            {
                "version": 1,
                "sitio": self.s.dominio,
                "copia": self.ruta,
                "raiz": self.raiz,
                "elementos": elementos,
            },
            root=True,
        )
        self._de_root = elementos

    def _apuntar(self, elemento: dict) -> dict:
        self.elementos.append(elemento)
        try:
            self._escribir_manifiesto()
        except WieError:
            self.elementos.pop()
            raise
        return elemento

    def terminar(self) -> None:
        if not self.elementos:
            return
        self.estado = "hecha"
        self._escribir_manifiesto()

    # --- Guardar ------------------------------------------------------------

    def carpeta(self, ruta: str) -> dict:
        """Guarda una carpeta (o un fichero) de la raíz del sitio."""
        _exigir_ruta(ruta)
        medida = _variables(P=ruta) + r"""[ -e "$R/$P" ] || [ -L "$R/$P" ] || { echo "wie: no existe $P" >&2; exit 3; }
[ ! -L "$R/$P" ] || { echo "wie: $P es un enlace simbólico y no puedo copiar lo que hay dentro" >&2; exit 3; }
printf 'WIE\tnecesita_kb\t%s\n' "$(du -sk "$R/$P" | cut -f1)"
"""
        self._exigir_espacio(*self._medir(medida, carpeta=self._donde()))
        copia = self._reservar(".tar.gz")
        self._copiar(
            "set -e\n" + _variables(B=self.ruta, P=ruta, K=copia)
            + 'tar -C "$R" -czf "$B/$K" -- "$P"\n'
            + 'tar -tzf "$B/$K" >/dev/null\n',  # de ella depende poder cambiar la carpeta
            f"«{ruta}»",
        )
        return self._apuntar({"tipo": "carpeta", "ruta": ruta, "copia": copia})

    def _tamanos(self) -> dict[str, int]:
        """Bytes de datos de cada tabla de la base. Consulta fija: sin nombres dentro."""
        salida = _ejecutar(
            self.s,
            'wpx db query "SELECT table_name, data_length FROM information_schema.tables '
            f'WHERE table_schema = DATABASE()" --skip-column-names {_WP_RAPIDO}',
            "medir las tablas",
        )
        tamanos = {}
        for linea in salida.split("\n"):
            partes = linea.rstrip("\r").split("\t")
            if len(partes) == 2:  # las vistas dan NULL
                tamanos[partes[0]] = int(partes[1]) if partes[1].isdigit() else 0
        if not tamanos:
            raise WieError("no pude listar las tablas de la base de datos.")
        return tamanos

    def _tablas_del_sitio(self) -> list[str]:
        salida = _ejecutar(
            self.s,
            f"wpx db tables --all-tables-with-prefix --format=csv {_WP_RAPIDO}",
            "listar las tablas del sitio",
        )
        lineas = [l.strip() for l in salida.split("\n") if l.strip()]  # antes puede haber avisos
        tablas = lineas[-1].split(",") if lineas else []
        if not _tablas_validas(tablas):
            raise WieError("no pude saber cuáles son las tablas de este sitio.")
        return tablas

    @staticmethod
    def _volcar(carpeta: str, tablas: list[str], copia: str, fallo: str) -> str:
        """Script que vuelca `tablas` en `carpeta/copia` y comprueba que está entero."""
        return (
            "set -e\n" + _variables(B=carpeta, K=copia)
            # `sh` no tiene `pipefail`: el código de `db export` sale por el descriptor 3.
            + f"E=$( {{ {{ C=0; wpx db export - --tables={shlex.quote(','.join(tablas))} {_WP_RAPIDO} "
            + '|| C=$?; echo "$C" >&3; } | gzip -1 > "$B/$K"; } 3>&1 )\n'
            # Y la marca del final, en su línea: también puede ser texto dentro de una fila.
            + '{ [ "$E" = 0 ] && gzip -dc "$B/$K" | tail -n 1 | grep -q "^-- Dump completed"; } '
            + f'|| {{ echo "wie: {fallo}" >&2; exit 3; }}\n'
            + 'chmod 600 "$B/$K"\n'
        )

    def tablas(self, tablas: list[str] | None) -> dict:
        """Guarda esas tablas; con None, las que tienen el prefijo del sitio."""
        tablas = self._tablas_del_sitio() if tablas is None else list(tablas)
        if not _tablas_validas(tablas):
            raise WieError("lista de tablas no válida para una copia.")
        tamanos = self._tamanos()
        faltan = [t for t in tablas if t not in tamanos]
        if faltan:
            raise WieError(f"no existen estas tablas: {', '.join(faltan[:5])}.")
        necesita = sum(tamanos[t] for t in tablas) // 1024 + 1
        _, libre = self._medir("", carpeta=self._donde())
        self._exigir_espacio(necesita, libre)
        copia = self._reservar(".sql.gz")
        self._copiar(self._volcar(self.ruta, tablas, copia, "copia incompleta"), "las tablas")
        return self._apuntar({"tipo": "tablas", "tablas": tablas, "copia": copia})

    def fichero(self, ruta: str, root: bool = False) -> dict:
        """Guarda un fichero, o apunta que no existía.

        Sin `root` la ruta es relativa a la raíz del sitio; la única absoluta
        que se admite es la del wp-config.php. Con `root`, absoluta, y la copia
        va al almacén de root.
        """
        if root:
            return self._fichero_de_root(ruta)
        if not (ruta == self.s.remoto.cfg and _ruta_valida(ruta, root=True)):
            _exigir_ruta(ruta)
        variable = _variable_fichero(ruta)
        self._exigir_espacio(*self._medir(variable + _MEDIR_FICHERO, carpeta=self._donde()))
        copia = self._reservar()
        # El wp-config.php lleva claves: que la copia la lea solo su dueño. Sus
        # permisos se apuntan para devolvérselos si hay que volver a crearlo.
        privada = (
            'if [ "$F" = "$CFG" ]; then M=$(stat -Lc %a "$F" 2>/dev/null || stat -L -f %Lp "$F"); '
            f'chmod 600 "$B/{copia}"; fi; '
        )
        salida = self._copiar(
            "set -e\n" + _variables(B=self.ruta, M="") + variable
            + f'{{ [ ! -e "$B/{copia}" ] && [ ! -L "$B/{copia}" ]; }} || exit 3\n'
            + f'if [ -e "$F" ]; then cp -p "$F" "$B/{copia}"; {privada}E=si; else E=no; fi\n'
            + "printf 'WIE\\texistia\\t%s\\nWIE\\tmodo\\t%s\\n' \"$E\" \"$M\"\n",
            f"«{ruta}»",
        )
        datos = _parse_claves(salida)
        elemento = {
            "tipo": "fichero", "ruta": ruta, "copia": copia, "root": False,
            "existia": self._existia(datos, ruta),
        }
        if self._es_config(ruta) and elemento["existia"]:
            modo = datos.get("modo", "")
            if not re.fullmatch(r"[0-7]{1,4}", modo):
                raise WieError(f"no pude saber los permisos de «{ruta}»: no apunto la copia.")
            elemento["modo"] = format(int(modo, 8) & ~0o002, "03o")
        return self._apuntar(elemento)

    def _es_config(self, ruta: str) -> bool:
        completa = ruta if ruta.startswith("/") else f"{self.s.remoto.root}/{ruta}"
        return completa == self.s.remoto.cfg

    def _existia(self, datos: dict, ruta: str) -> bool:
        if datos.get("existia") not in ("si", "no"):
            raise WieError(f"no pude comprobar la copia de «{ruta}» en {self.ruta}.")
        return datos["existia"] == "si"

    def _fichero_de_root(self, ruta: str) -> dict:
        _exigir_ruta(ruta, root=True)
        variables = _variables(ESPERADA="") + _variable_fichero(ruta)
        # El espacio se mira donde va la copia: el almacén de root.
        medida = variables + _EN_SU_CARPETA + _MEDIR_FICHERO
        self._exigir_espacio(*self._medir(medida, carpeta=_ALMACEN, root=True))
        almacen = self._abrir_almacen()
        numero = int(self._reservar())
        salida = self._copiar(
            "set -e\n" + _variables(A=almacen) + variables + _NORMAL + _EN_SU_CARPETA
            + f'{{ [ ! -e "$A/{numero}" ] && [ ! -L "$A/{numero}" ]; }} || exit 3\n'
            + "E=no\n"
            + 'if [ -e "./$NOMBRE" ] || [ -L "./$NOMBRE" ]; then\n'
            + f'  cp -pP "./$NOMBRE" "$A/{numero}"\n  normal "$A/{numero}"\n  E=si\nfi\n'
            + "printf 'WIE\\texistia\\t%s\\nWIE\\treal\\t%s\\n' \"$E\" \"$REAL\"\n",
            f"«{ruta}»",
            root=True,
        )
        datos = _parse_claves(salida)
        existia = self._existia(datos, ruta)
        entrada = {"id": numero, "ruta": ruta, "real": datos.get("real", ""), "existia": existia}
        if not _entrada_de_root(entrada):
            raise WieError(f"no pude saber la ruta real de «{ruta}»: no la apunto.")
        antes = self._de_root
        # Son dos manifiestos y entre uno y otro puede cortarse: la entrada queda
        # pendiente hasta que el del sitio la menciona. Si apuntarla allí da error se
        # queda así: un fallo de SSH no dice que no se llegara a escribir.
        self._escribir_en_root([*antes, {**entrada, "pendiente": True}])
        elemento = self._apuntar({"tipo": "fichero", "root": True, "id": numero})
        self._escribir_en_root([*antes, entrada])
        return elemento

    def autoload(self, opcion: str, antes: str) -> dict:
        """Apunta el `autoload` que tenía una opción. No escribe nada más en disco."""
        elemento = {"tipo": "autoload", "opcion": opcion, "antes": antes}
        if not _elemento_valido(elemento, self.s.remoto.cfg):
            raise WieError(f"no sé guardar el autoload «{antes}» de la opción «{opcion}».")
        if self.ruta is None:
            _, libre = self._medir("", carpeta=self._donde())
            self._exigir_espacio(1, libre)
        self._abrir_carpeta()
        return self._apuntar(elemento)

    def mover(self, ruta: str) -> dict:
        """Saca un fichero de la web y lo guarda en la copia."""
        _exigir_ruta(ruta)
        variables = _variables(P=ruta) + 'F="$R/$P"\n'
        medida = variables + r"""[ -f "$F" ] || [ -L "$F" ] || { echo "wie: $P no es un fichero" >&2; exit 3; }
printf 'WIE\tnecesita_kb\t%s\n' "$(du -sk "$F" | cut -f1)"
"""
        self._exigir_espacio(*self._medir(medida, carpeta=self._donde()))
        copia = self._reservar()
        # Primero se apunta: si luego no se llega a mover, al volver atrás se salta.
        elemento = self._apuntar({"tipo": "movido", "ruta": ruta, "copia": copia})
        try:
            _ejecutar(
                self.s,
                "set -e\n" + _variables(B=self.ruta) + variables
                + f'for X in "$B/{copia}" "$B/{copia}.parcial"; do '
                + '{ [ ! -e "$X" ] && [ ! -L "$X" ]; } || exit 3; done\n'
                # Entre discos, mover es copiar y puede morir a medias: con su nombre
                # definitivo solo existe la copia entera, y el original sale al final.
                + f'cp -pP "$F" "$B/{copia}.parcial" || {{ rm -f "$B/{copia}.parcial"; exit 3; }}\n'
                # chmod sigue los enlaces: cambiaría los permisos de otro fichero.
                + f'[ -L "$B/{copia}.parcial" ] || chmod 600 "$B/{copia}.parcial" '
                + f'|| {{ rm -f "$B/{copia}.parcial"; exit 3; }}\n'
                + f'mv "$B/{copia}.parcial" "$B/{copia}"\n'
                + 'rm -f "$F"\n',
                f"apartar «{ruta}»",
            )
        except WieError as exc:
            raise WieError(
                f"{exc} Si «{ruta}» ya no está en su sitio, está en {self.ruta}/{copia}."
            ) from exc
        return elemento

    # --- Volver atrás -------------------------------------------------------

    def _no_cuadra(self) -> WieError:
        return WieError(
            f"la copia de root {self._almacen()} no cuadra con la copia {self.ruta}: no toco nada."
        )

    def _entradas_de_root(self) -> list[dict] | None:
        """Lo apuntado en el almacén de esta copia, comprobado; None si no tiene."""
        almacen = self._almacen()
        dominio = posixpath.dirname(almacen)
        no_es_de_fiar = (
            '{ echo "wie: la copia de root $A no es de root o la puede escribir otro" >&2; exit 3; }'
        )
        salida = _ejecutar(
            self.s,
            "set -e\n" + _variables(U=str(_UID_ROOT), B=_ALMACEN, D=dominio, A=almacen) + _SEGURO
            + '[ -e "$A" ] || [ -L "$A" ] || { printf \'WIE\\talmacen\\tno\\n\'; exit 0; }\n'
            + f'{{ seguro -d "$B" && seguro -d "$D" && seguro -d "$A"; }} || {no_es_de_fiar}\n'
            + '[ -e "$A/manifiesto.json" ] || [ -L "$A/manifiesto.json" ] '
            + '|| { printf \'WIE\\talmacen\\tsin_manifiesto\\n\'; exit 0; }\n'
            + f'seguro -f "$A/manifiesto.json" || {no_es_de_fiar}\n'
            + "printf 'WIE\\talmacen\\tsi\\nWIE\\tmanifiesto\\t%s\\n' "
            + "\"$(tr -d '\\t\\r\\n' < \"$A/manifiesto.json\")\"\n",
            "leer la copia de root (no toco nada de esta copia)",
            root=True,
        )
        datos = _parse_claves(salida)
        if datos.get("almacen") in ("no", "sin_manifiesto"):
            return None
        try:
            m = json.loads(datos["manifiesto"])
            entradas = m["elementos"]
            suyo = (1, self.s.dominio, self.ruta, self.raiz)
            if (m["version"], m["sitio"], m["copia"], m["raiz"]) != suyo:
                raise ValueError
            if not isinstance(entradas, list) or not all(map(_entrada_de_root, entradas)):
                raise ValueError
            if len({x["id"] for x in entradas}) != len(entradas):
                raise ValueError
        except (ValueError, KeyError, TypeError, RecursionError):
            raise self._no_cuadra() from None
        return entradas

    def _leer_almacen(self) -> list[dict]:
        """Los elementos en orden, con los de root completados desde su almacén.

        Del manifiesto del sitio solo se toma su número: ruta, `existia` y copia
        salen de lo que solo root puede escribir. Se mira aunque el sitio no
        mencione ninguno: si el almacén guarda alguno confirmado, el manifiesto no
        es el que era. Uno pendiente sin mencionar no cuenta: ese fichero no se
        llegó a cambiar.
        """
        pedidos = [e["id"] for e in self.elementos if _es_de_root(e)]
        if not pedidos and not self.s.root:
            return list(self.elementos)
        entradas = self._entradas_de_root()
        if entradas is None:
            if pedidos:
                raise WieError(f"la copia de root {self._almacen()} falta: no toco nada.")
            return list(self.elementos)
        por_id = {x["id"]: x for x in entradas}
        confirmados = {x["id"] for x in entradas if not x.get("pendiente")}
        if len(set(pedidos)) != len(pedidos) or not confirmados <= set(pedidos) <= set(por_id):
            raise self._no_cuadra()
        return [
            {**{k: por_id[e["id"]][k] for k in ("id", "ruta", "real", "existia")},
             "tipo": "fichero", "root": True}
            if _es_de_root(e) else e
            for e in self.elementos
        ]

    def _variables_de_root(self, e: dict) -> str:
        return (
            _variables(A=self._almacen(), K=str(e["id"]), ESPERADA=e["real"])
            + _variable_fichero(e["ruta"])
        )

    def _comprobar(self, e: dict, tamanos: dict[str, int]) -> int:
        """Sin tocar nada: la copia está entera. Devuelve los KB que hará falta escribir."""
        tipo = e["tipo"]
        if tipo == "autoload":
            return 0
        if tipo == "tablas":
            _ejecutar(
                self.s,
                "set -e\n" + _variables(B=self.ruta, K=e["copia"])
                + 'gzip -t "$B/$K"\n'
                + "gzip -dc \"$B/$K\" | tail -n 1 | grep -q '^-- Dump completed' "
                + '|| { echo "wie: la copia $K está incompleta" >&2; exit 3; }\n',
                f"comprobar la copia {e['copia']}",
            )
            return sum(tamanos.get(t, 0) for t in e["tablas"]) // 1024 + 1
        root = _es_de_root(e)
        variables = "" if root else _variables(K=e["copia"])
        if root:
            script = self._variables_de_root(e) + _EN_SU_CARPETA
            if e["existia"]:
                script += (
                    '{ [ ! -L "$A/$K" ] && [ -f "$A/$K" ]; } '
                    '|| { echo "wie: falta la copia $A/$K" >&2; exit 3; }\n'
                )
            script += _MEDIR_APARTADO
        elif tipo == "carpeta":
            script = variables + _variables(P=e["ruta"]) + _MEDIR_CARPETA
        elif tipo == "fichero":
            script = variables + _variable_fichero(e["ruta"])
            if e["existia"]:
                script += '[ -f "$B/$K" ] || { echo "wie: falta la copia $K" >&2; exit 3; }\n'
            script += _MEDIR_APARTADO
        else:  # movido
            script = variables + _variables(P=e["ruta"]) + r"""A=0
if [ -e "$B/$K" ] || [ -L "$B/$K" ]; then
  [ ! -e "$R/$P" ] || A=$(du -sk "$R/$P" | cut -f1)
else
  [ -e "$R/$P" ] || [ -L "$R/$P" ] || { echo "wie: falta la copia $K" >&2; exit 3; }
fi
printf 'WIE\tnecesita_kb\t%s\n' "$A"
"""
        necesita, _ = self._medir(
            script, carpeta=self._almacen() if root else self.ruta, root=root,
            accion=f"comprobar la copia de «{e['ruta']}»",
        )
        return necesita

    def _restaurar(self, e: dict, vueltas: dict, tamanos: dict[str, int]) -> None:
        tipo, vuelta = e["tipo"], vueltas[False]
        if tipo == "autoload":
            datos = base64.b64encode(json.dumps({e["opcion"]: e["antes"]}).encode()).decode()
            respuesta = self.s.php(_AUTOLOAD_PHP, datos)
            if not isinstance(respuesta, dict) or respuesta.get("fallos") != []:
                raise WieError("WordPress no pudo cambiar el autoload.")
            return
        if tipo == "tablas":
            self._restaurar_tablas(e, vuelta, tamanos)
            return
        if _es_de_root(e):
            self._restaurar_de_root(e, vueltas[True])
            return
        copia = e["copia"]
        variables = "set -e\n" + _variables(B=self.ruta, T=vuelta, K=copia, N=copia.split(".")[0])
        if tipo == "carpeta":
            _ejecutar(
                self.s,
                variables + _variables(P=e["ruta"])
                + 'tar -C "$T/nuevo" -xpzf "$B/$K"\n'
                + '[ -e "$T/nuevo/$P" ] || exit 3\n'
                + _APARTAR
                + 'mkdir -p "$(dirname "$R/$P")"\n'
                + 'mv "$T/nuevo/$P" "$R/$P" || '
                + '{ [ -z "$S" ] || [ -e "$R/$P" ] || mv "$S" "$R/$P"; exit 4; }\n',
                "restaurar la carpeta",
            )
        elif tipo == "movido":
            _ejecutar(
                self.s,
                variables + _variables(P=e["ruta"])
                # Sin la copia: ya se devolvió en un intento anterior.
                + '[ -e "$B/$K" ] || [ -L "$B/$K" ] || exit 0\n'
                + _APARTAR
                + 'mkdir -p "$(dirname "$R/$P")"\n'
                + f'mv "$B/{copia}" "$R/$P"\n'
                + '[ -L "$R/$P" ] || chmod 644 "$R/$P"\n',
                "devolver el fichero",
            )
        else:
            self._restaurar_fichero(e, variables + _variable_fichero(e["ruta"]))

    def _restaurar_fichero(self, e: dict, variables: str) -> None:
        """Como el dueño. `variables` define B, T, K y F."""
        script = (
            variables
            + 'S="$T/sustituido/$K"\n'
            + '{ [ ! -e "$S" ] && [ ! -L "$S" ]; } || exit 3\n'
            + "H=no\n"
            # Un enlace roto se aparta entero: escribir en él crearía su destino.
            + 'if [ -L "$F" ] && [ ! -e "$F" ]; then mv "$F" "$S"; H=enlace; fi\n'
        )
        if self._es_config(e["ruta"]):
            # Se rellena sin cambiar sus permisos: la copia está en 600.
            permisos = f' && chmod {e["modo"]} "$F"' if "modo" in e else ""
            script += (
                'if [ -e "$F" ]; then cp -p "$F" "$S"; chmod 600 "$S"; H=si; fi\n'
                'poner() { if [ -e "$F" ]; then cat "$1" > "$F"; '
                f'else cp -p "$1" "$F"{permisos}; fi; }}\n'
            )
        else:
            script += (
                'if [ -e "$F" ]; then cp -p "$F" "$S"; H=si; fi\n'
                'poner() { cp -p "$1" "$F"; }\n'
            )
        script += (
            'reponer() { if [ "$H" = si ]; then poner "$S"; return; fi; rm -f "$F"; '
            '[ "$H" != enlace ] || mv "$S" "$F"; }\n'
        )
        if e["existia"]:
            script += (
                'mkdir -p "$(dirname "$F")"\n'
                f'poner "$B/{e["copia"]}" || {{ reponer; exit 4; }}\n'
            )
        else:
            script += 'if [ -e "$F" ]; then rm "$F"; fi\n'
        _ejecutar(self.s, script, "restaurar el fichero")

    def _restaurar_de_root(self, e: dict, vuelta: str) -> None:
        """Como root, sin que un cambio en la carpeta del destino desvíe la escritura."""
        script = (
            "set -e\n" + _variables(T=vuelta, U=str(_UID_ROOT)) + self._variables_de_root(e)
            + _SEGURO + _NORMAL + _EN_SU_CARPETA + _EN_PRIVADO
            + 'S="$T/sustituido/$K"\n'
            + '{ [ ! -e "$S" ] && [ ! -L "$S" ]; } || exit 3\n'
            + "H=no\n"
            + 'if [ -e "../$NOMBRE" ] || [ -L "../$NOMBRE" ]; then\n'
            + '  cp -pP "../$NOMBRE" "$S"\n  normal "$S"\n  H=si\nfi\n'
            + 'reponer() { if [ "$H" = si ]; then poner "$S"; else rm -f "../$NOMBRE"; fi; }\n'
        )
        if e["existia"]:
            script += (
                'poner "$A/$K" || { echo "wie: no pude escribir $F: sigue como estaba" >&2; exit 4; }\n'
            )
        else:
            script += 'if [ "$H" = si ]; then rm -f "../$NOMBRE"; fi\n'
        if "nginx" in e["ruta"].split("/")[:-1]:
            script += (
                "if ! nginx -t; then\n  reponer\n"
                '  echo "wie: nginx -t falla con la configuración restaurada; he repuesto la que había" >&2\n'
                "  exit 4\nfi\n"
                # La configuración es válida: si no recarga (nginx parado), se queda.
                "systemctl reload nginx || printf 'WIE\\trecargar\\tsi\\n'\n"
            )
        salida = _ejecutar(self.s, script, "restaurar el fichero", root=True)
        if _parse_claves(salida).get("recargar") == "si":
            aviso = (
                f"Aviso: he repuesto {finding.limpio(e['ruta'])}, pero no pude recargar nginx "
                "(¿está parado?). Falta recargar nginx: `systemctl reload nginx`, o arráncalo."
            )
            self.avisos.append(aviso)
            _aviso_echo(aviso, err=True)

    def _restaurar_tablas(self, e: dict, vuelta: str, tamanos: dict[str, int]) -> None:
        actuales = [t for t in e["tablas"] if t in tamanos]  # las que falten no se pueden volcar
        if actuales:
            _ejecutar(
                self.s,
                self._volcar(vuelta, actuales, e["copia"], "no pude guardar las tablas actuales"),
                "guardar las tablas actuales",
            )
        self.tablas_tocadas = True
        try:
            _ejecutar(
                self.s,
                "set -e\n" + _variables(B=self.ruta, K=e["copia"])
                + 'gzip -t "$B/$K"\n'
                + f'gzip -dc "$B/$K" | wpx db import - {_WP_RAPIDO}\n',
                "importar las tablas",
            )
        except KeyboardInterrupt:
            # La importación sigue allí: lo que se vacíe ahora puede volver a llenarse.
            raise WieError(
                f"{_INTERRUMPIDO} Cuando termine, vacía la caché del sitio: hasta entonces puede "
                "seguir enseñando datos de antes."
            ) from None

    def _exigir_validos(self) -> None:
        if not all(_elemento_valido(e, self.s.remoto.cfg) for e in self.elementos):
            raise WieError(
                f"el manifiesto de {self.ruta} tiene datos que no son válidos: no toco nada."
            )

    def contenido(self) -> list[dict]:
        """Lo que guarda, con lo de root leído de su almacén. No escribe nada."""
        self._exigir_misma_web()
        self._exigir_validos()
        return self._leer_almacen()

    def _nueva_vuelta(self, fecha: str) -> str:
        """Donde el dueño saca la copia y aparta lo que hay."""
        return self._nueva_carpeta(
            f"{self.ruta}/vuelta-{fecha}", 'mkdir "$C/nuevo" "$C/sustituido"\n'
        )

    def exigir_reponible(self, elemento: dict) -> None:
        """Antes de cambiar una carpeta ya copiada: que luego quepa reponerla.

        Se pide el doble de lo que ocupará, porque la versión nueva también ocupa.
        """
        necesita = self._comprobar(elemento, {})
        _, libre = self._medir("", carpeta=self.ruta)
        self._exigir_espacio(2 * necesita, libre)

    def restaurar_uno(self, elemento: dict) -> str:
        """Repone solo esa carpeta de la copia, que no se marca `deshecha`.

        Lo que había no se borra: queda apartado en la carpeta que devuelve.
        """
        self._exigir_misma_web()
        suyo = elemento in self.elementos and elemento.get("tipo") == "carpeta"
        if not suyo or not _elemento_valido(elemento, self.s.remoto.cfg):
            raise WieError(f"la copia {self.ruta} no tiene esa carpeta: no toco nada.")
        necesita = self._comprobar(elemento, {})
        _, libre = self._medir("", carpeta=self.ruta)
        self._exigir_espacio(necesita, libre)
        vuelta = self._nueva_vuelta(_ahora())
        self._restaurar(elemento, {False: vuelta}, {})
        return vuelta

    def restaurar(self) -> str | None:
        """Vuelve atrás del último elemento al primero y marca la copia `deshecha`.

        Devuelve la carpeta donde queda lo que había (lo de root, en su almacén),
        o None si no había nada que deshacer. Si algo falla, para ahí; se puede
        repetir.
        """
        if not self.elementos and self.ruta is None:
            return None
        self._exigir_misma_web()
        self._exigir_validos()
        self.avisos, self.tablas_tocadas = [], False
        elementos = self._leer_almacen()  # antes que nada: si no cuadra, no se sigue
        if not elementos:
            return None
        tamanos = self._tamanos() if any(e["tipo"] == "tablas" for e in elementos) else {}
        # Lo de root y lo demás pueden estar en discos distintos.
        necesita = {False: 0, True: 0}
        for e in elementos:
            necesita[_es_de_root(e)] += self._comprobar(e, tamanos)
        con_root = any(map(_es_de_root, elementos))
        carpetas = {False: self.ruta}
        if con_root:
            carpetas[True] = self._almacen()
        for root, carpeta in carpetas.items():
            _, libre = self._medir("", carpeta=carpeta, root=root)
            self._exigir_espacio(necesita[root], libre)
        fecha = _ahora()
        vueltas = {False: self._nueva_vuelta(fecha)}
        if con_root:
            vueltas[True] = self._nueva_carpeta(
                f"{carpetas[True]}/vuelta-{fecha}", 'mkdir "$C/sustituido"\n', root=True
            )
        apartado = vueltas[False] + (f" (lo de root, en {vueltas[True]})" if con_root else "")
        self.apartado = apartado
        for e in reversed(elementos):
            try:
                self._restaurar(e, vueltas, tamanos)
            except (WieError, KeyboardInterrupt) as exc:
                motivo = _INTERRUMPIDO if isinstance(exc, KeyboardInterrupt) else exc
                raise WieError(
                    f"no pude deshacer {_nombre(e)}: {motivo} He parado ahí. Lo que había sigue en "
                    f"su sitio o apartado en {apartado}; la copia, en {self.ruta}."
                ) from exc
        self.estado = "deshecha"
        try:
            self._escribir_manifiesto()
        except (WieError, KeyboardInterrupt) as exc:
            motivo = _INTERRUMPIDO if isinstance(exc, KeyboardInterrupt) else exc
            raise WieError(
                f"he vuelto atrás, pero no pude marcar la copia como deshecha: {motivo} Lo que "
                f"había está en {apartado}."
            ) from exc
        return vueltas[False]


# --- El comando `wie undo` ----------------------------------------------------

_CAMPOS_JSON = ("tipo", "ruta", "tablas", "opcion", "antes", "existia", "root")

_CACHE_SIN_VACIAR = "No pude vaciar la caché de objetos."


def _session():
    """`wie.session`, al usarlo: importa `salva`, que puede estar a medio cargar arriba."""
    from wie import session

    return session


def _cuando(fecha: str, formato: str = "%d-%m-%Y %H:%M") -> str:
    try:
        return datetime.strptime(fecha, "%Y%m%d-%H%M%S").strftime(formato)
    except ValueError:  # el manifiesto es un dato
        return finding.limpio(fecha)


def _leer_contenido(copia: Copia) -> tuple[list[dict], str]:
    """(elementos, "") o ([], por qué no se puede leer)."""
    try:
        return copia.contenido(), ""
    except WieError as exc:
        return [], finding.limpio(str(exc))


def _reposicion(e: dict) -> str:
    """Qué pasará con un elemento, para el resumen previo a la pregunta."""
    if e["tipo"] == "tablas":  # todas: ninguna se omite
        return "las tablas " + ", ".join(finding.limpio(t) for t in e["tablas"])
    nombre = finding.limpio(_nombre(e))
    if e["tipo"] == "autoload":
        return f"{nombre}: vuelve a «{e['antes']}»"
    if e["tipo"] == "fichero" and not e["existia"]:
        return f"{nombre}: no existía, así que se quita"
    return nombre


def _para_json(elemento: dict) -> dict:
    def limpiar(valor):
        if isinstance(valor, list):
            return [finding.limpio(v) for v in valor]
        return finding.limpio(valor) if isinstance(valor, str) else valor

    return {k: limpiar(elemento[k]) for k in _CAMPOS_JSON if k in elemento}


def _en_json(s: Sitio, copias: list[Copia]) -> None:
    datos = []
    for numero, copia in enumerate(copias, 1):
        elementos, error = _leer_contenido(copia)
        datos.append({
            "numero": numero,
            "fecha": finding.limpio(copia.fecha),
            "comando": finding.limpio(copia.comando),
            "estado": finding.limpio(copia.estado),
            "carpeta": finding.limpio(copia.ruta),
            "bytes": copia.bytes,
            "elementos": [_para_json(e) for e in elementos],
            "error": error or None,
        })
    _session().emitir("undo", sitio=s.dominio, copias=datos)


def _tabla(copias: list[Copia], contenidos: list[tuple[list[dict], str]]) -> None:
    tabla = Table(title="Copias, de la más nueva a la más vieja")
    for columna in ("Nº", "Fecha", "Comando", "Qué guarda", "Tamaño", "Estado"):
        tabla.add_column(columna, overflow="fold")
    for numero, (copia, (elementos, error)) in enumerate(zip(copias, contenidos), 1):
        guarda = f"no se puede leer: {error}" if error else "\n".join(
            finding.limpio(_nombre(e)) for e in elementos
        )
        # `Text`: los corchetes que vengan del servidor no son formato.
        tabla.add_row(*map(Text, (
            str(numero), _cuando(copia.fecha), finding.limpio(copia.comando), guarda,
            _humano(copia.bytes), finding.limpio(copia.estado),
        )))
    console.print(tabla)


def _elegir(total: int) -> int:
    """El índice de la copia elegida. Sin respuesta, sale con código 2."""
    while True:
        try:
            respuesta = _preguntar(
                "Número de la copia (vacío para salir)", default="", show_default=False
            ).strip()
        except typer.Abort:
            respuesta = ""
        if not respuesta:
            _aviso_echo("Cancelado: no se ha cambiado nada.")
            raise typer.Exit(code=2)
        if respuesta.isdecimal() and 1 <= int(respuesta) <= total:
            return int(respuesta) - 1
        _error_echo(f"Error: escribe un número del 1 al {total}.")


def _confirmar(pregunta: str) -> None:
    if not _si(pregunta):
        _aviso_echo("Cancelado: no se ha cambiado nada.")
        raise typer.Exit(code=2)


def _borrar_copia(s: Sitio, copia: Copia, elementos: list[dict], error: str) -> None:
    _texto_echo(
        f"Se borrará entera la copia del {_cuando(copia.fecha)} de "
        f"`wie {finding.limpio(copia.comando)}`, de {s.dominio}:"
    )
    _texto_echo(f"  {finding.limpio(copia.ruta)}, también lo apartado al volver atrás")
    if any(map(_es_de_root, copia.elementos)):
        _texto_echo(f"  y su parte de root, {copia._almacen()}")
    for e in elementos:
        _secundario_echo(f"  guarda: {_reposicion(e)}")
    if error:
        _aviso_echo(f"No puedo leer lo que guarda: {error}")
    _aviso_echo("Esto no se puede deshacer.")
    _confirmar("¿Borrar la copia? [s/n]")
    try:
        copia.borrar()
    except KeyboardInterrupt:
        _error_echo(f"Puede que la copia haya quedado a medio borrar: {_INTERRUMPIDO}")
        raise typer.Exit(code=1) from None
    _session().anotar(s, "undo", f"borrada la copia {posixpath.basename(copia.ruta)}")
    _exito_echo("Copia borrada.")


def _resumir(s: Sitio, copia: Copia, elementos: list[dict]) -> None:
    """Todo lo que va a pasar, antes de preguntar."""
    ruta = finding.limpio(copia.ruta)
    _texto_echo(f"Sitio: {s.dominio}, en {finding.limpio(s.remoto.root)}")
    _texto_echo(
        f"Copia del {_cuando(copia.fecha)}, hecha por `wie {finding.limpio(copia.comando)}`. "
        "Se va a reponer:"
    )
    for e in elementos:
        _texto_echo(f"  - {_reposicion(e)}")
    apartado = f"{ruta}/vuelta-…"
    if any(map(_es_de_root, elementos)):
        apartado += f" (lo de root, en {copia._almacen()}/vuelta-…)"
    _secundario_echo(f"Lo que hay ahora no se borra: se aparta en {apartado}.")
    if any(_es_de_root(e) and "nginx" in e["ruta"].split("/")[:-1] for e in elementos):
        _secundario_echo("Se recargará nginx.")
    if copia.comando == "cache redis-enable":
        # Desde el panel, con el plugin cargado, desactivarlo hace `flushdb`.
        _aviso_echo(
            "`wie undo` no desactiva el plugin redis-cache: puede seguir activo. Para "
            "quitarlo, `wie cache redis-disable`, no desde el panel de WordPress: vaciaría el "
            "Redis de todos los sitios."
        )
    if copia.estado != "hecha":
        _aviso_echo(
            "Aviso: el comando que creó esta copia no terminó: puede que guarde solo una parte "
            "de lo que iba a cambiar."
        )
    if any(e["tipo"] == "tablas" for e in elementos):
        _aviso_echo(
            "Se perderá lo que se haya escrito en esas tablas desde el "
            f"{_cuando(copia.fecha, '%d-%m a las %H:%M')}: pedidos, comentarios y ajustes. Queda "
            f"guardado en `{ruta}/vuelta-…`, pero `wie` no lo repone solo."
        )
        _secundario_echo(
            "Si el sitio usa Redis Object Cache sin prefijo propio, se añadirá "
            f"WP_REDIS_PREFIX «{s.dominio}:» a wp-config.php."
        )


def _comprobar_web(s: Sitio, antes: snapshot.Foto | None) -> bool:
    """Compara con la foto de antes y mira la portada. True si hay algo que atender.

    Sin foto de antes, o si en ella la portada no se veía, se toma otra de cero,
    que sigue las redirecciones para encontrar dónde se ve ahora.
    """
    peor, despues = [], None
    try:
        if antes is not None:
            despues = snapshot.tomar(s, [p.url for p in antes.paginas])
            peor = snapshot.comparar(antes, despues)
            for frase in peor:
                _aviso_echo(f"Ha empeorado: {frase}")
        # Sin páginas en la de antes no hay `curl`: mirar otra vez no diría nada.
        if antes is None or (antes.paginas and not antes.portada):
            _texto_echo("Miro cómo responde la web ahora; puede tardar unos minutos...")
            ahora = snapshot.tomar(s)
            mal = snapshot.mal_sin_antes(ahora)
        else:
            ahora, mal = despues, snapshot.mal_portada(antes, despues)
    except WieError as exc:
        _aviso_echo(f"No pude comprobar la web después ({finding.limpio(str(exc))}): mírala a mano.")
        return True
    carga = ahora.carga or (despues.carga if despues is not None else "")
    ya_dicho = antes is not None and not antes.carga and despues.carga  # lo dice `comparar`
    if carga and not ya_dicho:
        sigue = "sigue sin cargar" if antes is not None and antes.carga else "no carga"
        _aviso_echo(f"WordPress {sigue}: {finding.limpio(carga)}")
    if mal:
        _aviso_echo(f"La web no se ve bien: {mal}.")
    if peor or mal or carga:
        return True
    if antes is None:
        _aviso_echo("La web responde, pero sin la foto de antes no sé si algo ha empeorado.")
        return True
    _exito_echo("La web no ha empeorado.")
    return False


def _vaciar_cache(s: Sitio, *, tablas: bool) -> bool:
    """Vacía las cachés de este sitio y dice cómo ha ido. True si hay algo que atender.

    Con `tablas`, importadas por debajo de WordPress, se pone el prefijo de Redis si falta.
    """
    from wie import cache  # al usarlo: `cli` carga `cache` y `undo`, y se importan entre sí

    resultado = cache.vaciar(s, poner_prefijo=tablas)
    hecho, avisos = resultado["hecho"], resultado["avisos"]
    if hecho:
        _exito_echo(f"Cachés vaciadas: {', '.join(hecho)}")
    if cache._PREFIJO_NUEVO in hecho:
        _texto_echo(f"Redis: añadido el prefijo {s.dominio}:")
    for aviso in avisos:
        _aviso_echo(aviso)
    return bool(avisos)


def _restaurar_copia(s: Sitio, copia: Copia, elementos: list[dict]) -> None:
    """Resumen, pregunta, foto, vuelta atrás, caché y comprobación."""
    _resumir(s, copia, elementos)
    _confirmar("¿Restaurar esta copia? [s/n]")
    antes = None
    # Que la foto falle o la web esté caída no impide deshacer: suele ser el motivo.
    try:
        antes = snapshot.tomar(s)
    except WieError as exc:
        _aviso_echo(f"Aviso: no pude fotografiar la web antes ({finding.limpio(str(exc))}). Sigo.")
    except KeyboardInterrupt:
        _aviso_echo(
            "Has interrumpido la foto de la web: la salto y sigo con la restauración que has "
            "confirmado. Otro Ctrl+C antes de que empiece la cancela."
        )
    if antes is not None and antes.carga:
        _aviso_echo(
            f"Aviso: WordPress ya no cargaba antes de deshacer: {finding.limpio(antes.carga)}"
        )
    _texto_echo("Restaurando...")
    try:
        copia.restaurar()
    except WieError:
        if copia.tablas_tocadas:  # WordPress seguiría sirviendo lo de antes de importar
            try:
                _vaciar_cache(s, tablas=True)
            except KeyboardInterrupt:
                _aviso_echo(_CACHE_SIN_VACIAR)
        raise
    apartado = finding.limpio(copia.apartado)
    _exito_echo(f"Restaurada. Lo que había quedó apartado en {apartado}.")
    atender = bool(copia.avisos)
    try:
        _session().anotar(
            s, "undo",
            f"restaurada la copia {posixpath.basename(copia.ruta)} ({len(elementos)} elementos)",
        )
        tablas = any(e["tipo"] == "tablas" for e in elementos)
        atender = _vaciar_cache(s, tablas=tablas) or atender
        atender = _comprobar_web(s, antes) or atender
    except KeyboardInterrupt:
        _error_echo(
            "Interrumpido: la copia ya está restaurada, pero no he terminado de vaciar la caché "
            f"ni de comprobar la web. Lo que había está en {apartado}."
        )
        raise typer.Exit(code=1) from None
    if atender:
        _aviso_echo(f"Revisa la web. Lo que había antes de deshacer está en {apartado}.")
        raise typer.Exit(code=2)


# Los argumentos repiten los de `wie backup`: no se importan de `salva`, que puede
# estar a medio cargar cuando se lee este módulo.
@app.command("undo")
def deshacer_command(
    servidor: str = typer.Argument(None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config."),
    sitio: str = typer.Argument(None, help="Dominio del sitio; si falta, se pregunta."),
    identity: Path = typer.Option(None, "-i", "--identity", help="Clave privada SSH."),
    port: int = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535),
    borrar: bool = typer.Option(
        False, "--delete", help="Borra la copia elegida en vez de restaurarla. No se puede deshacer."
    ),
    as_json: bool = typer.Option(False, "--json", help="Salida JSON; solo lista, no cambia nada."),
) -> None:
    """Vuelve atrás un cambio de wie: elige una copia y la restaura, o la borra."""
    if as_json and borrar:
        _session().emitir("undo", error="--delete no se puede usar con --json: --json nunca escribe.")
        raise typer.Exit(code=1)
    with _session().abrir_sitio(
        servidor, sitio, identity, port, comando="undo", as_json=as_json, escribe=not as_json
    ) as s:
        try:
            copias = Copia.listar(s)
            if as_json:
                _en_json(s, copias)
                raise typer.Exit(code=0 if copias else 2)
            if not copias:
                _aviso_echo(
                    f"No hay copias de {s.dominio}: wie guarda una antes de cada cambio. Las de "
                    "`wie import` no tienen manifiesto y `wie undo` no las usa."
                )
                raise typer.Exit(code=2)
            contenidos = [_leer_contenido(c) for c in copias]
            _tabla(copias, contenidos)
            elegida = _elegir(len(copias))
            copia, (elementos, error) = copias[elegida], contenidos[elegida]
            if borrar:
                _borrar_copia(s, copia, elementos, error)
                return
            if error:
                raise WieError(f"no puedo leer esta copia, así que no la restauro: {error}")
            if copia.estado == "deshecha":
                donde = f"{finding.limpio(copia.ruta)}/vuelta-*"
                if any(map(_es_de_root, elementos)):
                    donde += f" (lo de root, en {copia._almacen()}/vuelta-*)"
                _aviso_echo(f"Esa copia ya se restauró. Lo que había entonces quedó en {donde}.")
                raise typer.Exit(code=2)
            if not elementos:
                _aviso_echo("Esa copia no guarda nada que reponer.")
                raise typer.Exit(code=2)
            _restaurar_copia(s, copia, elementos)
        except KeyboardInterrupt:  # antes de borrar o de restaurar
            hecho = "borrado" if borrar else "restaurado"
            _aviso_echo(f"Interrumpido: no se ha {hecho} nada.", err=as_json)
            raise typer.Exit(code=2) from None
