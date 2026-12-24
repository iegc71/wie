"""Cachés de un solo sitio. Aquí está `wie cache`."""

from __future__ import annotations

import shlex
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import typer

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
from wie.cli import _aviso_echo, _error_echo, _exito_echo, _texto_echo, app
from wie import finding, snapshot  # módulos: pueden estar aún a medio importar
from wie.importar import _WP_RAPIDO, _parse_claves, _si, _vaciar_objetos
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

# Segundos para recorrer la caché de nginx o para `wo clean`.
_LIMITE_SERVIDOR = 300

_TODO_EL_SERVIDOR = "vacía Redis y nginx de TODOS los sitios y aplicaciones de este servidor"

_SIN_PURGAR = (
    "No he vaciado las cachés de plugins y maquetadores: algunos vaciarían el Redis de todos "
    "los sitios, porque este no tiene un prefijo propio con vaciado selectivo. Pon "
    "WP_REDIS_PREFIX y WP_REDIS_SELECTIVE_FLUSH en su wp-config.php."
)

# Lo que se avisa cuando `_vaciar_objetos` no ha podido vaciar.
_SIN_VACIAR = {
    "sin_prefijo": "Redis no tiene prefijo: no he vaciado la caché de objetos, porque vaciaría "
    "las de otros sitios. Pon un WP_REDIS_PREFIX propio en su wp-config.php.",
    "ajena": "La caché de objetos es de otro plugin (object-cache.php): no la he vaciado. "
    "Vacíala desde ese plugin.",
    "fallo": "No he podido vaciar la caché de objetos: comprueba en el servidor que Redis "
    "responde y que WordPress carga.",
}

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


def _purgar_plugins(s: Sitio, hecho: list[str], avisos: list[str]) -> None:
    """Los mensajes de cada fallo se descartan: pueden llevar el prefijo de Redis."""
    try:
        datos = _php(s, _PURGAR_PHP, plugins=True)
        if isinstance(datos, dict) and datos.get("redis_compartido") is True:
            avisos.append(_SIN_PURGAR)
            return
        if not (
            isinstance(datos, dict)
            and isinstance(datos.get("hecho"), list)
            and isinstance(datos.get("fallos"), dict)
        ):
            raise WieError("WordPress no respondió como se esperaba.")
    except WieError as exc:
        avisos.append(f"No he podido vaciar las cachés de plugins y maquetadores: {exc}")
        return
    for nombre, visible in _PLUGINS.items():
        if nombre in datos["fallos"]:
            avisos.append(f"{visible} ha fallado al vaciar su caché: vacíala desde WordPress.")
        elif nombre in datos["hecho"]:
            hecho.append(visible)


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
    try:
        r = s.remoto.como_root(dominio + _PAGINAS_SCRIPT, timeout=_LIMITE_SERVIDOR)
        claves = _parse_claves(r.stdout)
    except WieError:
        claves = {}
    nginx, redis = claves.get("nginx", ""), claves.get("paginas_redis", "")
    if nginx.isdecimal():
        hecho.append(f"nginx: {nginx} {'página' if nginx == '1' else 'páginas'}")
    if redis.isdecimal():
        hecho.append(f"páginas en Redis: {redis}")
    falta_nginx = nginx != "no" and not nginx.isdecimal()
    falta_redis = redis != "no" and not redis.isdecimal()
    if falta_nginx or falta_redis:
        avisos.append(
            "No he podido vaciar las páginas guardadas. "
            + _a_mano(s.dominio, nginx=falta_nginx, redis=falta_redis)
        )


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
    _purgar_plugins(s, hecho, avisos)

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

    # Con límite: un object-cache.php en bucle no contesta nunca.
    remoto = SimpleNamespace(run=lambda script: snapshot._wp(s, script))
    try:
        objetos = _vaciar_objetos(remoto, s.dominio, poner_prefijo)
    except WieError:
        objetos = "fallo"
    if objetos == "vaciada":
        hecho.append("Redis")
    elif objetos == "prefijo_nuevo":
        hecho.append("Redis (prefijo nuevo en wp-config.php)")
    elif objetos != "sin_persistente":
        avisos.append(_SIN_VACIAR.get(objetos, _SIN_VACIAR["fallo"]))

    if not todo_el_servidor:
        _vaciar_paginas(s, hecho, avisos)
    elif _vaciar_servidor(s, hecho, avisos):
        # Redis se ha vaciado entero: la caché de objetos ya no queda pendiente.
        avisos = [a for a in avisos if a != _SIN_VACIAR["sin_prefijo"]]

    paginas = snapshot.tomar(s, [f"{snapshot._casa(s)}/"]).paginas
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
        if hecho:
            _exito_echo("  ".join(f"✓ {nombre}" for nombre in hecho))
            _session().anotar(s, "cache flush", f"vaciadas: {', '.join(hecho)}")
        for aviso in avisos:
            _aviso_echo(aviso)
        if portada[:1] in ("2", "3"):
            _texto_echo(f"La portada responde {portada}.")
        if not hecho:
            _error_echo("Error: no se ha vaciado ninguna caché. Mira los avisos y vuelve a intentarlo.")
            raise typer.Exit(code=1)
        raise typer.Exit(code=2 if avisos else 0)
