"""Las tareas programadas: WP-Cron y la cola de Action Scheduler."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import TYPE_CHECKING

# wie.cli antes que el resto: importar y salva se importan con él entre sí.
import wie.cli  # noqa: F401
from wie import finding  # módulo: puede estar aún a medio importar
from wie.inspectors import database, wordpress

if TYPE_CHECKING:
    from wie.session import Sitio

NOMBRE = "cron"
NECESITA_WORDPRESS = True
_RETRASO = 3600  # segundos
_CAMPOS = "hook,next_run_gmt,recurrence"

# La hora es la del servidor: la de este equipo puede ir desviada. Action Scheduler
# guarda las acciones sin fecha con ceros: esas no han vencido. `acciones` es false si
# no existe la tabla y null si no se pudo saber. Con la conexión perdida las consultas
# fallan sin dejar `last_error`: la tabla se busca con `query`, que entonces da false, y
# una cuenta null no es cero.
_PHP = r"""<?php
global $wpdb;
$acciones = null;
$tabla = $wpdb->prefix . 'actionscheduler_actions';
$hay = $wpdb->query($wpdb->prepare('SHOW TABLES LIKE %s', $wpdb->esc_like($tabla)));
if ($hay !== false && !$wpdb->last_error) {
    if (!$hay) {
        $acciones = false;
    } else {
        $contar = function ($sql) use ($wpdb) {
            $n = $wpdb->get_var($sql);
            return ($n === null || $wpdb->last_error) ? null : (int) $n;
        };
        $fallidas = $contar("SELECT COUNT(*) FROM `$tabla` WHERE status = 'failed'");
        $vencidas = $contar($wpdb->prepare(
            "SELECT COUNT(*) FROM `$tabla` WHERE status = 'pending'
             AND scheduled_date_gmt > '0000-00-00 00:00:00' AND scheduled_date_gmt < %s",
            gmdate('Y-m-d H:i:s', time() - 3600)));
        $acciones = ['fallidas' => $fallidas, 'vencidas' => $vencidas];
    }
}
echo 'WIE_JSON ' . wp_json_encode([
    'ahora' => time(),
    'desactivado' => defined('DISABLE_WP_CRON') && (bool) DISABLE_WP_CRON,
    'acciones' => $acciones,
]) . "\n";
"""


def _acciones(valor) -> dict | bool | None:
    if valor is False:
        return False
    if not isinstance(valor, dict):
        return None
    cuentas = {clave: database.entero(valor.get(clave)) for clave in ("fallidas", "vencidas")}
    return None if None in cuentas.values() else cuentas


def recoger(s: Sitio) -> dict:
    """Cada dato por separado: el que no se pueda leer queda en None."""
    eventos = wordpress._listado(s, f"cron event list --fields={_CAMPOS}", "hook")
    if eventos is not None:
        eventos = [{c: e.get(c, "") for c in _CAMPOS.split(",")} for e in eventos]
    ajustes = database.php_limitado(s, _PHP) or {}
    desactivado = ajustes.get("desactivado")
    return {
        "sitio": s.dominio,
        "eventos": eventos,
        "ahora": database.entero(ajustes.get("ahora")),
        "desactivado": desactivado if isinstance(desactivado, bool) else None,
        "acciones": _acciones(ajustes.get("acciones")),
    }


def _segundos(fecha: str) -> float | None:
    """«2026-12-26 10:00:00» en UTC como fecha Unix; None si no es eso."""
    try:
        cuando = datetime.strptime(fecha, "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return cuando.replace(tzinfo=timezone.utc).timestamp()


def interpretar(datos: dict, hoy: date) -> list[finding.Hallazgo]:
    hallazgos = []
    ejecutar = f"wie cron run {datos['sitio']}"

    def apuntar(tipo, evidencia, riesgo, recomendacion, orden="", confianza="confirmado"):
        hallazgos.append(
            finding.Hallazgo("cron", tipo, evidencia, confianza, riesgo, recomendacion, orden)
        )

    ahora = datos["ahora"]
    eventos = datos["eventos"] if ahora is not None else None  # sin hora no se puede juzgar
    atrasadas, ilegibles = [], []
    for evento in eventos or []:
        toca = _segundos(evento["next_run_gmt"])
        if toca is None:
            ilegibles.append(evento["hook"])
        elif ahora - toca > _RETRASO:
            atrasadas.append(evento["hook"])
    if atrasadas:
        cuantas = wordpress._cuantos(len(atrasadas), "tarea", "tareas")
        nombres = wordpress._algunos(list(dict.fromkeys(atrasadas)))
        evidencia = f"{cuantas} con más de 1 hora de retraso: {nombres}"
        if datos["desactivado"]:
            evidencia += " (DISABLE_WP_CRON activo: las tiene que lanzar el cron del sistema)"
        apuntar("tareas atrasadas", evidencia, "medio", "Ejecútalas.", ejecutar)

    acciones = datos["acciones"] or {}
    if acciones.get("vencidas"):
        cuantas = wordpress._cuantos(acciones["vencidas"], "acción", "acciones")
        apuntar(
            "acciones atrasadas",
            f"{cuantas} de Action Scheduler sin ejecutar, con más de 1 hora de retraso",
            "medio", "Ejecútalas.", ejecutar,
        )
    if acciones.get("fallidas"):
        cuantas = wordpress._cuantos(
            acciones["fallidas"], "acción de Action Scheduler ha fallado",
            "acciones de Action Scheduler han fallado",
        )
        apuntar(
            "acciones fallidas", cuantas, "bajo",
            "Mira el motivo en Herramientas → Acciones programadas.",
        )

    repetir = "Vuelve a intentarlo con `wie check --only cron`."
    if ilegibles:
        apuntar(
            "sin comprobar",
            f"no sé si van con retraso algunas tareas (fecha ilegible): "
            f"{wordpress._algunos(ilegibles)}",
            "info", repetir, confianza="desconocido",
        )
    sin_leer = [
        nombre
        for nombre, falta in (
            ("tareas programadas", eventos is None),
            ("Action Scheduler", datos["acciones"] is None),
        )
        if falta
    ]
    if sin_leer:
        apuntar(
            "sin comprobar", f"no he podido revisar: {', '.join(sin_leer)}", "info", repetir,
            confianza="desconocido",
        )
    return hallazgos
