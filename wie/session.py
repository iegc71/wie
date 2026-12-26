"""Abrir un sitio: conectar, encontrar su WordPress y cerrar la conexión."""

from __future__ import annotations

import json
import os
import shlex
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from functools import cached_property
from pathlib import Path

import typer

# wie.cli antes que el resto: importar, domain y salva se importan con él entre sí.
from wie.cli import (
    _SSH_TARGET_RE,
    _aviso_echo,
    _close_control_master,
    _error_echo,
    _parse_exportar_candidates,
    _preguntar,
    _secundario_echo,
    _ssh_options,
)
from wie import finding, sites
from wie.importar import (
    _DESCUBRIR_SCRIPT,
    _DOMINIO_RE,
    _WP_RAPIDO,
    _Remoto,
    _conectar,
    _detalle,
    _dominio_de,
    _dominio_de_url,
    _ip_del_servidor,
    _leer_sitio,
    _localizar_sitio,
)
from wie.importar import _ImportarError as WieError  # una sola clase de error
from wie.salva import _IDENTIDAD as IDENTIDAD
from wie.salva import _JSON as JSON
from wie.salva import _PUERTO as PUERTO
from wie.salva import _SERVIDOR as SERVIDOR
from wie.salva import _json as emitir

SITIO = typer.Argument(None, help="Dominio del sitio; si falta, se pregunta.")
# Segundos por orden al abrir en `--all`: WP-CLI se corta antes en el servidor.
_LIMITE_ABRIR = 75


@dataclass
class Sitio:
    """Un WordPress ya localizado en un servidor conectado."""

    remoto: _Remoto
    servidor: str
    dominio: str
    info: dict[str, str]  # de _INFO_SCRIPT: wp_version, home, home_dir, free_kb…
    permisos: dict[str, str]  # de _PERMISOS_SCRIPT: owner, me, sudo_root, wo, redis
    ip: str | None
    wordops: bool  # hay `wo` en el servidor
    root: bool  # se puede actuar como root (también si se entra como root)

    def php(self, codigo: str, *args: str, plugins: bool = False):
        """Ejecuta PHP con WP-CLI y devuelve el JSON de su línea `WIE_JSON `."""
        opciones = "" if plugins else _WP_RAPIDO
        orden = f"wpx eval-file - {shlex.join(args)} {opciones}"
        r = self.remoto.run(orden, entrada=codigo.encode())
        # Solo "\n": splitlines() también corta en U+0085 y U+2028, válidos dentro del JSON.
        lineas = r.stdout.split("\n")
        for linea in reversed(lineas):  # los plugins pueden imprimir otras cosas
            # La marca puede no abrir la línea: un BOM o texto sin salto delante.
            _, marca, datos = linea.partition("WIE_JSON ")
            if marca:
                try:
                    return json.loads(datos)
                except ValueError:
                    break  # cortada
        # Las líneas WIE_JSON llevan datos del sitio: no van en el mensaje.
        r.stdout = "\n".join(l for l in lineas if "WIE_JSON" not in l)
        r.stderr = "\n".join(l for l in r.stderr.split("\n") if "WIE_JSON" not in l)
        detalle = finding.limpio(_detalle(r))
        raise WieError(f"WordPress no respondió como se esperaba ({detalle}).")


def _es_multisitio(remoto: _Remoto) -> bool | None:
    """¿Es multisitio? None si no se puede saber."""
    if remoto.run(f"wpx core is-installed --network {_WP_RAPIDO}").returncode == 0:
        return True
    # Lo anterior también falla con la base de datos caída; la constante no la necesita.
    r = remoto.run(f"wpx config get MULTISITE --type=constant {_WP_RAPIDO}")
    if r.returncode == 0:
        lineas = r.stdout.splitlines()  # la última: antes puede haber avisos de PHP
        # WP-CLI 2.12 imprime `1` o vacío; la 3.0, `true` o `false`.
        valores = {"1": True, "true": True, "": False, "false": False}
        return valores.get(lineas[-1].strip().lower()) if lineas else None
    return False if "'MULTISITE' is not defined" in r.stderr + r.stdout else None


def anotar(s: Sitio, comando: str, resumen: str) -> None:
    """Apunta en `~/.wie/history.jsonl` un cambio ya hecho. Si no puede, avisa.

    `resumen` no lleva claves, correos ni nombres de usuarios.
    """
    linea = json.dumps(  # solo ASCII: ningún separador raro parte la línea
        {
            "fecha": datetime.now().isoformat(timespec="seconds"),
            "sitio": s.dominio,
            "comando": comando,
            "resumen": resumen,
        }
    )
    ruta = sites.carpeta() / "history.jsonl"
    try:
        sites.carpeta().mkdir(mode=0o700, exist_ok=True)
        descriptor = os.open(ruta, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "a", encoding="ascii", newline="\n") as f:
            f.write(linea + "\n")
    except OSError as exc:
        _aviso_echo(
            f"Aviso: el cambio está hecho, pero no pude apuntarlo en {ruta} ({exc.strerror or exc}).",
            err=True,
        )


def _sanear(mensaje: str) -> str:
    """`limpio` sin perder el final: corta a 300 y ahí suele ir qué hacer."""
    return "".join(finding.limpio(mensaje[i : i + 300]) for i in range(0, len(mensaje), 300))


def _sitio(
    remoto: _Remoto, servidor: str, dominio: str, permisos: dict, info: dict, ip: str | None
) -> Sitio:
    return Sitio(
        remoto=remoto,
        servidor=servidor,
        dominio=dominio,
        info=info,
        permisos=permisos,
        ip=ip,
        wordops=permisos.get("wo") == "yes",
        root=permisos.get("sudo_root") == "yes",
    )


@dataclass
class Acceso:
    """Un VPS ya conectado, aún sin sitio."""

    remoto: _Remoto  # sin sitio: cada sitio de `abrir` lleva el suyo
    servidor: str
    sitio: str | None  # el dominio pedido, ya validado
    identity: Path | None
    port: int | None
    opciones: list[str]  # de SSH: la misma conexión maestra para todos
    guardados: dict | None  # `sites.json`; None si está dañado

    @cached_property
    def ip(self) -> str | None:
        return _ip_del_servidor(self.servidor)

    def descubrir(self) -> list[dict]:
        """Todos los WordPress del servidor. `WieError` si no hay ninguno o se corta."""
        # Sin el corte a 100 `wp-config.php`: dejaría sitios sin mirar y sin avisar.
        todos = _DESCUBRIR_SCRIPT.replace(" | head -n 100", "")
        # También con sudo: sin él, un usuario puede ver solo parte de los sitios.
        con_sudo = f"sudo -n sh -c {shlex.quote(todos)} 2>/dev/null"
        salida = ""
        for orden in (todos, con_sudo):
            r = self.remoto.run(orden, como_dueno=False, sitio=False, timeout=300)
            if r.returncode == 255:  # una lista a medias dejaría sitios sin mirar
                raise WieError("se cortó la conexión con el servidor al buscar los sitios.")
            salida += f"{r.stdout}\n"
        candidatos = _parse_exportar_candidates(salida)
        if not candidatos:
            raise WieError(
                "no encontré ningún WordPress en el VPS (busqué en el home, /var/www y /home). "
                "Comprueba que [servidor] es el correcto y que entras con un usuario que pueda "
                "leer sus sitios."
            )
        return candidatos

    def abrir(self, candidato: dict) -> Sitio:
        """El `Sitio` de un candidato, sin preguntar nada ni guardarlo.

        Con la protección de `abrir_sitio`: WordPress no se ejecuta como root. Y con
        límite de tiempo: un sitio colgado no puede parar a los demás.
        """
        remoto = _Remoto(self.servidor, self.opciones)
        remoto.root, remoto.cfg = candidato["path"] or "", candidato["wp_config_path"] or ""
        permisos, info = _leer_sitio(remoto, sin_root=True, timeout=_LIMITE_ABRIR)
        dominio = _dominio_de(candidato) or _dominio_de_url(info.get("home", ""))
        if not dominio:
            raise WieError(
                "no sé su dominio: ni la ruta ni el `home` de WordPress lo dicen. Comprueba "
                "que su base de datos responde."
            )
        return _sitio(remoto, self.servidor, dominio, permisos, info, self.ip)


@contextmanager
def abrir_servidor(
    servidor: str | None,
    sitio: str | None,
    identity: Path | None,
    port: int | None,
    *,
    comando: str,
    as_json: bool,
) -> Iterator[Acceso]:
    """Pregunta el servidor si falta, conecta y cierra al salir.

    Si `servidor` es un dominio guardado, de ahí salen servidor, clave y puerto.
    Los `WieError`, también los del bloque `with`, salen como mensaje (o JSON)
    con código 1.
    """

    def fallar(mensaje: str):
        mensaje = _sanear(mensaje)  # puede llevar texto del servidor
        if as_json:
            emitir(comando, error=mensaje)
        else:
            _error_echo(f"Error: {mensaje}")
        raise typer.Exit(code=1)

    guardados = sites.leer()  # None: dañado, y ya se ha avisado
    nombre = (servidor or "").strip().lower()
    if guardados and "@" not in nombre and nombre in guardados:
        recordado = sites.conexion(nombre, guardados[nombre], identity, port)
        if recordado is None:
            _aviso_echo(
                f"Aviso: lo guardado de «{finding.limpio(nombre)}» no es válido (¿sigue estando "
                "la clave?); no lo uso.",
                err=True,
            )
        else:
            if sitio is not None and sitio.strip().lower() != nombre:
                # Ambiguo: se podría acabar escribiendo en el sitio que no es.
                fallar(
                    f"«{nombre}» es un sitio guardado y además has escrito «{sitio}». Usa "
                    f"`wie {comando} {nombre}` o `wie {comando} usuario@host {sitio}`."
                )
            servidor, identity, port = recordado
            sitio = nombre

    while not servidor or not _SSH_TARGET_RE.match(servidor):
        invalido = f"'{servidor}' no parece un destino SSH válido (usuario@IP o alias)."
        if as_json:
            fallar(invalido if servidor else "falta el argumento [servidor] (usuario@IP o alias).")
        if servidor:
            _error_echo(f"Error: {invalido}")
        try:
            servidor = _preguntar(
                "Acceso SSH al VPS (usuario@IP o alias; vacío para salir)", default="", show_default=False
            ).strip()
        except typer.Abort:
            servidor = ""
        if not servidor:
            raise typer.Exit(code=2)
    if identity is not None and not identity.expanduser().is_file():
        fallar(f"no existe el fichero de clave '{identity}'.")
    if sitio is not None:
        sitio = sitio.strip().lower()
        if not _DOMINIO_RE.match(sitio):
            fallar(f"'{sitio}' no parece un dominio válido (p. ej. ejemplo.com).")

    control = Path(tempfile.mkdtemp(prefix="wie-sitio-")) / "control"
    opciones = _ssh_options(identity, port, control)
    remoto = _Remoto(servidor, opciones)
    try:
        _secundario_echo(f"Conectando con {servidor} por SSH...", err=True)
        _conectar(servidor, opciones, identity, port, reintentar=not as_json)
        yield Acceso(remoto, servidor, sitio, identity, port, opciones, guardados)
    except WieError as exc:
        fallar(str(exc))
    except typer.Abort:
        _aviso_echo("Cancelado.")
        raise typer.Exit(code=2) from None
    finally:
        _close_control_master(control, servidor)


@contextmanager
def abrir_sitio(
    servidor: str | None,
    sitio: str | None,
    identity: Path | None,
    port: int | None,
    *,
    comando: str,
    as_json: bool,
    escribe: bool = False,
) -> Iterator[Sitio]:
    """Pregunta lo que falte, conecta, localiza el WordPress y cierra al salir.

    Si `servidor` es un dominio guardado, de ahí salen servidor, clave y puerto.
    El sitio abierto se guarda. Los `WieError`, también los del bloque `with`,
    salen como mensaje (o JSON) con código 1. Con `escribe=True` se niega a
    abrir un multisitio. WordPress nunca se ejecuta como root: entrando así va
    como el dueño del sitio, y si este tiene uid 0 no se abre.
    """
    with abrir_servidor(
        servidor, sitio, identity, port, comando=comando, as_json=as_json
    ) as acceso:
        remoto, servidor = acceso.remoto, acceso.servidor
        localizado = _localizar_sitio(
            remoto, acceso.sitio, as_json, exigir_escritura=escribe, verbo="Trabajar", sin_root=True
        )
        if localizado is None:
            _aviso_echo("Sin sitio: no se ha cambiado nada.")
            raise typer.Exit(code=2)
        dominio, permisos, info = localizado
        multisitio = _es_multisitio(remoto)
        if multisitio:
            if escribe:
                raise WieError("wie no modifica instalaciones multisitio.")
            _aviso_echo("Es una instalación multisitio: wie puede mirarla, no modificarla.", err=True)
        elif multisitio is None:
            if escribe:
                raise WieError(
                    "no pude saber si es una instalación multisitio, así que no modifico nada. "
                    "Comprueba en el servidor que WP-CLI lee su wp-config.php: "
                    "`wp config get MULTISITE --type=constant`."
                )
            _aviso_echo("No pude saber si es una instalación multisitio.", err=True)
        abierto = _sitio(remoto, servidor, dominio, permisos, info, acceso.ip)
        if acceso.guardados is not None:
            sites.recordar(dominio, servidor, acceso.identity, acceso.port)
        yield abierto
