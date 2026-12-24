"""Cachés de un solo sitio. Aquí está `wie cache`."""

from __future__ import annotations

import shlex
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

import typer

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
from wie.cli import _texto_echo, app
from wie import finding, snapshot  # módulos: pueden estar aún a medio importar
from wie.importar import _parse_claves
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

_PLUGINS = (
    "wp-rocket", "wp-super-cache", "w3-total-cache", "litespeed-cache", "wp-fastest-cache",
    "cache-enabler", "sg-cachepress", "breeze", "wp-optimize", "hummingbird", "autoptimize",
    "elementor",
)

# Solo sí o no: el prefijo puede salir de una clave secreta.
_OBJETOS_PHP = r"""<?php
echo 'WIE_JSON ' . wp_json_encode([
    'objetos' => (bool) wp_using_ext_object_cache(),
    'prefijo' => defined('WP_REDIS_PREFIX') && WP_REDIS_PREFIX !== '',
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
    script = f"D={shlex.quote(s.dominio)}\n" + _CAPAS_SCRIPT
    claves = _parse_claves(s.remoto.ok(script, "mirar las cachés"))
    if not {"objetos", "divi", "nginx", "paginas_redis"} <= claves.keys():
        raise WieError("no pude mirar las cachés del servidor: vuelve a intentarlo.")
    hallazgos: list[finding.Hallazgo] = []

    tipo = _TIPOS.get(claves["objetos"], "otra")
    activa = prefijo = None
    try:
        datos = _php(s, _OBJETOS_PHP)
    except WieError:
        datos = None
    if isinstance(datos, dict):
        activa, prefijo = bool(datos.get("objetos")), bool(datos.get("prefijo"))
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
    return capas, hallazgos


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
            limpios = [
                {clave: finding.limpio(valor) for clave, valor in asdict(h).items()}
                for h in hallazgos
            ]
            _session().emitir("cache status", sitio=s.dominio, **capas, hallazgos=limpios)
        else:
            _mostrar_capas(s.dominio, capas)
            finding.mostrar(hallazgos)
        raise typer.Exit(code=finding.codigo(hallazgos))
