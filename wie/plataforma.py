"""Lo que cambia según el sistema operativo de tu computadora.

macOS y Linux multiplexan SSH (ControlMaster): la passphrase se pide una vez.
El OpenSSH de Windows no lo admite, así que allí cada orden abre su conexión
y la clave tiene que estar en `ssh-agent`. El llavero donde se guarda la clave
de las salvas también es distinto en cada sistema.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ES_WINDOWS = sys.platform == "win32"
ES_MACOS = sys.platform == "darwin"

AYUDA_AGENTE_WINDOWS = (
    "En Windows la clave SSH debe estar en ssh-agent. En PowerShell como administrador: "
    "`Get-Service ssh-agent | Set-Service -StartupType Automatic; Start-Service ssh-agent`, "
    "y después `ssh-add $HOME\\.ssh\\tu-clave`. Si es la primera vez con ese servidor, "
    "entra una vez a mano (`ssh usuario@servidor`) para aceptar su huella."
)


def preparar_consola() -> None:
    """Windows: escribir en UTF-8 aunque la salida vaya a un fichero o a un tubo."""
    if not ES_WINDOWS:
        return
    for flujo in (sys.stdout, sys.stderr):
        if not flujo.isatty() and hasattr(flujo, "reconfigure"):
            flujo.reconfigure(encoding="utf-8", errors="replace")


def opciones_conexion(control_path: Path) -> list[str]:
    """Opciones de `ssh` para reutilizar la conexión (o, en Windows, no preguntar)."""
    if ES_WINDOWS:
        # Sin multiplexión, cada orden pediría la passphrase: se exige el agente.
        return ["-o", "BatchMode=yes"]
    return [
        "-o", "ControlMaster=auto",
        "-o", f"ControlPath={control_path}",
        "-o", "ControlPersist=600",
    ]


def consejo_conexion() -> str:
    """Texto que se añade al fallo de conexión."""
    return f" {AYUDA_AGENTE_WINDOWS}" if ES_WINDOWS else ""


def carpeta_descargas() -> Path:
    """Carpeta de descargas del usuario; en Linux puede llamarse «Descargas»."""
    if not ES_WINDOWS and not ES_MACOS:
        # La misma configuración que lee `xdg-user-dir`, sin lanzar ningún programa.
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
        try:
            texto = (config / "user-dirs.dirs").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            texto = ""
        linea = re.search(r'^XDG_DOWNLOAD_DIR="(.*)"', texto, re.MULTILINE)
        if linea:
            ruta = Path(linea.group(1).replace("$HOME", str(Path.home())))
            # "$HOME/" significa que no hay carpeta de descargas configurada.
            if ruta.is_absolute() and ruta != Path.home():
                return ruta
    return Path.home() / "Downloads"


# ---------------------------------------------------------------------------
# Llavero del sistema
# ---------------------------------------------------------------------------


def nombre_llavero() -> str:
    """Cómo se llama el llavero aquí; '' si no hay ninguno disponible."""
    if ES_MACOS:
        return "el Llavero de macOS" if shutil.which("security") else ""
    if ES_WINDOWS:
        return "el Administrador de credenciales de Windows" if _keyring() else ""
    return "el llavero del escritorio" if shutil.which("secret-tool") else ""


def _keyring():
    try:
        import keyring
    except ImportError:
        return None
    return keyring


def _correr(cmd: list[str], entrada: str | None = None) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            cmd, input=entrada.encode() if entrada is not None else None,
            capture_output=True, timeout=60, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None


def llavero_guardar(servicio: str, cuenta: str, secreto: str) -> bool:
    """Guarda el secreto sin pasarlo nunca por la lista de procesos.

    `cuenta` y `secreto` deben venir ya validados (sin comillas ni saltos).
    Devuelve True solo si después se puede volver a leer.
    """
    if not nombre_llavero():
        return False
    if ES_MACOS:
        r = _correr(["security", "-i"], f'add-generic-password -U -a "{cuenta}" -s {servicio} -w {secreto}\n')
    elif ES_WINDOWS:
        try:
            _keyring().set_password(servicio, cuenta, secreto)
        except Exception:  # keyring tiene sus propios errores según el almacén
            return False
        return llavero_leer(servicio, cuenta) == secreto
    else:
        r = _correr(
            ["secret-tool", "store", "--label", f"wie ({cuenta})", "service", servicio, "account", cuenta],
            secreto,
        )
    return r is not None and r.returncode == 0 and llavero_leer(servicio, cuenta) == secreto


def llavero_leer(servicio: str, cuenta: str) -> str:
    """El secreto guardado, o '' si no está o no hay llavero."""
    if not nombre_llavero():
        return ""
    if ES_WINDOWS:
        try:
            return _keyring().get_password(servicio, cuenta) or ""
        except Exception:
            return ""
    if ES_MACOS:
        r = _correr(["security", "find-generic-password", "-a", cuenta, "-s", servicio, "-w"])
    else:
        r = _correr(["secret-tool", "lookup", "service", servicio, "account", cuenta])
    if r is None or r.returncode != 0:
        return ""
    return r.stdout.decode("utf-8", "replace").strip()
