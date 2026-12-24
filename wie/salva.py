"""`wie backup`: salvas diarias, semanales y mensuales de los sitios del VPS.

El trabajo lo hace `wie/servidor/wie_salva.py`, que se instala en el VPS y
corre allí como root (con un temporizador de systemd para la salva diaria).
Aquí solo están las preguntas, la instalación y las llamadas por SSH.

Antes de cualquier cambio se muestra lo que se va a hacer y se confirma.
La clave que cifra las salvas se guarda en el VPS y en el llavero de tu
sistema, y nunca se muestra.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import subprocess
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from wie import plataforma
from wie.cli import (
    _SSH_TARGET_RE,
    _aviso_echo,
    _close_control_master,
    _error_echo,
    _exito_echo,
    _parse_exportar_candidates,
    _preguntar,
    _secundario_echo,
    _ssh_options,
    _texto_echo,
    app,
)
from wie.importar import _DESCUBRIR_SCRIPT, _ImportarError, _conectar, _humano, _si

_PROGRAMA_LOCAL = Path(__file__).parent / "servidor" / "wie_salva.py"
_PROGRAMA = "/usr/local/sbin/wie-salva"
_PYTHON = "/usr/bin/python3"
_WEB = "/var/www"
_LLAVERO = "wie-salvas"
_HORA_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_CLAVE_RE = re.compile(r"^[0-9a-f]{64}$")

salva_app = typer.Typer(
    help="Salvas programadas de los sitios del VPS y restauración por fecha.",
    no_args_is_help=True,
)
app.add_typer(salva_app, name="backup")
app.add_typer(salva_app, name="salva", hidden=True)


class _SalvaError(Exception):
    """El mensaje dice qué ha pasado y qué hacer."""


# ---------------------------------------------------------------------------
# Conexión y llamadas al programa del VPS
# ---------------------------------------------------------------------------


class _Vps:
    def __init__(self, servidor: str, ssh_opts: list[str]) -> None:
        self.servidor = servidor
        self.ssh_opts = ssh_opts

    def ssh(self, remoto: str, *, entrada: bytes = b"", ver_avisos: bool = False) -> subprocess.CompletedProcess:
        """Ejecuta `remoto`. Con `ver_avisos`, el progreso del VPS se ve en directo."""
        return subprocess.run(
            ["ssh", *self.ssh_opts, "--", self.servidor, remoto],
            input=entrada,
            stdout=subprocess.PIPE,
            stderr=None if ver_avisos else subprocess.PIPE,
            check=False,
        )

    def _respuesta(self, r: subprocess.CompletedProcess) -> dict:
        try:
            datos = json.loads(r.stdout.decode("utf-8", "replace").strip().splitlines()[-1])
        except (ValueError, IndexError):
            detalle = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            raise _SalvaError(
                "el VPS no respondió como se esperaba"
                + (f" ({detalle[-1]})" if detalle else f" (código {r.returncode})")
                + "."
            ) from None
        if "error" in datos and r.returncode != 0:
            raise _SalvaError(datos["error"])
        return datos

    def programa(self, *args: str, entrada: bytes = b"", ver_avisos: bool = True) -> dict:
        """Llama al programa instalado en el VPS."""
        remoto = f"sudo -n {_PYTHON} {shlex.quote(_PROGRAMA)} {shlex.join(args)}"
        return self._respuesta(self.ssh(remoto, entrada=entrada, ver_avisos=ver_avisos))

    def sin_instalar(self, *args: str) -> dict:
        """Ejecuta el programa sin copiarlo al VPS (solo para órdenes de lectura)."""
        remoto = f"sudo -n {_PYTHON} - {shlex.join(args)}"
        return self._respuesta(self.ssh(remoto, entrada=_programa_local()))

    def huella_instalada(self) -> str:
        r = self.ssh(f"sudo -n sha256sum {shlex.quote(_PROGRAMA)} 2>/dev/null || true")
        return r.stdout.decode().split()[0] if r.stdout.strip() else ""

    def instalar_programa(self) -> None:
        temporal = shlex.quote(_PROGRAMA + ".nuevo")
        orden = (
            f"mkdir -p {shlex.quote(str(Path(_PROGRAMA).parent))} && cat > {temporal} "
            f"&& chmod 755 {temporal} && mv {temporal} {shlex.quote(_PROGRAMA)}"
        )
        r = self.ssh(f"sudo -n sh -c {shlex.quote(orden)}", entrada=_programa_local())
        if r.returncode != 0:
            raise _SalvaError(f"no pude instalar el programa en {_PROGRAMA}.")

    def exigir_instalado(self, *, vacia_caches: bool = False) -> None:
        """Con `vacia_caches`, otra versión del programa no vale: las órdenes que acaban
        vaciando cachés con la antigua borran Redis y nginx de todos los sitios."""
        huella = self.huella_instalada()
        if not huella:
            raise _SalvaError("las salvas no están configuradas en este VPS: ejecuta antes `wie backup schedule`.")
        if huella != hashlib.sha256(_programa_local()).hexdigest():
            if vacia_caches:
                raise _SalvaError(
                    "el VPS tiene otra versión del programa de salvas, que puede vaciar Redis y "
                    "nginx de todos los sitios: no se ha tocado nada. Ejecuta antes "
                    "`wie backup schedule` sin `--json`, que la actualiza, y repite esta orden."
                )
            _aviso_echo(
                "El VPS tiene otra versión del programa de salvas; `wie backup schedule` la actualiza.",
                err=True,
            )


@contextmanager
def _sesion(servidor: str | None, identity: Path | None, port: int | None, comando: str, as_json: bool):
    """Conecta, comprueba sudo y convierte los fallos en mensajes (o JSON)."""

    def fallar(mensaje: str):
        if as_json:
            typer.echo(json.dumps({"command": comando, "error": mensaje}, ensure_ascii=False, indent=2))
        else:
            _error_echo(f"Error: {mensaje}")
        raise typer.Exit(code=1)

    while not servidor or not _SSH_TARGET_RE.match(servidor):
        if as_json:
            fallar("falta el acceso SSH al VPS (usuario@IP o alias) o no es válido.")
        if servidor:
            _error_echo(f"Error: '{servidor}' no parece un destino SSH válido (usuario@IP o alias).")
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

    control = Path(tempfile.mkdtemp(prefix="wie-salva-")) / "control"
    opciones = _ssh_options(identity, port, control)
    try:
        _secundario_echo(f"Conectando con {servidor} por SSH...", err=True)
        _conectar(servidor, opciones, identity, port)
        vps = _Vps(servidor, opciones)
        if vps.ssh("sudo -n true").returncode != 0:
            fallar("el usuario SSH necesita sudo sin contraseña (o entra como root).")
        yield vps
    except (_SalvaError, _ImportarError) as exc:
        fallar(str(exc))
    except typer.Abort:
        _aviso_echo("Cancelado.")
        raise typer.Exit(code=2) from None
    finally:
        _close_control_master(control, servidor)


def _json(comando: str, **datos) -> None:
    typer.echo(json.dumps({"command": comando, **datos}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------------------
# Llavero del sistema
# ---------------------------------------------------------------------------


def _guardar_en_llavero(servidor: str, clave: str) -> bool:
    return bool(_CLAVE_RE.match(clave)) and plataforma.llavero_guardar(_LLAVERO, servidor, clave)


def _leer_del_llavero(servidor: str) -> str:
    clave = plataforma.llavero_leer(_LLAVERO, servidor)
    return clave if _CLAVE_RE.match(clave) else ""


def _programa_local() -> bytes:
    """El programa del VPS, siempre con finales de línea de Unix."""
    return _PROGRAMA_LOCAL.read_bytes().replace(b"\r\n", b"\n")


# ---------------------------------------------------------------------------
# Sitios, selección y ubicación
# ---------------------------------------------------------------------------


def _sitios_del_vps(vps: _Vps) -> tuple[list[dict], list[str]]:
    """(sitios WordPress, carpetas de dominios que no lo son)."""
    r = vps.ssh(f"sudo -n sh -c {shlex.quote(_DESCUBRIR_SCRIPT)}")
    sitios: list[dict] = []
    nombres: set[str] = set()
    for c in _parse_exportar_candidates(r.stdout.decode("utf-8", "replace")):
        raiz = c["path"] or ""
        if "/.wie-" in raiz:
            continue
        base = re.sub(r"[^A-Za-z0-9._-]", "-", c["domain"] or Path(raiz).name).strip("-.") or "sitio"
        nombre, n = base, 2
        while nombre in nombres:
            nombre, n = f"{base}-{n}", n + 1
        nombres.add(nombre)
        sitios.append(
            {"nombre": nombre, "raiz": raiz, "config": c["wp_config_path"], "wordpress": c["wordpress_version"]}
        )
    sitios.sort(key=lambda s: s["nombre"])
    listado = vps.ssh(f"sudo -n sh -c {shlex.quote(f'ls -1 {shlex.quote(_WEB)} 2>/dev/null')}")
    otros = sorted(
        d for d in listado.stdout.decode("utf-8", "replace").split()
        if "." in d and not d.startswith(".") and d not in nombres
    )
    return sitios, otros


def _parse_seleccion(texto: str, total: int) -> list[int] | None:
    """«1,3», «1 2» o «todos» → índices desde 0; None si no es válido."""
    texto = texto.strip().lower()
    if texto in {"todos", "todo", "all"}:
        return list(range(total))
    partes = [p for p in re.split(r"[,\s]+", texto) if p]
    if not partes or not all(p.isdigit() and 1 <= int(p) <= total for p in partes):
        return None
    return sorted({int(p) - 1 for p in partes})


def _fecha_corta(iso: str | None) -> str:
    if not iso:
        return "nunca"
    return datetime.fromisoformat(iso).strftime("%Y-%m-%d %H:%M")


def _elegir_sitios(sitios: list[dict], otros: list[str], info: dict, pedidos: list[str]) -> list[dict] | None:
    programados = info.get("sitios", {})
    _texto_echo("Sitios en el VPS:")
    for i, s in enumerate(sitios, 1):
        extra = f"  WordPress {s['wordpress'] or ''}".rstrip()
        actual = programados.get(s["nombre"])
        if actual and actual.get("activo", True):
            extra += f"  · ya programado (última salva: {_fecha_corta(actual.get('ultima'))})"
        typer.echo(f"  {i}. {s['nombre']}{extra}")
    for nombre in otros:
        _secundario_echo(f"  -  {nombre}  no incluido: no es WordPress")
    activos = {n for n, s in programados.items() if s.get("activo", True)}
    for nombre in sorted(activos - {s["nombre"] for s in sitios}):
        _secundario_echo(
            f"  -  {nombre}  programado, pero no encuentro su WordPress: con «--site {nombre}» "
            "solo se actualiza el programa"
        )
    if pedidos:
        por_nombre = {s["nombre"]: s for s in sitios}
        faltan = [p for p in pedidos if p not in por_nombre]
        if faltan:
            raise _SalvaError(f"no encontré estos sitios WordPress: {', '.join(faltan)}.")
        return [por_nombre[p] for p in pedidos]
    while True:
        texto = _preguntar(
            "¿Qué sitios quieres salvar? (números separados por comas, «todos», o vacío para salir)",
            default="", show_default=False,
        )
        if not texto.strip():
            return None
        indices = _parse_seleccion(texto, len(sitios))
        if indices is not None:
            return [sitios[i] for i in indices]
        _error_echo("Error: escribe números de la lista, p. ej. 1,2, o «todos».")


def _opciones_destino(volumenes: dict, actual: str | None) -> list[tuple[str, str]]:
    """(ruta, descripción) en el orden en que se ofrecen; la primera es la recomendada."""
    opciones: list[tuple[str, str]] = []
    aparte = sorted(
        (v for v in volumenes["volumenes"] if not v["de_los_sitios"] and v["montaje"] != "/"),
        key=lambda v: v["libre"], reverse=True,
    )
    if actual:
        opciones.append((actual, "la ubicación actual"))
    for v in aparte:
        ruta = v["montaje"].rstrip("/") + "/wie-salvas"
        if ruta != actual:
            opciones.append((ruta, f"otro volumen ({v['dispositivo']}), {_humano(v['libre'])} libres"))
    predeterminado = volumenes["predeterminado"]
    if predeterminado != actual:
        opciones.append(
            (predeterminado,
             f"mismo disco que los sitios, {_humano(volumenes['libre_predeterminado'])} libres (predeterminado)")
        )
    return opciones


def _elegir_destino(volumenes: dict, actual: str | None) -> str | None:
    opciones = _opciones_destino(volumenes, actual)
    for disco in volumenes.get("sin_montar", []):
        _secundario_echo(
            f"Hay un disco sin montar ({disco['nombre']}, {disco['tamano']}). "
            "Si quieres usarlo, móntalo tú primero: wie no formatea ni monta nada."
        )
    _texto_echo("¿Dónde guardo las salvas?")
    for i, (ruta, descripcion) in enumerate(opciones, 1):
        typer.echo(f"  {i}. {ruta}  — {descripcion}" + ("  ← recomendado" if i == 1 else ""))
    typer.echo(f"  {len(opciones) + 1}. Otra ruta")
    while True:
        texto = _preguntar("Elige una opción", default="1").strip()
        if texto.isdigit() and 1 <= int(texto) <= len(opciones):
            return opciones[int(texto) - 1][0]
        if texto == str(len(opciones) + 1):
            ruta = _preguntar("Ruta absoluta en el VPS (vacío para volver)", default="", show_default=False).strip()
            if ruta.startswith("/"):
                return ruta
            if ruta:
                _error_echo("Error: la ruta debe empezar por /.")
            continue
        _error_echo("Error: elige un número de la lista.")


def _mismo_disco(vps: _Vps, destino: str) -> bool:
    """¿El destino (o su carpeta existente más cercana) está en el disco de los sitios?"""
    orden = (
        f"d={shlex.quote(destino)}; while [ ! -e \"$d\" ]; do d=$(dirname \"$d\"); done; "
        f"stat -L -c %d {shlex.quote(_WEB)} \"$d\""
    )
    r = vps.ssh(f"sudo -n sh -c {shlex.quote(orden)}")
    discos = r.stdout.decode(errors="replace").split()
    return len(discos) == 2 and discos[0] == discos[1]


def _pedir_hora(actual: str, zona: str) -> str:
    while True:
        hora = _preguntar(f"¿A qué hora se hace la salva diaria? (hora del servidor, {zona})", default=actual).strip()
        if _HORA_RE.match(hora):
            return hora
        _error_echo("Error: usa el formato HH:MM, p. ej. 03:00.")


def _mostrar_resultados(resultados: list[dict]) -> bool:
    bien = True
    for r in resultados:
        if r.get("error"):
            bien = False
            _error_echo(f"Error en {r['sitio']}: {r['error']}")
            continue
        _exito_echo(
            f"{r['sitio']}: salva hecha ({r['ficheros']} ficheros y la base de datos, "
            f"{_humano(r['bytes'])}; ocupa {_humano(r['nuevo'])} nuevos)."
        )
        if r.get("aviso"):
            bien = False
            _aviso_echo(f"{r['sitio']}: {r['aviso']}.")
    return bien


# ---------------------------------------------------------------------------
# Comandos
# ---------------------------------------------------------------------------

_SERVIDOR = typer.Argument(None, help="Acceso SSH al VPS: usuario@IP o alias de ~/.ssh/config.")
_IDENTIDAD = typer.Option(None, "-i", "--identity", help="Clave privada SSH.")
_PUERTO = typer.Option(None, "-p", "--port", help="Puerto SSH.", min=1, max=65535)
_JSON = typer.Option(False, "--json", help="Salida JSON; en órdenes que cambian algo, solo el plan.")


def _configurar(vps: _Vps, datos: dict) -> dict:
    """Guarda la configuración en el VPS y una copia de la clave en el llavero."""
    try:
        hecho = vps.programa("configurar", entrada=json.dumps(datos).encode())
    except _SalvaError as exc:
        clave = _leer_del_llavero(vps.servidor)
        if "falta la clave" not in str(exc) or not clave:
            raise
        _aviso_echo(str(exc))
        if not _si("Tengo la clave de este VPS en el llavero. ¿Usarla? [s/n]", default="s"):
            raise
        hecho = vps.programa("configurar", entrada=json.dumps({**datos, "clave": clave}).encode())
    _exito_echo(f"Programado: cada día a las {hecho['hora']}, en {hecho['destino']}.")

    if _guardar_en_llavero(vps.servidor, vps.programa("clave")["clave"]):
        _exito_echo(
            f"Clave de las salvas guardada en {plataforma.nombre_llavero()} "
            f"(«{_LLAVERO}», cuenta {vps.servidor})."
        )
    else:
        _aviso_echo(
            "No pude guardar la clave en un llavero de este equipo. Guarda tú una copia: en el "
            "VPS, `sudo cat /etc/wie/salvas.key`. Sin ella las salvas no se abren."
        )
    return hecho


def _actualizar_programa(vps: _Vps, info: dict, destino: str | None, hora: str | None) -> None:
    """Instala el programa sin cambiar qué se salva, cuando no aparece el WordPress.

    Una restauración a medias deja la raíz sin él, y `recover` necesita el programa nuevo.
    """
    actual = info["destino"]
    if destino and destino.rstrip("/") != actual.rstrip("/"):
        raise _SalvaError("sin el WordPress de los sitios no se mueven las salvas: repite sin --dest.")
    hora = hora or info.get("hora") or "03:00"
    if not _HORA_RE.match(hora):
        raise _SalvaError("la hora debe tener el formato HH:MM.")
    programados = [n for n, s in info["sitios"].items() if s.get("activo", True)]
    _aviso_echo(
        "No encuentro el WordPress (una restauración a medias deja la carpeta sin él): solo se "
        "actualiza el programa de salvas."
    )
    _texto_echo("Resumen:")
    typer.echo(f"  Sitios programados: {', '.join(sorted(programados)) or 'ninguno'} (no cambian)")
    typer.echo(f"  Ubicación:          {actual}")
    typer.echo(f"  Cuándo:             cada día a las {hora}")
    if not _si("¿Actualizar el programa de salvas en el VPS? [s/n]"):
        _aviso_echo("Cancelado: no se ha cambiado nada en el VPS.")
        raise typer.Exit(code=2)

    _secundario_echo("Instalando...")
    vps.instalar_programa()
    vps.programa("instalar-restic")
    _configurar(vps, {"sitios": [], "destino": actual, "hora": hora, "mover": False})
    _secundario_echo(
        "Si una restauración quedó a medias: `wie backup recover <servidor> <sitio>`."
    )


@salva_app.command("programar", hidden=True)
@salva_app.command("schedule")
def programar(
    servidor: str | None = _SERVIDOR,
    identity: Path | None = _IDENTIDAD,
    port: int | None = _PUERTO,
    sitio: list[str] = typer.Option([], "--site", "--sitio", help="Sitio a salvar (repetible); si falta, se pregunta."),
    destino: str | None = typer.Option(None, "--dest", "--destino", help="Carpeta del VPS para las salvas."),
    hora: str | None = typer.Option(None, "--time", "--hora", help="Hora de la salva diaria (HH:MM, hora del servidor)."),
    as_json: bool = _JSON,
) -> None:
    """Elige los sitios y programa su salva diaria (7 diarias, 4 semanales y 4 mensuales)."""
    with _sesion(servidor, identity, port, "salva programar", as_json) as vps:
        if not as_json:
            _secundario_echo("Mirando los sitios y los volúmenes del VPS (solo lectura)...")
        sitios, otros = _sitios_del_vps(vps)
        info = vps.sin_instalar("info")
        programados = info.get("sitios", {})
        if not sitios and not programados:
            raise _SalvaError("no encontré ningún WordPress en el VPS.")
        volumenes = vps.sin_instalar("volumenes")
        actual = info.get("destino")
        if as_json:
            _json(
                "salva programar", mode="plan", sitios=sitios, no_wordpress=otros,
                programados=sorted(info.get("sitios", {})), destino_actual=actual,
                destinos=[{"ruta": r, "descripcion": d} for r, d in _opciones_destino(volumenes, actual)],
            )
            return

        encontrados = {s["nombre"] for s in sitios}
        # Los que ya están programados se conservan aunque ahora no se encuentren.
        pedidos = [p for p in sitio if p in encontrados or p not in programados]
        if programados and not pedidos and (sitio or not sitios):
            _actualizar_programa(vps, info, destino, hora)
            return
        elegidos = _elegir_sitios(sitios, otros, info, pedidos)
        if not elegidos:
            _aviso_echo("Sin selección: no se ha cambiado nada.")
            raise typer.Exit(code=2)
        destino = destino or _elegir_destino(volumenes, actual)
        mover = False
        if actual and destino.rstrip("/") != actual.rstrip("/"):
            mover = _si(
                f"Ya hay salvas en {actual}. ¿Moverlas a {destino}? (n = empezar de cero y dejarlas allí) [s/n]",
                default="s",
            )
        if hora is None:
            hora = _pedir_hora(info.get("hora") or "03:00", volumenes.get("zona", ""))
        elif not _HORA_RE.match(hora):
            raise _SalvaError("la hora debe tener el formato HH:MM.")

        todos = sorted(set(info.get("sitios", {})) | {s["nombre"] for s in elegidos})
        _texto_echo("Resumen:")
        typer.echo(f"  Sitios programados: {', '.join(todos)}")
        typer.echo(f"  Ubicación:          {destino}" + ("  (se mueven las salvas)" if mover else ""))
        typer.echo(f"  Cuándo:             cada día a las {hora} ({volumenes.get('zona', '')})")
        typer.echo("  Se conservan:       7 diarias, 4 semanales y 4 mensuales por sitio")
        _secundario_echo(
            "No se salvan updraft/, cache/, et-cache/ ni debug.log. Se instalan en el VPS "
            "wie-salva, restic y un temporizador de systemd."
        )
        if _mismo_disco(vps, destino):
            _aviso_echo("Las salvas quedarán en el mismo disco que los sitios: no protegen si falla ese disco.")
        _aviso_echo("Están dentro del VPS: no protegen si pierdes el servidor (copia fuera: próxima fase).")
        if not _si("¿Aplicar estos cambios en el VPS? [s/n]"):
            _aviso_echo("Cancelado: no se ha cambiado nada en el VPS.")
            raise typer.Exit(code=2)

        _secundario_echo("Instalando...")
        vps.instalar_programa()
        vps.programa("instalar-restic")
        datos = {
            "sitios": [{k: s[k] for k in ("nombre", "raiz", "config")} for s in elegidos],
            "destino": destino, "hora": hora, "mover": mover,
        }
        hecho = _configurar(vps, datos)

        ya = {n for n, s in info.get("sitios", {}).items() if s.get("salva_de_hoy")}
        pendientes = [s["nombre"] for s in elegidos if s["nombre"] not in ya or destino != actual and not mover]
        bien = True
        if pendientes:
            _texto_echo("Haciendo la primera salva (puede tardar unos minutos)...")
            args = [a for n in pendientes for a in ("--sitio", n)]
            bien = _mostrar_resultados(vps.programa("salvar", *args)["resultados"])
        else:
            _secundario_echo("Esos sitios ya tienen salva de hoy: no se repite.")

        if hecho.get("movidos") and _si(
            f"Las salvas están copiadas y verificadas. ¿Borrar las de la ubicación anterior ({hecho['anterior']})? [s/n]"
        ):
            vps.programa("borrar-antiguas", "--ruta", hecho["anterior"])
            _exito_echo("Ubicación anterior borrada.")
        if not bien:
            raise typer.Exit(code=1)


def _args_sitio(sitio: str | None) -> list[str]:
    return ["--sitio", sitio] if sitio else []


_SITIO = typer.Argument(None, help="Dominio del sitio; si falta, todos o se pregunta.")


@salva_app.command("ahora", hidden=True)
@salva_app.command("now")
def ahora(
    servidor: str | None = _SERVIDOR, sitio: str | None = _SITIO,
    identity: Path | None = _IDENTIDAD, port: int | None = _PUERTO, as_json: bool = _JSON,
) -> None:
    """Hace una salva en el momento (cuenta como la diaria de hoy)."""
    with _sesion(servidor, identity, port, "salva ahora", as_json) as vps:
        vps.exigir_instalado()
        if as_json:
            info = vps.sin_instalar("info")
            activos = sorted(n for n, s in info.get("sitios", {}).items() if s.get("activo", True))
            _json("salva ahora", mode="plan", sitios=[sitio] if sitio else activos)
            return
        _texto_echo("Salvando (puede tardar unos minutos)...")
        if not _mostrar_resultados(vps.programa("salvar", *_args_sitio(sitio))["resultados"]):
            raise typer.Exit(code=1)


def _tabla_de(sitio: dict, numerada: bool = False) -> None:
    tabla = Table(title=f"{sitio['sitio']}  (ocupa {_humano(sitio['ocupa'])})", title_justify="left")
    if numerada:
        tabla.add_column("#", justify="right")
    for columna in ("Fecha", "Tipo", "Tamaño", "Caduca"):
        tabla.add_column(columna)
    for i, s in enumerate(sitio["salvas"], 1):
        fila = [
            _fecha_corta(s["fecha"]), s["tipo"],
            _humano(s["bytes"]) if s["bytes"] else "?", s["caduca"] or "",
        ]
        tabla.add_row(*([str(i)] if numerada else []), *fila)
    Console().print(tabla)


@salva_app.command("lista", hidden=True)
@salva_app.command("list")
def lista(
    servidor: str | None = _SERVIDOR, sitio: str | None = _SITIO,
    identity: Path | None = _IDENTIDAD, port: int | None = _PUERTO, as_json: bool = _JSON,
) -> None:
    """Muestra las salvas disponibles por fecha."""
    with _sesion(servidor, identity, port, "salva lista", as_json) as vps:
        vps.exigir_instalado()
        datos = vps.programa("lista", *_args_sitio(sitio))
        if as_json:
            _json("salva lista", **datos)
        else:
            _secundario_echo(f"Ubicación: {datos['destino']}")
            for s in datos["sitios"]:
                _tabla_de(s)
                if not s["activo"]:
                    _secundario_echo(f"{s['sitio']}: ya no está programado; sus salvas se conservan.")
                if s["a_medias"]:
                    _error_echo(f"{s['sitio']}: hay una restauración a medias; ejecuta `wie backup recover`.")
        if not any(s["salvas"] for s in datos["sitios"]):
            raise typer.Exit(code=2)


@salva_app.command("estado", hidden=True)
@salva_app.command("status")
def estado(
    servidor: str | None = _SERVIDOR,
    identity: Path | None = _IDENTIDAD, port: int | None = _PUERTO, as_json: bool = _JSON,
) -> None:
    """Última salva de cada sitio, errores, temporizador y espacio."""
    with _sesion(servidor, identity, port, "salva estado", as_json) as vps:
        vps.exigir_instalado()
        d = vps.programa("estado")
        avisos = []
        if d["volumen_error"]:
            avisos.append(d["volumen_error"])
        if d["temporizador"] != "active":
            avisos.append("el temporizador no está activo: `wie backup schedule` lo vuelve a activar.")
        for s in d["sitios"]:
            if s["atrasada"]:
                avisos.append(f"{s['sitio']}: más de 48 horas sin una salva correcta.")
            if s["error"]:
                avisos.append(f"{s['sitio']}: último error: {s['error']}")
            if s["comprobacion_ok"] is False:
                avisos.append(f"{s['sitio']}: la verificación de las salvas falló.")
            if s["a_medias"]:
                avisos.append(f"{s['sitio']}: restauración a medias; ejecuta `wie backup recover`.")
        if as_json:
            _json("salva estado", avisos=avisos, **d)
        else:
            _texto_echo(f"Salvas en {d['destino']} ({_humano(d['libre'])} libres), cada día a las {d['hora']} ({d['zona']}).")
            for s in d["sitios"]:
                programado = "" if s["activo"] else "  (ya no programado)"
                typer.echo(f"  {s['sitio']}: última {_fecha_corta(s['ultima'])}, ocupa {_humano(s['ocupa'])}{programado}")
            for a in avisos:
                _aviso_echo(a)
            if not avisos:
                _exito_echo("Todo en orden.")
        if avisos:
            raise typer.Exit(code=2)


@salva_app.command("probar", hidden=True)
@salva_app.command("test")
def probar(
    servidor: str | None = _SERVIDOR, sitio: str | None = _SITIO,
    identity: Path | None = _IDENTIDAD, port: int | None = _PUERTO, as_json: bool = _JSON,
) -> None:
    """Restaura la última salva en una carpeta y una BD temporales y las borra. No toca el sitio."""
    with _sesion(servidor, identity, port, "salva probar", as_json) as vps:
        vps.exigir_instalado()
        nombres = [sitio] if sitio else [s["sitio"] for s in vps.programa("lista")["sitios"] if s["salvas"]]
        if not nombres:
            raise _SalvaError("todavía no hay ninguna salva que probar.")
        if as_json:
            _json("salva probar", mode="plan", sitios=nombres)
            return
        bien = True
        for nombre in nombres:
            _texto_echo(f"Probando la última salva de {nombre}...")
            r = vps.programa("probar", "--sitio", nombre)
            if r["ok"]:
                _exito_echo(
                    f"{nombre}: la salva de {_fecha_corta(r['fecha'])} se restaura bien "
                    f"({r['tablas']} tablas, {r['ficheros']} ficheros)."
                )
            else:
                bien = False
                _error_echo(f"Error en {nombre}: " + "; ".join(r["problemas"]))
        if not bien:
            raise typer.Exit(code=1)


def _elegir_numero(pregunta: str, total: int) -> int | None:
    while True:
        texto = _preguntar(pregunta, default="", show_default=False).strip()
        if not texto:
            return None
        if texto.isdigit() and 1 <= int(texto) <= total:
            return int(texto) - 1
        _error_echo("Error: escribe un número de la lista.")


@salva_app.command("restaurar", hidden=True)
@salva_app.command("restore")
def restaurar(
    servidor: str | None = _SERVIDOR, sitio: str | None = _SITIO,
    identity: Path | None = _IDENTIDAD, port: int | None = _PUERTO, as_json: bool = _JSON,
) -> None:
    """Restaura un sitio a una fecha, con una salva puntual antes de tocar nada."""
    with _sesion(servidor, identity, port, "salva restaurar", as_json) as vps:
        vps.exigir_instalado(vacia_caches=True)
        datos = vps.programa("lista", *_args_sitio(sitio))
        if as_json:
            _json("salva restaurar", mode="plan", **datos)
            return
        sitios = [s for s in datos["sitios"] if s["salvas"]]
        if not sitios:
            _aviso_echo("Todavía no hay salvas.")
            raise typer.Exit(code=2)
        if len(sitios) == 1:
            elegido = sitios[0]
        else:
            for i, s in enumerate(sitios, 1):
                typer.echo(f"  {i}. {s['sitio']}")
            i = _elegir_numero("¿Qué sitio quieres restaurar? (número, vacío para salir)", len(sitios))
            if i is None:
                raise typer.Exit(code=2)
            elegido = sitios[i]
        nombre = elegido["sitio"]
        if elegido["a_medias"]:
            _error_echo(f"{nombre}: hay una restauración a medias.")
            if _si("¿Volver al estado de antes de esa restauración? [s/n]", default="s"):
                vps.programa("recuperar", "--sitio", nombre)
                _exito_echo("Sitio recuperado.")
            raise typer.Exit(code=2)

        _tabla_de(elegido, numerada=True)
        i = _elegir_numero("¿Qué salva quieres restaurar? (número, vacío para salir)", len(elegido["salvas"]))
        if i is None:
            raise typer.Exit(code=2)
        salva = elegido["salvas"][i]

        _texto_echo("Extrayendo la salva en una carpeta temporal (la web sigue funcionando)...")
        try:
            p = vps.programa("preparar", "--sitio", nombre, "--salva", salva["id"])
            _texto_echo(f"Se va a restaurar {nombre} al {_fecha_corta(p['fecha'])}:")
            typer.echo(f"  WordPress {p['wordpress']} (ahora {p['wordpress_actual']}), "
                       f"{p['tablas']} tablas, {p['ficheros']} ficheros, prefijo {p['prefijo']}")
            _aviso_echo(
                "Lo cambiado después de esa fecha (entradas, pedidos, formularios, usuarios) dejará de "
                "verse. Antes se hace una salva puntual de como está ahora."
            )
            _secundario_echo(
                "Si el sitio usa Redis Object Cache sin prefijo propio, se añadirá "
                f"WP_REDIS_PREFIX «{nombre}:» a wp-config.php."
            )
            confirmado = _si("¿Restaurar ahora? [s/n]")
        except (KeyboardInterrupt, _SalvaError):
            try:
                vps.programa("descartar", "--sitio", nombre, ver_avisos=False)
            except _SalvaError:
                pass
            raise
        if not confirmado:
            vps.programa("descartar", "--sitio", nombre)
            _aviso_echo("Cancelado: el sitio no se ha tocado.")
            raise typer.Exit(code=2)

        try:
            r = vps.programa("aplicar", "--sitio", nombre, "--salva", salva["id"])
        except KeyboardInterrupt:
            _aviso_echo(
                "La restauración sigue en el VPS aunque cortes aquí. Compruébala con `wie backup status`."
            )
            raise typer.Exit(code=130) from None
        _exito_echo(f"{nombre} restaurado al {_fecha_corta(r['fecha'])}.")
        if not r["carga"]:
            _aviso_echo("WordPress no carga con esa salva (antes de restaurar tampoco cargaba).")
        if r["web"] is False:
            _aviso_echo("La web no responde bien. Revisa el sitio; la salva puntual sigue disponible.")
        elif r["web"] is None:
            _secundario_echo("No pude probar la web desde el propio servidor: ábrela en el navegador.")

        _secundario_echo(f"Salva puntual de antes de restaurar: {r['puntual']} (caduca sola a los 4 meses).")
        if _si("¿Borrar la salva puntual de antes de restaurar? Revisa primero el sitio. [s/n]"):
            vps.programa("olvidar", "--sitio", nombre, "--salva", r["puntual"])
            _exito_echo("Salva puntual borrada.")


@salva_app.command("recuperar", hidden=True)
@salva_app.command("recover")
def recuperar(
    servidor: str | None = _SERVIDOR,
    sitio: str = typer.Argument(..., help="Dominio del sitio."),
    identity: Path | None = _IDENTIDAD, port: int | None = _PUERTO, as_json: bool = _JSON,
) -> None:
    """Devuelve un sitio a como estaba si una restauración se quedó a medias."""
    with _sesion(servidor, identity, port, "salva recuperar", as_json) as vps:
        vps.exigir_instalado(vacia_caches=True)
        if as_json:
            _json("salva recuperar", mode="plan", sitio=sitio)
            return
        if not _si(f"¿Volver {sitio} al estado de antes de la restauración interrumpida? [s/n]"):
            raise typer.Exit(code=2)
        vps.programa("recuperar", "--sitio", sitio)
        _exito_echo(f"{sitio} recuperado.")


@salva_app.command("quitar", hidden=True)
@salva_app.command("remove")
def quitar(
    servidor: str | None = _SERVIDOR,
    sitio: str = typer.Argument(..., help="Dominio del sitio."),
    identity: Path | None = _IDENTIDAD, port: int | None = _PUERTO, as_json: bool = _JSON,
) -> None:
    """Deja de salvar un sitio. Sus salvas se conservan salvo que pidas borrarlas."""
    with _sesion(servidor, identity, port, "salva quitar", as_json) as vps:
        vps.exigir_instalado()
        if as_json:
            _json("salva quitar", mode="plan", sitio=sitio)
            return
        if not _si(f"¿Dejar de salvar {sitio}? [s/n]"):
            raise typer.Exit(code=2)
        borrar = False
        if _si("¿Borrar también sus salvas? No se pueden recuperar. [s/n]"):
            escrito = _preguntar("Escribe el dominio para confirmar el borrado", default="", show_default=False)
            borrar = escrito.strip() == sitio
            if not borrar:
                _aviso_echo("No coincide: las salvas se conservan.")
        vps.programa("quitar", "--sitio", sitio, *(["--borrar"] if borrar else []))
        _exito_echo(f"{sitio} ya no se salva." + (" Sus salvas se han borrado." if borrar else " Sus salvas se conservan."))
