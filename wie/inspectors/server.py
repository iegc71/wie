"""El servidor del sitio: servicios, disco, inodos, memoria, nginx y reinicio."""

from __future__ import annotations

import shlex
import subprocess
from datetime import date
from typing import TYPE_CHECKING

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
import wie.cli  # noqa: F401
from wie import finding, importar  # módulos: pueden estar aún a medio importar

if TYPE_CHECKING:
    from wie.session import Sitio

NOMBRE = "server"
_LIMITE = 90  # segundos

# Solo cuentan los servicios habilitados: los demás no están o no deben estar. Un alias
# no cuenta: `httpd` lo es de `apache2`, que puede estar desactivado, y la unidad real
# ya está en la lista.
_SCRIPT = r"""
habilitado() {
  case "$(systemctl is-enabled "$1" 2>/dev/null)" in enabled|enabled-runtime|static) return 0;; esac
  return 1
}
for u in nginx apache2 httpd mariadb mysql mysqld redis-server redis valkey-server; do
  habilitado "$u" && printf 'WIE\tservicio.%s\t%s\n' "$u" "$(systemctl is-active "$u" 2>/dev/null)"
done
systemctl list-units --type=service --all --no-legend --plain 'php*-fpm.service' 2>/dev/null \
  | while read -r u _ e _; do
  habilitado "$u" && printf 'WIE\tservicio.%s\t%s\n' "$u" "$e"
done
df -Pk / "$R" 2>/dev/null | awk 'NR>1{printf "WIE\tdisco.%s\t%s %s\n", $6, $5, $4}'
df -Pi "$R" 2>/dev/null | awk 'NR==2{printf "WIE\tinodos\t%s\n", $5}'
awk '/^MemTotal|^MemAvailable|^SwapTotal|^SwapFree/{gsub(":","",$1); printf "WIE\tmem.%s\t%s\n",$1,$2}' /proc/meminfo 2>/dev/null
printf 'WIE\tcarga\t%s %s\n' "$(cut -d' ' -f1-3 /proc/loadavg 2>/dev/null)" "$(nproc 2>/dev/null)"
[ -f /var/run/reboot-required ] && printf 'WIE\treinicio\tyes\n'
"""
# Sin root, `nginx -t` falla aunque la configuración esté bien y el registro del
# núcleo sale vacío.
_SCRIPT_ROOT = r"""
command -v nginx >/dev/null && { nginx -t >/dev/null 2>&1 && printf 'WIE\tnginx_t\tok\n' || printf 'WIE\tnginx_t\tmal\n'; }
printf 'WIE\toom\t%s\n' "$(journalctl -k --since '-7 days' --no-pager 2>/dev/null | grep -c 'Out of memory')"
"""
# Sin esta marca el script no terminó: lo leído a medias parecería un fallo.
_FIN = "printf 'WIE\\tfin\\tok\\n'\n"

# Nombres de un mismo servicio: los alias salen además del original.
_ALIAS = (("mariadb", "mysql", "mysqld"), ("redis-server", "redis"))


def _numero(texto: str) -> int | None:
    """«71%» o «71» como entero; None si no es un número (p. ej. «-»)."""
    texto = texto.removesuffix("%")
    return int(texto) if texto.isdecimal() else None


def recoger(s: Sitio) -> dict:
    script = f"R={shlex.quote(s.remoto.root)}\n{_SCRIPT}{_SCRIPT_ROOT if s.root else ''}{_FIN}"
    if s.root:
        r = s.remoto.como_root(script, timeout=_LIMITE)
    else:
        r = s.remoto.run(script, como_dueno=False, sitio=False, timeout=_LIMITE)
    claves = importar._parse_claves(r.stdout)
    if "fin" not in claves:
        # El `check` lo deja como `info`: no se sabe nada del servidor.
        if r.returncode == 255:
            raise importar._ImportarError("se cortó la conexión con el servidor.")
        motivo = importar._detalle(subprocess.CompletedProcess([], r.returncode, "", r.stderr))
        raise importar._ImportarError(f"la revisión del servidor no terminó ({motivo}).")

    servicios, discos, memoria = {}, {}, {}
    for clave, valor in claves.items():
        tipo, _, nombre = clave.partition(".")
        if tipo == "servicio":
            servicios[nombre.removesuffix(".service")] = valor
        elif tipo == "mem" and (kb := _numero(valor)) is not None:
            memoria[nombre] = kb
        elif tipo == "disco":
            usado, _, libre = valor.partition(" ")
            if (porcentaje := _numero(usado)) is not None:
                discos[nombre] = {"usado": porcentaje, "libre_kb": _numero(libre)}
    return {
        "sitio": s.dominio,
        "root": s.root,
        "servicios": servicios,
        "discos": discos,
        "inodos": _numero(claves.get("inodos", "")),
        "memoria": memoria,
        "carga": claves.get("carga", ""),  # las tres medias y el número de núcleos
        "reinicio": claves.get("reinicio") == "yes",
        "nginx_t": claves.get("nginx_t"),
        "oom": _numero(claves.get("oom", "")),
    }


def _parados(datos: dict) -> list[finding.Hallazgo]:
    servicios = datos["servicios"]
    repetidos = set()
    for nombres in _ALIAS:
        presentes = [n for n in nombres if n in servicios]
        repetidos.update(presentes[1:])
    return [
        finding.Hallazgo(
            f"servicio {nombre}", "servicio parado",
            f"está habilitado pero no en marcha ({estado})", "confirmado", "alto",
            "Mira por qué se ha parado.", f"wie rescue {datos['sitio']}",
        )
        for nombre, estado in servicios.items()
        # Sin estado no se pudo preguntar: no es que esté parado.
        if estado not in ("", "active") and nombre not in repetidos
    ]


def interpretar(datos: dict, hoy: date) -> list[finding.Hallazgo]:
    hallazgos = _parados(datos)

    def apuntar(recurso, tipo, evidencia, riesgo, recomendacion, confianza="confirmado"):
        hallazgos.append(
            finding.Hallazgo(recurso, tipo, evidencia, confianza, riesgo, recomendacion)
        )

    for montaje, disco in datos["discos"].items():
        if disco["usado"] >= 85:
            evidencia = f"ocupado al {disco['usado']} %"
            if disco["libre_kb"] is not None:
                evidencia += f", quedan {importar._humano(disco['libre_kb'] * 1024)}"
            apuntar(
                f"disco {montaje}", "disco lleno", evidencia,
                "alto" if disco["usado"] >= 95 else "medio", "Libera espacio en el servidor.",
            )
    if datos["inodos"] is not None and datos["inodos"] >= 90:
        apuntar(
            "inodos", "sin inodos",
            f"usados al {datos['inodos']} %: pronto no se podrán crear ficheros",
            "alto", "Borra cachés o sesiones que acumulen ficheros pequeños.",
        )
    if datos["nginx_t"] == "mal":
        apuntar(
            "nginx", "configuración no válida", "`nginx -t` falla: el próximo reinicio fallará",
            "alto", "Corrige la configuración: `sudo nginx -t` dice dónde.",
        )
    if datos["oom"]:
        apuntar(
            "memoria", "procesos muertos",
            f"procesos muertos por falta de memoria en 7 días: {datos['oom']}",
            "medio", "Baja el consumo de PHP y de la base de datos o amplía la memoria.",
        )
    total = datos["memoria"].get("MemTotal")
    libre = datos["memoria"].get("MemAvailable")
    if total and libre is not None and libre * 20 < total:  # menos del 5 %
        porcentaje = f"{libre * 100 / total:.1f}".replace(".", ",")
        apuntar(
            "memoria", "poca memoria", f"solo queda un {porcentaje} % de memoria disponible",
            "medio", "Mira qué consume la memoria del servidor.",
        )
    if datos["reinicio"]:
        apuntar(
            "servidor", "reinicio pendiente", "hay un reinicio pendiente", "bajo",
            "Reinicia el servidor cuando menos moleste.",
        )
    if not datos["root"]:
        apuntar(
            "servidor", "sin root",
            "sin root no he podido probar la configuración de nginx ni contar los procesos "
            "muertos por falta de memoria",
            "info", "Entra con un usuario con sudo sin contraseña para revisarlo todo.",
            confianza="desconocido",
        )
    return hallazgos
