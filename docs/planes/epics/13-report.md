# 13 · Report

Un fichero HTML para enseñar al cliente cómo está su web y qué se ha hecho este mes.

## Lo que ya existe (de las guías 01 y 02; no lo reescribas)

```python
# wie/session.py
WieError                                  # el mensaje dice qué pasó y qué hacer
SERVIDOR, SITIO, IDENTIDAD, PUERTO, JSON  # argumentos y opciones comunes de Typer
abrir_sitio(servidor, sitio, identity, port, *, comando, as_json, escribe=False)  # with … as s
emitir(comando, **datos)                  # imprime el JSON: {"command": …, **datos}
anotar(s, comando, resumen)               # apunta un cambio hecho en ~/.wie/history.jsonl
class Sitio:
    remoto; servidor; dominio; info; permisos
    wordops: bool                         # hay `wo` en el servidor
    root: bool                            # se puede actuar como root
    ip: str | None
    def php(self, codigo, *args, plugins=False)   # ejecuta PHP con WP-CLI y devuelve su JSON

# wie/importar.py — class _Remoto (es s.remoto)
run(script, *, entrada=None, como_dueno=True, sitio=True, timeout=None)  # CompletedProcess con texto
ok(script, accion, **igual) -> str        # como run, pero lanza WieError si falla
como_root(script, *, entrada=None, timeout=None)   # sin cabecera: no hay $R ni wpx
# En los scripts de run y ok ya están definidos: $R (raíz del sitio), $CFG, $WPBIN, $OWNER, $GROUP y wpx (WP-CLI)
_parse_claves(salida) -> dict             # lee líneas  WIE<tab>clave<tab>valor
_detalle(resultado) -> str                # motivo de un fallo, para mensajes
_si(pregunta, default="n") -> bool        # pregunta [s/n]
_humano(bytes) -> str
_WP_RAPIDO = "--skip-plugins --skip-themes"

# wie/finding.py
Hallazgo(recurso, tipo, evidencia, confianza, riesgo, recomendacion, orden="")
mostrar(hallazgos); codigo(hallazgos) -> int       # 2 si hay alguno de riesgo alto o medio

# wie/undo.py
copia = Copia.crear(s, "update")          # la carpeta, fuera de la web, nace al guardar el primer elemento
copia.carpeta("wp-content/plugins/x"); copia.tablas(["wp_options"]); copia.fichero("/ruta", root=True)
copia.tablas(None)                        # todas las tablas con el prefijo del sitio
copia.restaurar(); copia.ruta             # restaurar guarda antes lo que hay ahora

# wie/snapshot.py
foto = tomar(s); comparar(antes, despues) -> list[str]   # qué ha empeorado; [] = igual o mejor

# wie/cache.py
vaciar(s, poner_prefijo=False) -> dict    # vacía solo las cachés de ese sitio

# wie/cli.py
_texto_echo _secundario_echo _aviso_echo _exito_echo _error_echo _preguntar
```

**Orden de todo comando que cambia algo:** mirar → resumen → una pregunta `[s/n]` (por defecto `n`) → `tomar` → `Copia` → cambiar → `vaciar` → `tomar` y `comparar` → si empeora, ofrecer `copia.restaurar()` (por defecto `s`) → `anotar`. Con `--json` se para en el resumen: no pregunta ni escribe.

`poner_prefijo=True` cuando se han cambiado tablas por debajo de WordPress (`search-replace` o `copia.restaurar()` con tablas): si Redis no tiene prefijo no se puede vaciar sin afectar a otros sitios, y así deja de servir datos viejos. Dilo en el resumen.

**Tests:** `RemotoFalso` y `sitio_falso(reglas)` de `tests/falsos.py`. Cada regla es `(texto que aparece en el script, código, salida)`.

## Comando

`wie report [servidor] [sitio] --since 2026-12-01 --to ~/Downloads` · `--name "Agencia X"` · `--open`

Por defecto, los últimos 30 días y la carpeta de descargas (`plataforma.carpeta_descargas()`). El fichero: `informe-<dominio>-<AAAA-MM>.html`.

## De dónde salen los datos

| Sección | Origen |
|---|---|
| Estado general | Hallazgos de `wie/check.py`, sin volver a escribir comprobaciones |
| Qué se ha hecho | `~/.wie/history.jsonl` de ese sitio desde `--since` |
| Copias de seguridad | Inspector `backups` |
| Versiones | WordPress, PHP y número de plugins al día y pendientes |
| Próximas fechas | Certificado, dominio y fin de soporte de PHP |

`contenido(datos, historial, desde, hoy) -> dict` es una función pura. `pintar(contenido, nombre) -> str` hace el HTML.

## Lenguaje

El cliente no es técnico. Una tabla fija traduce cada `tipo` de hallazgo; si falta, se cuenta en «otros avisos», sin texto técnico:

```python
TEXTOS = {
    "vulnerabilidad": "Hay un complemento con un fallo de seguridad conocido",
    "php-sin-soporte": "La versión de PHP del servidor deja de recibir parches",
    "certificado": "El certificado de seguridad caduca pronto",
    ...
}
```

Estado general: «Todo en orden» (ni altos ni medios), «Conviene revisar» (medios) o «Necesita atención» (altos). Sin puntuaciones sobre 100: no se pueden justificar.

Del historial, el `comando` da el título («Actualizaciones», «Limpieza de la base de datos») y el `resumen` va tal cual, pasado por `html.escape`.

## Qué no aparece nunca

Dirección IP, servidor, usuario SSH, rutas, nombres de usuarios, correos, ficheros sospechosos y nombre del plugin vulnerable. El informe se reenvía por correo: esos datos ayudarían a un atacante.

## El HTML

- Un solo fichero: CSS dentro, sin JavaScript, sin imágenes ni letras de fuera.
- `string.Template` de la biblioteca estándar. Todo valor pasa por `html.escape`.
- `lang="es"`, títulos en orden, contraste AA, `@media print` para guardarlo como PDF y `<meta name="robots" content="noindex">`.
- Los estados se dicen con texto, no solo con color.
- Plantilla en `wie/report/plantilla.html`. El paquete ya la incluye: hatchling empaqueta todo `wie/`. Léela con `importlib.resources`.

## Errores que no debes cometer

- Decir «tu web es segura». Di qué se ha comprobado y cuándo.
- Inventar trabajo: si no hay historial, «Sin cambios registrados este periodo».
- Meter un valor sin `html.escape`.

## Tareas

### E13-T1 · Contenido del informe
**Depende de:** E3-T10 · **Prioridad:** p1 · **Etiqueta:** `step-74-informe-contenido`
**Ficheros:** `wie/report/__init__.py`, `tests/test_report.py`

**Terminado cuando**
1. CUANDO hay un hallazgo alto EL SISTEMA DEBE dar «Necesita atención».
2. CUANDO los datos llevan IP, rutas, correos o el nombre de un plugin vulnerable EL SISTEMA DEBE dejarlos fuera.
3. CUANDO no hay historial EL SISTEMA DEBE decir «Sin cambios registrados este periodo».

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_report.py
```

### E13-T2 · Página HTML y comando
**Depende de:** E13-T1 · **Prioridad:** p1 · **Etiqueta:** `step-75-informe-html`
**Ficheros:** `wie/report/__init__.py`, `wie/report/plantilla.html`, `wie/cli.py`, `README.md`, `tests/test_report.py`

**Terminado cuando**
1. CUANDO un resumen contiene `<script>` EL SISTEMA DEBE mostrarlo como texto.
2. CUANDO se genera EL SISTEMA DEBE no contener ninguna dirección `http` de recursos externos.
3. CUANDO el fichero ya existe EL SISTEMA DEBE preguntar antes de sobrescribirlo.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_report.py
grep -q "wie report" README.md
```

## Fuera de alcance

Enviarlo por correo, PDF directo, gráficas de visitas y varios sitios en un informe.
