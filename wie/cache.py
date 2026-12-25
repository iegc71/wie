"""Cachés de un solo sitio. Aquí está `wie cache`."""

from __future__ import annotations

import hashlib
import shlex
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import typer

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
from wie.cli import _aviso_echo, _error_echo, _exito_echo, _secundario_echo, _texto_echo, app
from wie import finding, snapshot, undo  # módulos: pueden estar aún a medio importar
from wie.importar import (
    _DROPINS_SCRIPT,
    _LIMITE_SERVIDOR,
    _SIN_VACIAR,
    _WP_RAPIDO,
    _a_mano,
    _parse_claves,
    _probar_redis,
    _si,
    _vaciar_objetos,
    _vaciar_paginas_de,
)
from wie.importar import _ImportarError as WieError  # una sola clase de error

if TYPE_CHECKING:
    from wie.session import Sitio

cache_app = typer.Typer(help="Cachés de un solo sitio.", no_args_is_help=True)
app.add_typer(cache_app, name="cache")

# Las capas que se ven en disco. Solo mira. Necesita D (dominio).
_CAPAS_SCRIPT = r"""
F="$R/wp-content/object-cache.php"
if [ ! -f "$F" ]; then O=no
elif grep -q 'Redis Object Cache' "$F"; then O=redis
else O=ajena; fi
printf 'WIE\tobjetos\t%s\n' "$O"
V=no; [ -d "$R/wp-content/et-cache" ] && V=yes
printf 'WIE\tdivi\t%s\n' "$V"
V=no; [ -d /var/run/nginx-cache ] && V=yes
printf 'WIE\tnginx\t%s\n' "$V"
V=no; grep -q 'include common/redis-php' "/etc/nginx/sites-available/$D" 2>/dev/null && V=yes
printf 'WIE\tpaginas_redis\t%s\n' "$V"
"""

# Las mismas condiciones con las que se purga, sin llamar a nada.
_DETECTAR_PHP = r"""<?php
$hay = [
    'wp-rocket' => function_exists('rocket_clean_domain'),
    'wp-super-cache' => function_exists('wp_cache_clear_cache'),
    'w3-total-cache' => function_exists('w3tc_flush_all'),
    'litespeed-cache' => has_action('litespeed_purge_all'),
    'wp-fastest-cache' => function_exists('wpfc_clear_all_cache'),
    'cache-enabler' => has_action('cache_enabler_clear_complete_cache'),
    'sg-cachepress' => function_exists('sg_cachepress_purge_everything'),
    'breeze' => has_action('breeze_clear_all_cache'),
    'wp-optimize' => function_exists('wpo_cache_flush'),
    'hummingbird' => has_action('wphb_clear_page_cache'),
    'autoptimize' => class_exists('autoptimizeCache'),
    'elementor' => class_exists('\Elementor\Plugin'),
];
echo 'WIE_JSON ' . wp_json_encode(array_keys(array_filter($hay))) . "\n";
"""

# Los únicos nombres que se aceptan de la respuesta del servidor, y cómo se muestran.
_PLUGINS = {
    "wp-rocket": "WP Rocket",
    "wp-super-cache": "WP Super Cache",
    "w3-total-cache": "W3 Total Cache",
    "litespeed-cache": "LiteSpeed Cache",
    "wp-fastest-cache": "WP Fastest Cache",
    "cache-enabler": "Cache Enabler",
    "sg-cachepress": "SG Optimizer",
    "breeze": "Breeze",
    "wp-optimize": "WP-Optimize",
    "hummingbird": "Hummingbird",
    "autoptimize": "Autoptimize",
    "elementor": "Elementor",
}

# Redis Object Cache vacía la base entera, con las de todos los sitios, salvo que haya
# prefijo y vaciado selectivo, y varias purgas de plugins (WP-Optimize, Breeze,
# SiteGround, Elementor) acaban en `wp_cache_flush()`. Deja el resultado en $compartido.
_COMPARTIDO_PHP = r"""
$dropin = WP_CONTENT_DIR . '/object-cache.php';
$compartido = is_file($dropin)
    && strpos((string) file_get_contents($dropin), 'Redis Object Cache') !== false
    && !(defined('WP_REDIS_PREFIX') && trim((string) WP_REDIS_PREFIX) !== ''
        && defined('WP_REDIS_SELECTIVE_FLUSH') && WP_REDIS_SELECTIVE_FLUSH);
"""

# Cada purga se llama solo si existe. Un fallo en una no impide las demás.
# `rt_nginx_helper_purge_all` (Nginx Helper) vacía la zona de nginx de TODOS los sitios:
# se le quitan los ganchos, y a Autoptimize se le pide que no la propague.
_PURGAR_PHP = "<?php" + _COMPARTIDO_PHP + r"""
if ($compartido) {
    echo 'WIE_JSON ' . wp_json_encode(['redis_compartido' => true]) . "\n";
    return;
}
remove_all_actions('rt_nginx_helper_purge_all');
$hecho = []; $mal = [];
$probar = function ($nombre, $hay, $hacer) use (&$hecho, &$mal) {
    if (!$hay) { return; }
    try { $hacer(); $hecho[] = $nombre; } catch (\Throwable $e) { $mal[$nombre] = $e->getMessage(); }
};
$probar('wp-rocket', function_exists('rocket_clean_domain'), fn() => rocket_clean_domain());
$probar('wp-super-cache', function_exists('wp_cache_clear_cache'), fn() => wp_cache_clear_cache());
$probar('w3-total-cache', function_exists('w3tc_flush_all'), fn() => w3tc_flush_all());
$probar('litespeed-cache', has_action('litespeed_purge_all'), fn() => do_action('litespeed_purge_all'));
$probar('wp-fastest-cache', function_exists('wpfc_clear_all_cache'), fn() => wpfc_clear_all_cache(true));
$probar('cache-enabler', has_action('cache_enabler_clear_complete_cache'), fn() => do_action('cache_enabler_clear_complete_cache'));
$probar('sg-cachepress', function_exists('sg_cachepress_purge_everything'), fn() => sg_cachepress_purge_everything());
$probar('breeze', has_action('breeze_clear_all_cache'), fn() => do_action('breeze_clear_all_cache'));
$probar('wp-optimize', function_exists('wpo_cache_flush'), fn() => wpo_cache_flush());
$probar('hummingbird', has_action('wphb_clear_page_cache'), fn() => do_action('wphb_clear_page_cache'));
$probar('autoptimize', class_exists('autoptimizeCache'), fn() => autoptimizeCache::clearall(false));
$probar('elementor', class_exists('\Elementor\Plugin'), fn() => \Elementor\Plugin::$instance->files_manager->clear_cache());
echo 'WIE_JSON ' . wp_json_encode(['hecho' => $hecho, 'fallos' => (object) $mal]) . "\n";
"""

# La línea «yes» solo sale si se ha podido borrar.
_DIVI_SCRIPT = r"""
D="$R/wp-content/et-cache"
[ -d "$D" ] || { printf 'WIE\tdivi\tno\n'; exit 0; }
find "$D" -mindepth 1 -delete && printf 'WIE\tdivi\tyes\n'
"""

_TODO_EL_SERVIDOR = "vacía Redis y nginx de TODOS los sitios y aplicaciones de este servidor"

_SIN_PURGAR = (
    "No he vaciado las cachés de plugins y maquetadores: algunos vaciarían el Redis de todos "
    "los sitios, porque este no tiene un prefijo propio con vaciado selectivo. Pon "
    "WP_REDIS_PREFIX y WP_REDIS_SELECTIVE_FLUSH en su wp-config.php."
)

_PREFIJO_NUEVO = "Redis (prefijo nuevo en wp-config.php)"

# Solo sí o no: el prefijo puede salir de una clave secreta.
_OBJETOS_PHP = "<?php" + _COMPARTIDO_PHP + r"""
echo 'WIE_JSON ' . wp_json_encode([
    'objetos' => (bool) wp_using_ext_object_cache(),
    'prefijo' => defined('WP_REDIS_PREFIX') && trim((string) WP_REDIS_PREFIX) !== '',
    'compartido' => $compartido,
    'tipo' => !is_file($dropin) ? 'no'
        : (strpos((string) file_get_contents($dropin), 'Redis Object Cache') !== false ? 'redis' : 'ajena'),
]) . "\n";
"""

_TIPOS = {"no": "ninguna", "redis": "redis", "ajena": "otra"}

# `wp redis enable`, `wp redis disable` y desactivar el plugin estando cargado vacían el
# Redis de TODOS los sitios, con prefijo o sin él (redis-cache 3.1.2): el drop-in se pone
# y se quita a mano, y las órdenes sobre el plugin no cargan ninguno.

# Lo que hay antes de tocar Redis. El drop-in está en WP_CONTENT_DIR; si WordPress no
# responde se mira en $R/wp-content. Del prefijo y del vaciado selectivo solo sale sí o
# no. `dropin` es su ruta desde la raíz, si queda dentro: es lo que se puede copiar.
# Si WordPress no carga, `prefijo`, `selectivo` y `plugin` salen vacíos: no se sabe.
_REDIS_SCRIPT = r"""
I=$(wpx eval 'echo "\nWIE_C=", WP_CONTENT_DIR, "\nWIE_P=", defined("WP_REDIS_PREFIX") && trim((string) WP_REDIS_PREFIX) !== "" ? "yes" : "no", "\nWIE_S=", defined("WP_REDIS_SELECTIVE_FLUSH") && WP_REDIS_SELECTIVE_FLUSH ? "yes" : "no", "\nWIE_D=", WP_PLUGIN_DIR, "\n";' --skip-plugins --skip-themes 2>/dev/null)
dato() { printf '%s\n' "$I" | sed -n "s/^$1=//p" | tail -n 1; }
C=$(dato WIE_C)
K=no; [ -n "$C" ] && K=yes
printf 'WIE\tcarga\t%s\nWIE\tprefijo\t%s\nWIE\tselectivo\t%s\n' "$K" "$(dato WIE_P)" "$(dato WIE_S)"
C=${C:-$R/wp-content}
D=$(dato WIE_D)
printf 'WIE\tcontenido\t%s\nWIE\tplugins\t%s\n' "$C" "${D:-$C/plugins}"
T=no; [ -f "$C/object-cache.php" ] && { T=ajena; grep -q 'Redis Object Cache' "$C/object-cache.php" && T=redis; }
printf 'WIE\tobjetos\t%s\n' "$T"
A=$(cd -P "$R" 2>/dev/null && pwd -P)
B=$(cd -P "$C" 2>/dev/null && pwd -P)
[ -n "$A" ] && case "$B" in "$A"/*) printf 'WIE\tdropin\t%s/object-cache.php\n' "${B#"$A"/}";; esac
V=
if [ "$K" = yes ]; then
  V=no; wpx plugin is-active redis-cache --skip-plugins --skip-themes >/dev/null 2>&1 && V=yes
fi
printf 'WIE\tplugin\t%s\n' "$V"
""" + _DROPINS_SCRIPT.replace("$R/wp-content", "$C")  # de quién es, en esa misma carpeta

# Necesitan C (WP_CONTENT_DIR) y P (WP_PLUGIN_DIR), de `_REDIS_SCRIPT`. No cargan
# WordPress: valen aunque el drop-in lo rompa. Nunca pisan ni borran el de otro plugin.
_PONER_DROPIN_SCRIPT = r"""
F="$C/object-cache.php"
[ ! -e "$F" ] && [ ! -L "$F" ] || exit 3
T=$(mktemp "$C/.wie.XXXXXX") || exit 3
cp "$P/redis-cache/includes/object-cache.php" "$T" && chmod 644 "$T" && mv "$T" "$F" \
  || { rm -f "$T"; exit 3; }
"""
_QUITAR_DROPIN_SCRIPT = r"""
F="$C/object-cache.php"
[ -e "$F" ] || [ -L "$F" ] || exit 0
grep -q 'Redis Object Cache' "$F" && rm -f "$F"
"""

_SIN_REDIS = (
    "no hay Redis en el servidor (o no responde), así que no he cambiado nada. Instálalo y "
    "repite: con WordOps, `sudo wo stack install --redis`."
)

# Desde el panel el plugin está cargado y, al desactivarlo, hace `flushdb`.
_NO_DESDE_EL_PANEL = (
    "No lo desactives desde el panel de WordPress: vaciaría el Redis de todos los sitios."
)


def _session():
    """`wie.session`, al usarlo: importa `salva`, que puede estar a medio cargar arriba."""
    from wie import session

    return session


def _php(s: Sitio, codigo: str, *, plugins: bool = False):
    """`s.php` con límite: un plugin o una caché en bucle no contestan nunca.

    El `WieError` solo lleva texto de wie: el motivo que da WordPress puede
    llevar el prefijo de Redis, que sale de una clave.
    """
    fallo_de_la_orden = None  # tiempo agotado o SSH: mensajes de wie

    def run(orden: str, *, entrada: bytes | None = None):
        nonlocal fallo_de_la_orden
        try:
            # Con esto, Redis Object Cache solo vacía las claves de este sitio.
            orden = "export WP_REDIS_SELECTIVE_FLUSH=1\n" + orden
            return snapshot._wp(s, orden, entrada=entrada)
        except WieError as exc:
            fallo_de_la_orden = exc
            raise

    try:
        return replace(s, remoto=SimpleNamespace(run=run)).php(codigo, plugins=plugins)
    except WieError:
        if fallo_de_la_orden:
            raise
        con = "con" if plugins else "sin"
        raise WieError(f"WordPress no carga {con} sus plugins.") from None


def estado(s: Sitio) -> tuple[dict, list[finding.Hallazgo]]:
    """Qué capas de caché hay y qué hay que atender. No cambia nada.

    Lo que no se pueda saber queda en None; una capa que falla no tapa las demás.
    """
    return _mirar(s)[:2]


def _mirar(s: Sitio) -> tuple[dict, list[finding.Hallazgo], bool | None]:
    """Como `estado`, más si purgar los plugins vaciaría el Redis de otros sitios."""
    script = f"D={shlex.quote(s.dominio)}\n" + _CAPAS_SCRIPT
    claves = _parse_claves(s.remoto.ok(script, "mirar las cachés"))
    if not {"objetos", "divi", "nginx", "paginas_redis"} <= claves.keys():
        raise WieError("no pude mirar las cachés del servidor: vuelve a intentarlo.")
    hallazgos: list[finding.Hallazgo] = []

    tipo = _TIPOS.get(claves["objetos"], "otra")
    activa = prefijo = compartido = None
    try:
        datos = _php(s, _OBJETOS_PHP)
    except WieError:
        datos = None
    if isinstance(datos, dict):
        # Lo que ve WordPress manda: wp-content puede no estar en $R/wp-content.
        if datos.get("tipo") in ("no", "redis", "ajena"):
            tipo = _TIPOS[datos["tipo"]]
        activa, prefijo = bool(datos.get("objetos")), bool(datos.get("prefijo"))
        compartido = bool(datos.get("compartido")) or (tipo == "redis" and not prefijo)
    if tipo == "redis" and prefijo is False:
        hallazgos.append(finding.Hallazgo(
            recurso="Redis",
            tipo="sin prefijo",
            evidencia="Redis no tiene prefijo: no se puede vaciar la caché de este sitio sin "
            "vaciar las de otros",
            confianza="confirmado",
            riesgo="medio",
            recomendacion="Ponle un prefijo propio a este sitio.",
            orden="wie cache redis-enable",
        ))
    elif tipo == "redis" and prefijo is None:
        hallazgos.append(finding.Hallazgo(
            recurso="Redis",
            tipo="sin comprobar",
            evidencia="WordPress no respondió: no sé si Redis tiene prefijo",
            confianza="desconocido",
            riesgo="medio",
            recomendacion="Mira en el servidor por qué no carga: "
            "`wp eval 'echo 1;' --skip-plugins --skip-themes`.",
        ))
    elif compartido and prefijo:
        hallazgos.append(finding.Hallazgo(
            recurso="Redis",
            tipo="sin vaciado selectivo",
            evidencia="WP_REDIS_SELECTIVE_FLUSH no está activado: vaciar la caché de este sitio "
            "vaciaría las de otros",
            confianza="confirmado",
            riesgo="medio",
            recomendacion="Pon WP_REDIS_SELECTIVE_FLUSH a true en su wp-config.php.",
        ))

    try:
        respuesta = _php(s, _DETECTAR_PHP, plugins=True)
        if not isinstance(respuesta, list):
            raise WieError("WordPress no respondió como se esperaba.")
        plugins = [n for n in _PLUGINS if n in respuesta]  # solo nombres conocidos
    except WieError as exc:
        plugins = None
        hallazgos.append(finding.Hallazgo(
            recurso="plugins de caché",
            tipo="sin comprobar",
            evidencia=f"no pude mirarlos: {exc}",
            confianza="desconocido",
            riesgo="medio",
            recomendacion="Revisa que WordPress carga con sus plugins; las demás capas sí se "
            "han mirado.",
        ))

    capas = {
        "plugins": plugins,
        "divi": claves["divi"] == "yes",
        "objetos": {"tipo": tipo, "activa": activa, "prefijo": prefijo},
        "nginx": claves["nginx"] == "yes",
        "paginas_redis": claves["paginas_redis"] == "yes",
    }
    return capas, hallazgos, compartido


def _purgar_plugins(s: Sitio, hecho: list[str], avisos: list[str]) -> bool:
    """True si no se ha purgado nada porque vaciaría el Redis de otros sitios.

    Los mensajes de cada fallo se descartan: pueden llevar el prefijo de Redis.
    """
    try:
        datos = _php(s, _PURGAR_PHP, plugins=True)
        if isinstance(datos, dict) and datos.get("redis_compartido") is True:
            avisos.append(_SIN_PURGAR)
            return True
        if not (
            isinstance(datos, dict)
            and isinstance(datos.get("hecho"), list)
            and isinstance(datos.get("fallos"), dict)
        ):
            raise WieError("WordPress no respondió como se esperaba.")
    except WieError as exc:
        avisos.append(f"No he podido vaciar las cachés de plugins y maquetadores: {exc}")
        return False
    for nombre, visible in _PLUGINS.items():
        if nombre in datos["fallos"]:
            avisos.append(f"{visible} ha fallado al vaciar su caché: vacíala desde WordPress.")
        elif nombre in datos["hecho"]:
            hecho.append(visible)
    return False


def _vaciar_paginas(s: Sitio, hecho: list[str], avisos: list[str]) -> None:
    """Las páginas de nginx y de Redis de este dominio. Sin root, dice cómo borrarlas."""
    dominio = f"D={shlex.quote(s.dominio)}\n"
    if not s.root:
        try:
            capas = _parse_claves(s.remoto.run(dominio + _CAPAS_SCRIPT).stdout)
        except WieError:
            capas = {}
        nginx, redis = capas.get("nginx") != "no", capas.get("paginas_redis") != "no"
        if nginx or redis:
            avisos.append(
                "No he vaciado las páginas guardadas: wie necesita root. "
                + _a_mano(s.dominio, nginx=nginx, redis=redis)
            )
        return
    borradas, aviso = _vaciar_paginas_de(s.remoto, s.dominio)
    hecho.extend(borradas)
    if aviso:
        avisos.append(aviso)


def _vaciar_servidor(s: Sitio, hecho: list[str], avisos: list[str]) -> bool:
    """`wo clean --all`: afecta a todos los sitios. Solo si se pide `--whole-server`."""
    if s.root:
        try:
            r = s.remoto.como_root("wo clean --all", timeout=_LIMITE_SERVIDOR)
            limpio = r.returncode == 0
        except WieError:
            limpio = False
        if limpio:
            hecho.append("todo el servidor (wo clean --all)")
            return True
    motivo = "ha fallado" if s.root else "wie necesita root"
    avisos.append(
        f"No he vaciado Redis ni nginx de todo el servidor: {motivo}. "
        "En el servidor: sudo wo clean --all"
    )
    return False


def _vaciar_sitio_en_redis(s: Sitio, poner_prefijo: bool = False) -> str:
    """`_vaciar_objetos` con límite: un object-cache.php en bucle no contesta nunca."""
    remoto = SimpleNamespace(run=lambda script: snapshot._wp(s, script))
    try:
        return _vaciar_objetos(remoto, s.dominio, poner_prefijo)
    except WieError:
        return "fallo"


def vaciar(s: Sitio, poner_prefijo: bool = False, *, todo_el_servidor: bool = False) -> dict:
    """Vacía las cachés de ese sitio, de dentro afuera, y pide la portada.

    No pregunta. Una capa que falla se apunta en `avisos` y se sigue. Devuelve
    `hecho`, `avisos` y `portada` (su código HTTP; vacío si no se pudo pedir).
    `poner_prefijo` solo si las tablas se han cambiado por debajo de WordPress.
    Con `todo_el_servidor`, en vez de las páginas de este dominio se vacían
    Redis y nginx de todos los sitios.
    """
    hecho: list[str] = []
    avisos: list[str] = []
    compartido = _purgar_plugins(s, hecho, avisos)

    try:
        divi = _parse_claves(s.remoto.run(_DIVI_SCRIPT).stdout).get("divi")
    except WieError:
        divi = None
    if divi == "yes":
        hecho.append("Divi")
    elif divi != "no":
        avisos.append(
            "No he podido vaciar la caché de Divi (wp-content/et-cache): revisa sus permisos."
        )

    try:
        r = snapshot._wp(s, f"wpx transient delete --all {_WP_RAPIDO}")
        borrados = r.returncode == 0
    except WieError:
        borrados = False
    if borrados:
        hecho.append("transients")
    else:
        avisos.append("No he podido borrar los transients: comprueba que WordPress carga.")

    objetos = _vaciar_sitio_en_redis(s, poner_prefijo)
    if objetos == "vaciada":
        hecho.append("Redis")
    elif objetos == "prefijo_nuevo":
        hecho.append(_PREFIJO_NUEVO)
        if compartido:  # con el prefijo puesto, las purgas ya no tocan otros sitios
            avisos.remove(_SIN_PURGAR)
            _purgar_plugins(s, hecho, avisos)
    elif objetos != "sin_persistente":
        avisos.append(_SIN_VACIAR.get(objetos, _SIN_VACIAR["fallo"]))

    if not todo_el_servidor:
        _vaciar_paginas(s, hecho, avisos)
    elif _vaciar_servidor(s, hecho, avisos):
        # Redis se ha vaciado entero: la caché de objetos ya no queda pendiente.
        avisos = [a for a in avisos if a != _SIN_VACIAR["sin_prefijo"]]

    try:
        paginas = snapshot.tomar(s, [f"{snapshot._casa(s)}/"]).paginas
    except WieError:
        paginas = []
    portada = paginas[0].codigo if paginas else ""
    if not portada:
        avisos.append("No he podido pedir la portada: mírala en el navegador.")
    elif portada == "000":
        avisos.append("La portada no responde: mírala en el navegador.")
    elif portada[0] not in "23":
        avisos.append(f"La portada responde {portada}: mírala en el navegador.")
    return {"hecho": hecho, "avisos": avisos, "portada": portada}


def _a_vaciar(
    capas: dict, compartido: bool | None, *, root: bool, todo_el_servidor: bool
) -> list[str]:
    """Lo que `flush` va a intentar vaciar, para el resumen."""
    plugins = capas["plugins"]
    objetos = capas["objetos"]
    if compartido:
        lista = []
    elif compartido is None and objetos["tipo"] == "redis":
        lista = ["plugins y maquetadores (solo si Redis tiene prefijo)"]
    elif plugins is None:
        lista = ["plugins y maquetadores (sin comprobar)"]
    else:
        lista = [_PLUGINS[n] for n in plugins]
    if capas["divi"]:
        lista.append("Divi")
    lista.append("transients")
    sin_root = "" if root else " (sin root: te daré la orden)"
    if todo_el_servidor:
        lista.append(f"Redis y nginx de todo el servidor{sin_root}")
        return lista
    if objetos["tipo"] == "redis" and not compartido:
        cual = "solo este sitio" if objetos["prefijo"] else "solo si tiene prefijo"
        lista.append(f"Redis ({cual})")
    paginas = [
        nombre for nombre, capa in (("nginx", "nginx"), ("páginas en Redis", "paginas_redis"))
        if capas[capa]
    ]
    if paginas and not root:
        return [*lista, f"páginas guardadas{sin_root}"]
    return lista + paginas


def _para_json(hallazgos: list[finding.Hallazgo]) -> list[dict]:
    return [{clave: finding.limpio(valor) for clave, valor in asdict(h).items()} for h in hallazgos]


def _mostrar_capas(dominio: str, capas: dict) -> None:
    si_no = {True: "sí", False: "no"}
    plugins = capas["plugins"]
    objetos = capas["objetos"]
    if objetos["tipo"] == "redis":
        prefijo = {True: "con prefijo", False: "sin prefijo", None: "prefijo sin comprobar"}
        cache = f"Redis Object Cache, {prefijo[objetos['prefijo']]}"
    elif objetos["tipo"] == "otra":
        cache = "de otro plugin (wie no la vacía)"
    else:
        cache = "sin caché persistente"
    _texto_echo(f"Cachés de {finding.limpio(dominio)}:")
    _texto_echo(
        "  Plugins y maquetadores: "
        + ("sin comprobar" if plugins is None else ", ".join(plugins) or "ninguno")
    )
    _texto_echo(f"  Divi (et-cache): {si_no[capas['divi']]}")
    _texto_echo(f"  Caché de objetos: {cache}")
    _texto_echo(f"  Páginas en nginx: {si_no[capas['nginx']]}")
    _texto_echo(f"  Páginas en Redis: {si_no[capas['paginas_redis']]}")


def _mostrar_vaciado(resultado: dict) -> None:
    if resultado["hecho"]:
        _exito_echo("  ".join(f"✓ {nombre}" for nombre in resultado["hecho"]))
    for aviso in resultado["avisos"]:
        _aviso_echo(aviso)


# --- Activar y quitar Redis ---------------------------------------------------


def _wp_redis(s: Sitio, orden: str):
    """WP-CLI con límite. Si algo vacía la caché de objetos, solo lo de este sitio."""
    return snapshot._wp(s, "export WP_REDIS_SELECTIVE_FLUSH=1\n" + orden)


def _wp_bien(s: Sitio, orden: str) -> bool:
    try:
        return _wp_redis(s, orden).returncode == 0
    except WieError:
        return False


def _dropin(s: Sitio, claves: dict[str, str], script: str) -> bool:
    """Pone o quita el object-cache.php, como el dueño. Dice si ha ido bien."""
    variables = f"C={shlex.quote(claves['contenido'])}\nP={shlex.quote(claves['plugins'])}\n"
    try:
        return s.remoto.run(variables + script).returncode == 0
    except WieError:
        return False


def _mirar_redis(s: Sitio) -> dict[str, str]:
    claves = _parse_claves(snapshot._wp(s, _REDIS_SCRIPT).stdout)
    if not {"carga", "objetos", "plugin", "contenido", "plugins"} <= claves.keys():
        raise WieError("no pude mirar la caché de objetos del sitio: vuelve a intentarlo.")
    return claves


def _exigir_dropin_propio(claves: dict[str, str]) -> None:
    if claves["objetos"] not in ("no", "redis"):
        de_quien = finding.limpio(claves.get("object-cache.php", "desconocido"))
        raise WieError(
            f"el object-cache.php de este sitio es de otro plugin ({de_quien}), no de Redis "
            "Object Cache: no he cambiado nada. Quítalo desde ese plugin y repite."
        )


def _datos_redis(claves: dict[str, str]) -> dict:
    """Lo que se enseña con `--json`. Lo que no se sabe va en null."""
    si_no = {"yes": True, "no": False}
    return {
        "objetos": _TIPOS[claves["objetos"]],
        "prefijo": si_no.get(claves.get("prefijo")),
        "plugin": si_no.get(claves["plugin"]),
    }


def _prefijo(s: Sitio) -> str:
    """El prefijo de Redis que pone wie: lleva la ruta del sitio para que dos WordPress
    con el mismo dominio no compartan claves."""
    huella = hashlib.sha256(s.remoto.root.encode()).hexdigest()[:4]
    return f"{s.dominio}-{huella}:"


def _quitar_plugin(s: Sitio) -> bool:
    """Desactiva redis-cache sin cargar plugins. True si se sabe que no queda activo."""
    if _wp_bien(s, f"wpx plugin deactivate redis-cache {_WP_RAPIDO}"):
        return True
    try:  # también falla si no llegó a instalarse
        return _mirar_redis(s)["plugin"] == "no"
    except WieError:
        return False


def _se_pone_el_dropin(claves: dict[str, str]) -> bool:
    """También si está activo sin prefijo: reponer solo wp-config.php devolvería el sitio
    a unas claves viejas que no se pueden vaciar."""
    return claves["objetos"] == "no" or claves.get("prefijo") != "yes"


def _volver_atras(
    s: Sitio, copia: undo.Copia, claves: dict[str, str], *, quitar: bool
) -> tuple[bool, str]:
    """Deshace `_activar`: quita la caché de objetos, si se pide, repone la copia y
    desactiva el plugin si lo activó wie.

    Dice si ha vuelto atrás del todo y qué ha quedado.
    """
    # El drop-in que ya estaba sigue puesto: se copia, se quita para reponer lo demás y
    # se vuelve a quitar después, para que la copia no lo deje puesto.
    ya_estaba = quitar and not _se_pone_el_dropin(claves)
    quitada = True
    sin_copia = ""
    if quitar:  # antes de reponer: el prefijo sigue puesto y se vacía solo este sitio
        _vaciar_sitio_en_redis(s)
        if not ya_estaba:
            quitada = _dropin(s, claves, _QUITAR_DROPIN_SCRIPT)
        elif "dropin" in claves:
            try:
                elemento = copia.fichero(claves["dropin"])
            except WieError as exc:
                sin_copia = _session()._sanear(str(exc))
            else:
                # Reponer wp-config.php no puede depender de que se deje reescribir. Si no
                # se deja quitar, sigue como estaba y no hay nada suyo que reponer.
                if not _dropin(s, claves, _QUITAR_DROPIN_SCRIPT):
                    copia.elementos.remove(elemento)
    error = ""
    try:
        copia.restaurar()
    except WieError as exc:
        error = f"No pude dejar wp-config.php como estaba: {exc} Usa `wie undo`."
    if ya_estaba and not sin_copia:
        quitada = _dropin(s, claves, _QUITAR_DROPIN_SCRIPT)
    # Si el drop-in se apuntó como que no existía, reponer la copia ya lo ha quitado.
    repuesto = (
        not error
        and not ya_estaba
        and any(e["ruta"] == claves.get("dropin") for e in copia.elementos)
    )
    if error:
        completo, quedo = False, _session()._sanear(error)
        if ya_estaba and not sin_copia and quitada:
            quedo += " He desactivado la caché de objetos."
        elif ya_estaba:
            quedo += " La caché de objetos sigue activa: quítala con `wie cache redis-disable`."
    elif sin_copia:
        completo = False
        quedo = (
            "He dejado wp-config.php como estaba, pero no he quitado object-cache.php: no pude "
            f"copiarlo antes: {sin_copia} La caché de objetos sigue activa: quítala con "
            "`wie cache redis-disable`."
        )
    elif repuesto or (quitar and quitada):
        completo = True
        quedo = "He desactivado la caché de objetos y he dejado wp-config.php como estaba."
    elif not quitada:
        completo = False
        quedo = (
            "He dejado wp-config.php como estaba, pero no pude quitar object-cache.php: "
            "bórralo en el servidor."
        )
    else:
        completo, quedo = True, "He dejado wp-config.php como estaba."
    if ya_estaba and quitada and "dropin" not in claves:
        quedo += (
            " object-cache.php está fuera de la raíz del sitio y no lo he copiado: para volver a "
            "ponerlo, copia en la carpeta de contenido includes/object-cache.php del plugin "
            "redis-cache."
        )
    # Con el drop-in ya quitado.
    if claves["plugin"] != "yes" and not _quitar_plugin(s):
        completo = False
        quedo += (
            " No pude desactivar el plugin redis-cache, que activé yo: desactívalo con "
            f"`wie cache redis-disable`. {_NO_DESDE_EL_PANEL}"
        )
    return completo, quedo


def _terminar(copia: undo.Copia, como: str, avisos: list[str]) -> None:
    """El cambio ya está hecho: si la copia no se puede marcar, se dice y se sigue."""
    try:
        copia.terminar()
    except (WieError, KeyboardInterrupt) as exc:
        motivo = (
            "lo has interrumpido." if isinstance(exc, KeyboardInterrupt)
            else _session()._sanear(str(exc))
        )
        avisos.append(
            f"Redis ha quedado {como}, pero no pude marcar la copia como terminada: {motivo} "
            "`wie undo` la dará por incompleta."
        )


def _activar(s: Sitio, claves: dict[str, str], avisos: list[str] | None = None) -> undo.Copia:
    """Copia, cambia y prueba con datos reales. Si algo falla, lo deja como estaba.

    En `avisos` apunta lo que queda por atender aunque Redis se haya activado.
    """
    avisos = [] if avisos is None else avisos
    nuevo = _se_pone_el_dropin(claves)
    copia = undo.Copia.crear(s, "cache redis-enable")
    copia.fichero(s.remoto.cfg)

    opciones = f"--type=constant {_WP_RAPIDO}"
    pasos = []  # (orden de WP-CLI, lo que sigue y no se repite en el mensaje)
    if claves.get("prefijo") != "yes":
        pasos.append(("config set WP_REDIS_PREFIX", f"{shlex.quote(_prefijo(s))} {opciones}"))
    if claves.get("selectivo") != "yes":
        pasos.append(("config set WP_REDIS_SELECTIVE_FLUSH", f"true --raw {opciones}"))
    # Sin cargar plugins: que ninguno vacíe nada al instalarse este.
    pasos.append(("plugin install redis-cache --activate", _WP_RAPIDO))

    # El que está activo sin prefijo se quita antes de cambiar nada más.
    if nuevo and claves["objetos"] == "redis":
        if not _dropin(s, claves, _QUITAR_DROPIN_SCRIPT):
            raise WieError(
                "no he activado Redis: no pude quitar object-cache.php (revisa sus permisos). "
                "No he cambiado nada."
            )

    probado = False
    try:
        # Se apunta que no lo había: así volver atrás lo quita a la vez que el prefijo.
        if nuevo and "dropin" in claves:
            copia.fichero(claves["dropin"])
        for orden, resto in pasos:
            # El motivo que da WordPress no se muestra: puede llevar el prefijo de Redis.
            if _wp_redis(s, f"wpx {orden} {resto}").returncode != 0:
                raise WieError(f"falló `wp {orden}`")
        if nuevo:
            if not _dropin(s, claves, _PONER_DROPIN_SCRIPT):
                raise WieError("no pude copiar el object-cache.php del plugin")
            _vaciar_sitio_en_redis(s)  # puede quedar algo de otra vez con este prefijo
        probado = True
        remoto = SimpleNamespace(run=lambda script: snapshot._wp(s, script))
        estado_redis, detalle = _probar_redis(remoto)
        if estado_redis != "persistente":
            raise WieError(f"Redis no guarda datos entre procesos ({detalle})")
    except (WieError, KeyboardInterrupt) as exc:
        interrumpido = isinstance(exc, KeyboardInterrupt)
        motivo = "lo has interrumpido" if interrumpido else str(exc)
        # Una caché con su prefijo que ya estaba solo se quita si la prueba ha fallado:
        # ni al interrumpir ni sin haber llegado a probarla.
        quitar = nuevo or (probado and not interrumpido)
        _, quedo = _volver_atras(s, copia, claves, quitar=quitar)
        if interrumpido and not nuevo:
            quedo += " La caché de objetos sigue activa, como antes."
        raise WieError(f"no he activado Redis: {motivo.rstrip('.')}. {quedo}") from None
    _terminar(copia, "activado", avisos)
    return copia


def _desactivar(s: Sitio, claves: dict[str, str]) -> tuple[undo.Copia, list[str]]:
    """Vacía lo de este sitio, borra el drop-in y desactiva el plugin. Las constantes se quedan."""
    copia = undo.Copia.crear(s, "cache redis-disable")
    avisos: list[str] = []
    if claves["objetos"] == "redis":
        vaciada = _vaciar_sitio_en_redis(s) == "vaciada"
        # Si sus claves no se pueden vaciar no se copia: `wie undo` lo repondría con
        # datos antiguos.
        if vaciada and "dropin" in claves:
            copia.fichero(claves["dropin"])
        if not _dropin(s, claves, _QUITAR_DROPIN_SCRIPT):
            raise WieError(
                "no pude quitar object-cache.php (revisa sus permisos): la caché de objetos "
                "sigue activa."
            )
        if not copia.elementos:
            motivo = (
                "su carpeta está fuera de la raíz del sitio" if vaciada
                else "no he podido vaciar antes las claves de este sitio"
            )
            avisos.append(
                f"`wie undo` no repondrá la caché de objetos: {motivo}. Para volver a "
                "activarla, `wie cache redis-enable`."
            )
    if not claves["plugin"]:  # no se sabía: sin el drop-in puede que WordPress ya cargue
        try:
            claves["plugin"] = _mirar_redis(s)["plugin"]
        except WieError:
            pass
    if not claves["plugin"]:
        avisos.append(
            "No sé si el plugin redis-cache sigue activo (WordPress no carga): cuando cargue, "
            f"repite `wie cache redis-disable`. {_NO_DESDE_EL_PANEL}"
        )
    elif claves["plugin"] == "yes" and not _quitar_plugin(s):
        avisos.append(
            "El plugin redis-cache sigue activo: desactívalo con `wie cache redis-disable`. "
            + _NO_DESDE_EL_PANEL
        )
    _terminar(copia, "quitado", avisos)
    return copia, avisos


def _reactivar(s: Sitio, copia: undo.Copia, claves: dict[str, str]) -> tuple[bool, str]:
    """Deshace `_desactivar`. Dice si ha vuelto atrás del todo y qué ha quedado."""
    fallos = []
    hecho = "He dejado Redis como estaba."
    activar = f"wpx plugin activate redis-cache {_WP_RAPIDO}"
    if claves["plugin"] == "yes" and not _wp_bien(s, activar):
        fallos.append("No pude activar el plugin redis-cache: actívalo desde WordPress.")
    if claves["objetos"] == "redis":
        if copia.elementos:
            try:
                copia.restaurar()
            except WieError as exc:
                fallos.append(_session()._sanear(
                    f"No pude reponer object-cache.php: {exc} Usa `wie undo`."
                ))
        else:
            # Sin copia se pone el del plugin. Sin prefijo, sus claves viejas no se pueden
            # vaciar: con uno propio, puesto antes, no se leen.
            prefijo = claves.get("prefijo")
            listo = prefijo == "yes"
            if prefijo == "no":
                listo = _wp_bien(
                    s, f"wpx config set WP_REDIS_PREFIX {shlex.quote(_prefijo(s))} "
                    f"--type=constant {_WP_RAPIDO}",
                )
                hecho = (
                    "He vuelto a activar la caché de objetos, con el prefijo "
                    f"«{_prefijo(s)}» en wp-config.php para no servir datos viejos."
                )
            if not prefijo:  # no se sabe: ni se pisa ni se activa a ciegas
                fallos.append(
                    "No sé si Redis tenía prefijo (WordPress no cargaba), así que no vuelvo a "
                    "activar la caché de objetos: usa `wie cache redis-enable`."
                )
            elif not (listo and _dropin(s, claves, _PONER_DROPIN_SCRIPT)):
                fallos.append(
                    "No pude volver a activar la caché de objetos: usa `wie cache redis-enable`."
                )
    return (False, " ".join(fallos)) if fallos else (True, hecho)


def _tras_cambiar(
    s: Sitio, comando: str, hecho: str, antes: snapshot.Foto, volver, avisos: list[str]
) -> None:
    """Vacía las cachés, compara la web y, si ha empeorado, ofrece volver atrás."""
    _session().anotar(s, comando, hecho)
    resultado = vaciar(s)
    _mostrar_vaciado(resultado)
    peor = snapshot.comparar(antes, snapshot.tomar(s, [p.url for p in antes.paginas]))
    for frase in peor:
        _aviso_echo(f"Ha empeorado: {frase}")
    if peor and _si("¿Volver atrás? [s/n]", default="s"):
        completo, quedo = volver()
        _aviso_echo(quedo)
        _mostrar_vaciado(vaciar(s))  # puede haber guardado páginas rotas
        if not completo:
            _error_echo("Error: no he podido volver atrás del todo: revisa el sitio.")
            raise typer.Exit(code=1)
        _session().anotar(s, comando, "vuelto atrás porque la web empeoró")
        raise typer.Exit(code=2)
    if not peor:
        _exito_echo("La web no ha empeorado.")
    if peor or avisos or resultado["avisos"]:
        raise typer.Exit(code=2)


def _confirmar(pregunta: str) -> None:
    if not _si(pregunta):
        _aviso_echo("Cancelado. No se ha cambiado nada.")
        raise typer.Exit(code=2)


# Los argumentos repiten los de `wie backup`: no se importan de `salva`, que puede
# estar a medio cargar cuando se lee este módulo.
@cache_app.command("status")
def estado_command(
    servidor: str = typer.Argument(None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config."),
    sitio: str = typer.Argument(None, help="Dominio del sitio; si falta, se pregunta."),
    identity: Path = typer.Option(None, "-i", "--identity", help="Clave privada SSH."),
    port: int = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535),
    as_json: bool = typer.Option(False, "--json", help="Salida JSON."),
) -> None:
    """Qué capas de caché tiene el sitio. Solo lectura."""
    with _session().abrir_sitio(
        servidor, sitio, identity, port, comando="cache status", as_json=as_json
    ) as s:
        capas, hallazgos = estado(s)
        if as_json:
            _session().emitir(
                "cache status", sitio=s.dominio, **capas, hallazgos=_para_json(hallazgos)
            )
        else:
            _mostrar_capas(s.dominio, capas)
            finding.mostrar(hallazgos)
        raise typer.Exit(code=finding.codigo(hallazgos))


@cache_app.command("flush")
def vaciar_command(
    servidor: str = typer.Argument(None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config."),
    sitio: str = typer.Argument(None, help="Dominio del sitio; si falta, se pregunta."),
    identity: Path = typer.Option(None, "-i", "--identity", help="Clave privada SSH."),
    port: int = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535),
    as_json: bool = typer.Option(False, "--json", help="Salida JSON; no vacía nada."),
    whole_server: bool = typer.Option(
        False, "--whole-server",
        help="Usa `wo clean --all`: " + _TODO_EL_SERVIDOR + ".",
    ),
) -> None:
    """Vacía las cachés de un solo sitio, con confirmación."""
    with _session().abrir_sitio(
        servidor, sitio, identity, port,
        comando="cache flush", as_json=as_json, escribe=not as_json,
    ) as s:
        if whole_server and not s.wordops:
            raise WieError(
                "--whole-server usa `wo clean --all` y este servidor no tiene WordOps: "
                "repite la orden sin esa opción."
            )
        capas, hallazgos, compartido = _mirar(s)
        if as_json:
            _session().emitir(
                "cache flush", sitio=s.dominio, **capas, hallazgos=_para_json(hallazgos)
            )
            raise typer.Exit(code=finding.codigo(hallazgos))
        lista = _a_vaciar(capas, compartido, root=s.root, todo_el_servidor=whole_server)
        _texto_echo(f"Cachés de {finding.limpio(s.dominio)}: {', '.join(lista)}")
        if whole_server:
            _aviso_echo(f"Atención: --whole-server {_TODO_EL_SERVIDOR}.")
        if capas["objetos"]["tipo"] == "otra":
            _aviso_echo("La caché de objetos es de otro plugin: wie no la vacía.")
        if compartido:
            _aviso_echo(
                "Las cachés de plugins y maquetadores no se vacían: vaciarían el Redis de todos "
                "los sitios."
            )
        finding.mostrar(hallazgos)
        if not _si("¿Vaciarlas? [s/n]"):
            _aviso_echo("Cancelado. No se ha vaciado nada.")
            raise typer.Exit(code=2)

        resultado = vaciar(s, todo_el_servidor=whole_server)
        hecho, avisos, portada = resultado["hecho"], resultado["avisos"], resultado["portada"]
        _mostrar_vaciado(resultado)
        if hecho:
            _session().anotar(s, "cache flush", f"vaciadas: {', '.join(hecho)}")
        if portada[:1] in ("2", "3"):
            _texto_echo(f"La portada responde {portada}.")
        if not hecho:
            _error_echo("Error: no se ha vaciado ninguna caché. Mira los avisos y vuelve a intentarlo.")
            raise typer.Exit(code=1)
        raise typer.Exit(code=2 if avisos else 0)


@cache_app.command("redis-enable")
def activar_redis_command(
    servidor: str = typer.Argument(None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config."),
    sitio: str = typer.Argument(None, help="Dominio del sitio; si falta, se pregunta."),
    identity: Path = typer.Option(None, "-i", "--identity", help="Clave privada SSH."),
    port: int = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535),
    as_json: bool = typer.Option(False, "--json", help="Salida JSON; no cambia nada."),
) -> None:
    """Activa la caché de objetos en Redis, con confirmación y una prueba real."""
    with _session().abrir_sitio(
        servidor, sitio, identity, port,
        comando="cache redis-enable", as_json=as_json, escribe=not as_json,
    ) as s:
        if s.permisos.get("redis") != "yes":
            raise WieError(_SIN_REDIS)
        claves = _mirar_redis(s)
        _exigir_dropin_propio(claves)
        if claves["carga"] != "yes":
            raise WieError(
                "WordPress no carga ni sin sus plugins: arréglalo antes de activar Redis. No he "
                "cambiado nada."
            )
        nuevo = _se_pone_el_dropin(claves)
        if nuevo and "dropin" not in claves:
            raise WieError(
                "la carpeta de contenido (WP_CONTENT_DIR) está fuera de la raíz del sitio: wie "
                "no puede apuntar el object-cache.php en su copia, y `wie undo` dejaría Redis "
                "activo sin su prefijo. No he cambiado nada."
            )
        if as_json:
            _session().emitir("cache redis-enable", sitio=s.dominio, **_datos_redis(claves))
            return
        _texto_echo(f"Activar Redis en {finding.limpio(s.dominio)}:")
        _texto_echo("  - guardar wp-config.php (`wie undo` lo repone)")
        if claves.get("prefijo") != "yes":
            _texto_echo(f"  - añadir en wp-config.php WP_REDIS_PREFIX «{_prefijo(s)}»")
        if claves.get("selectivo") != "yes":
            _texto_echo("  - añadir en wp-config.php WP_REDIS_SELECTIVE_FLUSH")
        _texto_echo("  - instalar y activar el plugin redis-cache")
        if nuevo:
            _texto_echo("  - copiar su object-cache.php en la carpeta de contenido")
        _texto_echo("  - probar la caché de objetos y vaciar las cachés de este sitio")
        if claves["objetos"] == "redis" and nuevo:
            _aviso_echo(
                "La caché de objetos está activa sin prefijo: la quito y la vuelvo a poner con "
                "el suyo. Si algo falla o se vuelve atrás, quedará desactivada."
            )
        elif claves["objetos"] == "redis":
            _aviso_echo(
                "La caché de objetos ya está activa: si la prueba falla, quedará desactivada."
            )
            if "dropin" not in claves:
                _aviso_echo(
                    "La carpeta de contenido está fuera de la raíz del sitio: en ese caso "
                    "object-cache.php se borrará sin copia, y `wie` no podrá volver a ponerlo."
                )
        _confirmar("¿Activar Redis? [s/n]")
        antes = snapshot.tomar(s)
        avisos: list[str] = []
        copia = _activar(s, claves, avisos)
        for aviso in avisos:
            _aviso_echo(aviso)
        _exito_echo("Redis activado: lo escrito en un proceso se lee desde otro.")
        _tras_cambiar(
            s, "cache redis-enable", "Redis activado", antes,
            lambda: _volver_atras(s, copia, claves, quitar=False), avisos,
        )


@cache_app.command("redis-disable")
def quitar_redis_command(
    servidor: str = typer.Argument(None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config."),
    sitio: str = typer.Argument(None, help="Dominio del sitio; si falta, se pregunta."),
    identity: Path = typer.Option(None, "-i", "--identity", help="Clave privada SSH."),
    port: int = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535),
    as_json: bool = typer.Option(False, "--json", help="Salida JSON; no cambia nada."),
) -> None:
    """Quita la caché de objetos en Redis, con confirmación."""
    with _session().abrir_sitio(
        servidor, sitio, identity, port,
        comando="cache redis-disable", as_json=as_json, escribe=not as_json,
    ) as s:
        claves = _mirar_redis(s)
        _exigir_dropin_propio(claves)
        if as_json:
            _session().emitir("cache redis-disable", sitio=s.dominio, **_datos_redis(claves))
            return
        carga = claves["carga"] == "yes"
        if claves["objetos"] == "no" and claves["plugin"] != "yes":
            _aviso_echo(
                "Redis no está activado en este sitio: no hay nada que quitar." if carga
                else "WordPress no carga: no veo object-cache.php de Redis y no sé si el plugin "
                "redis-cache está activo. No he cambiado nada."
            )
            raise typer.Exit(code=2)
        _texto_echo(f"Quitar Redis de {finding.limpio(s.dominio)}:")
        if claves["objetos"] == "redis":
            _texto_echo("  - vaciar las claves de este sitio en Redis y borrar object-cache.php")
        if claves["plugin"] == "yes":
            _texto_echo("  - desactivar el plugin redis-cache")
        elif not claves["plugin"]:
            _texto_echo("  - desactivar el plugin redis-cache, si está activo y WordPress carga")
        _texto_echo("  - vaciar las cachés de este sitio")
        _secundario_echo("Las constantes de wp-config.php no se borran.")
        if not carga:
            _aviso_echo(
                "WordPress no carga: no sé si Redis tiene prefijo ni si el plugin redis-cache "
                "está activo."
            )
        if claves["objetos"] == "redis":
            sin_copia = ""
            if not carga:
                sin_copia = "Si no puedo vaciar las claves de este sitio, "
            elif claves.get("prefijo") != "yes":
                sin_copia = "Redis no tiene prefijo y no puedo vaciar las claves de este sitio: "
            elif "dropin" not in claves:
                sin_copia = "La carpeta de contenido está fuera de la raíz del sitio: "
            if sin_copia:
                _aviso_echo(
                    f"{sin_copia}`wie undo` no repondrá la caché de objetos. Para volver a "
                    "activarla, `wie cache redis-enable`."
                )
        if claves["plugin"] != "no":
            nada = " (aquí no habrá nada que deshacer)" if claves["objetos"] == "no" else ""
            _secundario_echo(f"`wie undo` no vuelve a activar el plugin redis-cache{nada}.")
        _confirmar("¿Quitar Redis? [s/n]")
        antes = snapshot.tomar(s)
        copia, avisos = _desactivar(s, claves)
        for aviso in avisos:
            _aviso_echo(aviso)
        if claves["objetos"] == "redis":
            _exito_echo("Caché de objetos quitada de este sitio.")
        elif not avisos:
            _exito_echo("Plugin redis-cache desactivado.")
        _tras_cambiar(
            s, "cache redis-disable", "Redis quitado", antes,
            lambda: _reactivar(s, copia, claves), avisos,
        )
