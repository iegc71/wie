"""Foto de la web antes y después de un cambio, para saber si ha empeorado.

Las páginas se piden desde el propio servidor. Las URL salen del sitio, que
puede estar hackeado: solo se piden las de su `home`, por http o https.
"""

from __future__ import annotations

import secrets
import shlex
import subprocess
from dataclasses import dataclass, replace
from types import SimpleNamespace
from typing import TYPE_CHECKING
from urllib.parse import SplitResult, urlsplit, urlunsplit

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
from wie.cli import _aviso_echo, _secundario_echo
from wie import finding  # el módulo: puede estar aún a medio importar
from wie.importar import _detalle
from wie.importar import _ImportarError as WieError  # una sola clase de error

if TYPE_CHECKING:
    from wie.session import Sitio

_PUERTOS = {"http": 80, "https": 443}
# Ninguna orden de la foto espera para siempre: un plugin en bucle no contesta nunca.
_LIMITE_WP = 60  # segundos por orden de WP-CLI
_MAX_TIME = 30  # el `--max-time` de curl; cada página admite dos intentos
_TOPE_FOTO = 300  # todas las páginas juntas, como mucho
_MARGEN = 15  # lo que se espera aquí de más, para que corte antes el servidor
_AGOTADO = (124, 137)  # códigos de `timeout`: con TERM y con KILL
_MUERTO = 137  # también el de un proceso que el servidor mata por falta de memoria
_VACIA = 100  # bytes: ninguna portada de verdad es tan corta
# `curl` trataría `[]` y `{}` como patrones y pediría muchas URL de una.
_PROHIBIDOS = frozenset(" \\[]{}")

# Las URL entran por stdin, una por línea. No sigue redirecciones: apunta adónde
# llevan (D) y si hubo que buscar el sitio por DNS (V), que puede ser otro servidor.
_FOTO_SCRIPT = r"""
command -v curl >/dev/null 2>&1 || { printf 'WIE\tcurl\tno\n'; exit 0; }
while IFS= read -r U; do
  [ -n "$U" ] || continue
  H=${U#*://}; H=${H%%/*}; PU=443; case $U in http://*) PU=80;; esac
  case $H in *:*) PU=${H##*:}; H=${H%%:*};; esac
  V=local
  O=$(curl -ksS --max-time 30 --resolve "$H:$PU:127.0.0.1" -A 'Mozilla/5.0 (wie)' -w '\n%{redirect_url}\n%{http_code}' -- "$U" 2>/dev/null </dev/null)
  C=$(printf %s "$O" | tail -n 1)
  if [ "$C" = 000 ]; then
    V=dns
    O=$(curl -ksS --max-time 30 -A 'Mozilla/5.0 (wie)' -w '\n%{redirect_url}\n%{http_code}' -- "$U" 2>/dev/null </dev/null)
    C=$(printf %s "$O" | tail -n 1)
  fi
  D=$(printf %s "$O" | tail -n 2 | head -n 1 | LC_ALL=C tr '\t' ' ')
  N=$(printf %s "$O" | wc -c | tr -d ' ')
  F=$(printf %s "$O" | LC_ALL=C grep -aoE -m1 'Error establishing a database connection|Error al establecer una conexi|There has been a critical error|Ha habido un error cr|Fatal error|Parse error|Briefly unavailable|Brevemente no disponible' | head -n 1)
  I=no; printf %s "$O" | LC_ALL=C grep -aqiE '<meta[^>]+name=.robots.[^>]+noindex' && I=yes
  printf 'WIE\turl\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "${C:-000}" "$N" "$I" "$F" "$V" "$D" "$U"
done
"""

_WOOCOMMERCE_PHP = r"""<?php
$urls = [];
if (function_exists('wc_get_page_permalink')) {
    foreach (['cart', 'checkout'] as $pagina) { $urls[] = wc_get_page_permalink($pagina); }
}
echo 'WIE_JSON ' . wp_json_encode($urls) . "\n";
"""


@dataclass
class Pagina:
    url: str  # sin el parámetro de azar
    codigo: str  # «000»: sin respuesta
    bytes: int
    noindex: bool
    error: str  # texto de error visto en la página
    via: str = ""  # «local»: contestó este servidor; «dns»: solo al buscarlo por DNS


@dataclass
class Foto:
    paginas: list[Pagina]
    carga: str  # '' o el motivo del fallo
    portada: str = ""  # en la de antes, la URL donde se veía la portada; vacía: en ninguna


def _con_limite(script: str, segundos: int) -> str:
    """`script` bajo `timeout`, si el servidor lo tiene: que no quede vivo. Su stdin le llega."""
    return (
        f"S={shlex.quote(script)}\n"
        f'if command -v timeout >/dev/null 2>&1; then exec timeout -k 5 {segundos} sh -c "$S"; fi\n'
        'eval "$S"\n'  # sin `timeout`, en esta misma shell
    )


def _wp(s: Sitio, orden: str, *, entrada: bytes | None = None):
    """Una orden de WP-CLI con límite, en el servidor y aquí. Si se agota: `WieError`."""
    # `wpx` es una función de la cabecera: `timeout` tiene que ir dentro.
    limitada = (
        "if command -v timeout >/dev/null 2>&1; then\n"
        f'  wpx() {{ timeout -k 5 {_LIMITE_WP} "$WPBIN" --path="$R" $ALLOWROOT "$@"; }}\n'
        "fi\n" + orden
    )
    r = s.remoto.run(limitada, entrada=entrada, timeout=_LIMITE_WP + _MARGEN)
    if r.returncode in _AGOTADO:
        memoria = ", o este lo mató por falta de memoria" if r.returncode == _MUERTO else ""
        raise WieError(f"tardó más de {_LIMITE_WP} s en el servidor{memoria}.")
    return r


def _sin_azar(url: str) -> str:
    """La URL sin `wie=` y con ruta: el script saca el host de lo previo a la `/`."""
    u = urlsplit(url)
    consulta = "&".join(p for p in u.query.split("&") if not p.startswith("wie="))
    return urlunsplit((u.scheme, u.netloc, u.path or "/", consulta, ""))


def _con_azar(url: str, azar: str) -> str:
    """Con un parámetro nuevo para no recibir la copia en caché."""
    return f"{url}{'&' if urlsplit(url).query else '?'}wie={azar}"


def _partes(url: str) -> SplitResult | None:
    """Las partes de una URL http o https que se puede pedir sin riesgo."""
    if not url.isprintable() or _PROHIBIDOS.intersection(url):
        return None
    try:
        u = urlsplit(url)
        u.port  # lanza ValueError si no es un número de puerto
    except ValueError:
        return None
    if u.scheme not in _PUERTOS or not u.hostname or "@" in u.netloc:
        return None
    return u


def _casa(s: Sitio) -> str:
    """El `home` del sitio; si no se pudo leer bien, el dominio."""
    home = s.info.get("home", "").strip()
    return home.rstrip("/") if _partes(home) else f"https://{s.dominio}"


def _admitidas(s: Sitio, urls: list) -> list[str]:
    """Las que son del host de `home` (con o sin `www.`), sin azar ni repetidas."""
    casa = urlsplit(_casa(s))
    admitidas: dict[str, None] = {}
    for url in urls:
        u = _partes(url) if isinstance(url, str) else None
        if u is None or u.hostname.removeprefix("www.") != casa.hostname.removeprefix("www."):
            continue
        # Otro puerto llevaría la petición a otro servicio de 127.0.0.1.
        if u.port in (None, _PUERTOS[u.scheme], casa.port):
            admitidas[_sin_azar(url)] = None
    return list(admitidas)


def direcciones(s: Sitio) -> list[str]:
    """Portada, acceso, REST, tres páginas publicadas y las de compra.

    Si WordPress no carga, quedan las tres primeras. Si no contesta a tiempo,
    lanza `WieError`: no se sabe qué páginas hay.
    """
    casa = _casa(s)
    urls = [f"{casa}/", f"{casa}/wp-login.php", f"{casa}/index.php?rest_route=/"]
    tarde = False

    def run(orden: str, *, entrada: bytes | None = None):
        nonlocal tarde
        try:
            return _wp(s, orden, entrada=entrada)
        except WieError:
            tarde = True
            raise

    r = run("wpx post list --post_type=page,post --post_status=publish --posts_per_page=3 --field=url")
    if r.returncode == 0:  # los plugins pueden imprimir avisos: no son URL del sitio
        urls += _admitidas(s, [l.strip() for l in r.stdout.split("\n")])[:3]
    try:
        compra = replace(s, remoto=SimpleNamespace(run=run)).php(_WOOCOMMERCE_PHP, plugins=True)
    except WieError:
        if tarde:
            raise
        compra = None
    if isinstance(compra, list):
        urls += compra[:2]
    azar = secrets.token_hex(4)
    return [_con_azar(u, azar) for u in _admitidas(s, urls)]


def _leer(salida: str, pedidas: dict[str, str]) -> dict[str, tuple[Pagina, str]]:
    """Por cada URL pedida con línea válida, su página y adónde redirige."""
    leidas = {}
    # Solo "\n" y "\t": ningún campo del script los lleva.
    for linea in salida.split("\n"):
        campos = linea.split("\t", 8)
        if len(campos) != 9 or campos[:2] != ["WIE", "url"]:
            continue
        _, _, codigo, tamano, noindex, fallo, via, destino, url = campos
        # Si curl muere, en el código queda la última línea de la página.
        if url not in pedidas or len(codigo) != 3 or not codigo.isdecimal():
            continue
        if tamano.isdecimal() and noindex in ("yes", "no") and via in ("local", "dns"):
            pagina = Pagina(pedidas[url], codigo, int(tamano), noindex == "yes", fallo, via)
            leidas[url] = (pagina, destino if codigo.startswith("3") else "")
    return leidas


def _pedir(s: Sitio, urls: list[str], *, antes: bool) -> dict[str, tuple[Pagina, str]]:
    """Por cada URL, en orden, su página y adónde redirige (vacío: a ningún sitio).

    Si la foto no termina (la conexión se corta), se repite una vez; si ha
    agotado su límite, no, porque sería esperar otra vez. Si no termina, en la de
    antes es un error, porque sin ella no se sabría qué ha empeorado; en la de
    después, lo que falta queda como sin respuesta.
    """
    azar = secrets.token_hex(4)
    pedidas = {_con_azar(u, azar): u for u in _admitidas(s, urls)}
    entrada = "".join(f"{u}\n" for u in pedidas).encode()
    limite = min(2 * _MAX_TIME * len(pedidas) + _MARGEN, _TOPE_FOTO)
    for _ in range(2):
        try:
            r = s.remoto.run(
                _con_limite(_FOTO_SCRIPT, limite), entrada=entrada, timeout=limite + _MARGEN
            )
        except WieError as exc:  # agotado aquí: lo que hubiera salido se pierde
            r = subprocess.CompletedProcess([], _AGOTADO[0], "", str(exc))
        if "WIE\tcurl\tno" in r.stdout.split("\n"):
            _aviso_echo(
                "Aviso: el servidor no tiene curl, así que no miro las páginas: solo que "
                "WordPress carga. Instala curl para compararlas.",
                err=True,
            )
            return {}
        leidas = _leer(r.stdout, pedidas)
        terminada = r.returncode == 0 and len(leidas) == len(pedidas)
        if terminada or r.returncode in _AGOTADO:
            break
    if not terminada and antes:
        r.stdout = ""  # lleva datos del sitio: no va en el mensaje
        raise WieError(
            "no pude terminar la foto de la web: faltan respuestas del servidor "
            f"({finding.limpio(_detalle(r))}). Comprueba la conexión y vuelve a intentarlo."
        )
    # Lo que no ha contestado cuenta como sin respuesta, no desaparece.
    return {
        limpia: leidas.get(u) or (Pagina(limpia, "000", 0, False, ""), "")
        for u, limpia in pedidas.items()
    }


def _mudadas(s: Sitio, paginas: list[Pagina], destino: str) -> list[str]:
    """Las URL con el esquema y host adonde redirige la portada; vacío si no procede."""
    if not _admitidas(s, [destino]):  # es un dato del sitio
        return []
    nueva, portada = urlsplit(destino), urlsplit(paginas[0].url)
    if (nueva.scheme, nueva.netloc) == (portada.scheme, portada.netloc):
        return []
    partes = (urlsplit(p.url) for p in paginas)
    return [urlunsplit((nueva.scheme, nueva.netloc, u.path, u.query, "")) for u in partes]


def _se_ve(nueva: Pagina, vieja: Pagina) -> bool:
    """¿Vale `nueva` para mirar lo que en `vieja` no se veía?

    Tiene que dar 2xx, y lo que contestaba este servidor no se cambia por lo que
    llega por DNS.
    """
    return nueva.codigo[0] == "2" and (nueva.via == "local" or vieja.via != "local")


def _clave(url: str) -> tuple[str, str]:
    """La misma página con otro esquema u host."""
    u = urlsplit(url)
    return u.path, u.query


def _tras_redirigir(
    s: Sitio, portada: Pagina, pedidas: dict[str, tuple[Pagina, str]]
) -> Pagina | None:
    """Lo que se ve al seguir las redirecciones de la portada, en tres saltos como mucho."""
    _, destino = pedidas[portada.url]  # vacío si no redirige
    for _ in range(3):
        admitidas = _admitidas(s, [destino])  # es un dato del sitio
        if not admitidas:
            break
        url = admitidas[0]
        if url not in pedidas:  # lo ya pedido no se pide otra vez
            pedidas.update(_pedir(s, [url], antes=True))
        if url not in pedidas:  # ya no hay curl
            break
        pagina, destino = pedidas[url]
        if _se_ve(pagina, portada):
            return pagina
    return None


def _de_antes(s: Sitio) -> tuple[list[Pagina], str]:
    """Las páginas de la foto de antes, buscadas donde de verdad se vea algo, y la URL
    donde se ve la portada (vacía: en ninguna)."""
    try:
        urls = direcciones(s)
    except WieError as exc:
        raise WieError(
            f"no pude terminar la foto de la web: WordPress no contesta ({exc}) Puede que un "
            "plugin se quede en bucle."
        ) from exc
    pedidas = _pedir(s, urls, antes=True)
    paginas = [pagina for pagina, _ in pedidas.values()]
    if not paginas:  # sin curl
        return [], ""
    # Si todo redirige (de http a https, p. ej.) no se vería nada detrás.
    if mudadas := _mudadas(s, paginas, pedidas[paginas[0].url][1]):
        nuevas = _pedir(s, mudadas, antes=True)
        # Página a página: la del destino solo entra si allí se ve y aquí no.
        por_clave = {_clave(n.url): n for n, _ in nuevas.values()}
        paginas = [
            n
            if p.codigo[0] != "2" and (n := por_clave.get(_clave(p.url))) and _se_ve(n, p)
            else p
            for p in paginas
        ]
        pedidas = nuevas | pedidas
    portada = paginas[0]
    vista = portada if portada.codigo[0] == "2" else _tras_redirigir(s, portada, pedidas)
    if vista is None:
        _aviso_echo(
            "Aviso: la portada no se veía (solo errores o redirecciones): no podré comprobar "
            "si funciona. Mírala a mano.",
            err=True,
        )
    elif vista.url not in {p.url for p in paginas}:
        paginas.append(vista)  # la portada se queda: también se compara
    return paginas, "" if vista is None else vista.url


def tomar(s: Sitio, urls: list[str] | None = None) -> Foto:
    """Pide las páginas y comprueba que WordPress carga con sus plugins.

    Sin `urls` es la foto de antes; para la de después son las de aquella, y
    nunca lanza.
    """
    portada = ""
    if urls is None:
        _secundario_echo("Mirando cómo está la web…", err=True)
        paginas, portada = _de_antes(s)
    else:
        paginas = [pagina for pagina, _ in _pedir(s, urls, antes=False).values()]
    try:
        r = _wp(s, "wpx eval 'echo \"WIE_CARGA_OK\";'")
    except WieError as exc:
        return Foto(paginas, str(exc), portada)
    bien = r.returncode == 0 and "WIE_CARGA_OK" in r.stdout
    return Foto(paginas, "" if bien else _detalle(r), portada)


def mal_portada(antes: Foto, despues: Foto) -> str:
    """Por qué no se puede dar por buena la portada tras un cambio; '' si se ve bien."""
    if not despues.paginas:
        return "no se han podido mirar las páginas"
    # Donde se veía antes; si no se veía en ningún sitio, la propia portada.
    url = _sin_azar(antes.portada or antes.paginas[0].url)
    vieja, nueva = (
        next((p for p in foto.paginas if _sin_azar(p.url) == url), None)
        for foto in (antes, despues)
    )
    ruta = _ruta(url)
    if nueva is None:
        return f"{ruta} no ha contestado"
    if nueva.codigo[:1] != "2":
        return f"{ruta} responde {finding.limpio(nueva.codigo)}"
    if vieja is not None and not _se_ve(nueva, vieja):
        return f"{ruta} solo contesta por DNS, quizá desde otro servidor"
    if nueva.error:
        return f'{ruta} muestra "{finding.limpio(nueva.error)}"'
    if nueva.bytes < _VACIA:
        return f"{ruta} responde {nueva.codigo} pero está vacía"
    return ""


def mal_sin_antes(foto: Foto) -> str:
    """Como `mal_portada` cuando no hay con qué comparar: además tiene que contestar este servidor."""
    mal = mal_portada(foto, foto)
    if mal:
        return mal
    portada = foto.paginas[0]
    url = _sin_azar(foto.portada or portada.url)
    if any(p.via == "dns" for p in foto.paginas if p is portada or _sin_azar(p.url) == url):
        return f"{_ruta(url)} solo contesta por DNS, quizá desde otro servidor"
    return ""


def _ruta(url: str) -> str:
    u = urlsplit(url)
    return finding.limpio(urlunsplit(("", "", u.path, u.query, "")))


def comparar(antes: Foto, despues: Foto) -> list[str]:
    """Una frase por cada empeoramiento; lo que ya estaba mal no cuenta."""
    frases = []
    if despues.carga and not antes.carga:
        frases.append(f"WordPress ya no carga: {finding.limpio(despues.carga)}")
    ahora = {_sin_azar(p.url): p for p in despues.paginas}
    # De lo que no respondía bien no se cuenta nada: ya estaba mal.
    respondian = [p for p in antes.paginas if p.codigo[:1] in ("2", "3")]
    if respondian and not ahora:
        frases.append(
            "No puedo comprobar las páginas después del cambio: el servidor ya no tiene curl"
        )
        return frases
    for a in respondian:
        url = _sin_azar(a.url)
        ruta = _ruta(url)
        d = ahora.get(url)
        if d is None:
            frases.append(f"{ruta} ya no responde")
            continue
        # Lo que llega por DNS puede ser de otro servidor: su contenido no dice nada.
        if a.via == "local" and d.via == "dns" and d.codigo != "000":
            frases.append(f"{ruta} ya no responde en este servidor")
            continue
        if d.codigo[:1] in ("4", "5") or d.codigo == "000":
            frases.append(f"{ruta} responde {finding.limpio(d.codigo)} (antes {a.codigo})")
        if d.error and not a.error:
            frases.append(f'{ruta} muestra "{finding.limpio(d.error)}"')
        # Una redirección cuenta como buena aunque no lleve cuerpo.
        if a.bytes > 1000 and d.bytes < a.bytes * 0.2 and d.codigo[:1] != "3":
            frases.append(f"{ruta} ha quedado casi vacía")
    return frases
