"""Los inspectores de `wie check`, en el orden en que se ejecutan.

Cada uno es un módulo con dos partes separadas: `recoger(s) -> dict` ejecuta
scripts y devuelve texto y números, sin opinar, e
`interpretar(datos, hoy) -> list[Hallazgo]` es una función pura. Además tiene
`NOMBRE`, que es como se pide en `--only`, y `NECESITA_WORDPRESS = True` si no
tiene sentido cuando WordPress no carga.
"""

from wie.inspectors import backups, cron, database, errors, php, server, ssl_dns, web, wordpress

INSPECTORES = [server, php, wordpress, database, cron, errors, ssl_dns, backups, web]
