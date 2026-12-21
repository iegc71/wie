# Caso 01: migración directa a un VPS (OCI + WordOps)

Registro de comprobaciones, comandos y decisiones. Es la especificación de los comandos de `wie`.
Nunca se anotan aquí contraseñas, salts, claves ni datos personales.

## Situación de partida (según el usuario, sin verificar)

- VPS en una instancia de OCI, gestionado con WordOps.
- WordPress ya instalado en el VPS.
- El dominio ya apunta a la IP del VPS.
- Falta sustituir `wp-content`, la base de datos y los ajustes de `wp-config.php`.

## Decisiones

| Fecha | Decisión | Motivo |
|---|---|---|
| 2026-12-21 | Trabajar directamente en el VPS, sin pasar antes por Local. | WordPress y DNS ya están preparados en el destino. Adelanta el acceso SSH, que BRIEFING.md situaba en la v2. |
| 2026-12-21 | El primer paso es saber si existe el respaldo original: ajustes de `wp-config.php`, base de datos y `wp-content`. | Sin las tres piezas no se puede migrar. |
| 2026-12-21 | Si no existe, `wie` lo obtendrá por SSH del servidor original y lo descargará en un zip. | Evita el trabajo manual. |
| 2026-12-21 | Solo lectura hasta aprobar cada cambio; exportar la BD del destino antes de modificar nada. | Poder revertir. |

## Pasos realizados

| N.º | Dónde | Qué se hizo | Comando | Resultado |
|---|---|---|---|---|

## Lista para el CLI

| Paso manual | Comando candidato de `wie` | Escribe | Estado |
|---|---|---|---|
| Preguntar si existe el respaldo y comprobar sus tres piezas | `wie import` (asistente inicial) | No | Pendiente |
| Obtener el respaldo por SSH y descargarlo en zip | `wie pull` (nombre por decidir) | Archivo temporal en el origen | Pendiente |
