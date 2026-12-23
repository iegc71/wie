# 08 · Rescue

El sitio está caído. `wie rescue` busca la causa de fuera adentro, propone **un** arreglo reversible, lo aplica si dices que sí y vuelve a mirar.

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

`wie rescue [servidor] [sitio]` · `--json` (solo diagnóstico)

```
$ wie rescue ejemplo.com
✓ DNS  ✓ puerto 443  ✓ nginx  ✓ PHP 8.4  ✓ MariaDB  ✓ disco 71 %
✗ La portada responde 500
Causa: slider-pro — Call to undefined function each() en slider-pro.php:210
Arreglo: desactivar slider-pro (se puede volver a activar)
¿Aplicarlo? [s/n] s
✓ La portada responde 200.
```

## Orden del diagnóstico

Para en la primera causa. Funciona aunque WordPress no cargue: nada de esto puede depender de él.

| N.º | Qué mira | Arreglo que propone |
|---|---|---|
| 1 | El dominio resuelve y apunta a `s.ip` o a Cloudflare | Ninguno: explica el DNS (`_explicar_dns`) |
| 2 | Puertos 80 y 443 desde fuera | Ninguno: cortafuegos del VPS y del proveedor |
| 3 | Disco e inodos llenos | «Disco lleno» |
| 4 | Servicios habilitados parados (inspector `server`) | `systemctl restart <servicio>` |
| 5 | `$R/.maintenance` con más de 10 minutos | Apartarlo con `copia.mover` |
| 6 | Base de datos: `wpx db check` o «Error establishing» | Servicio parado: 4. Tabla dañada: `wie db repair`. Credenciales: explica, sin mostrarlas |
| 7 | `object-cache.php` o `advanced-cache.php` que impiden cargar | Renombrarlos a `.wie-off` |
| 8 | Error fatal en un plugin o tema | Desactivarlo |
| 9 | Error fatal en el núcleo | `wie files reinstall` |
| 10 | La portada responde 403, 404 o bucle de redirecciones | Explica: permisos, enlaces permanentes (`wpx rewrite flush`), `siteurl` o modo SSL |

En el 4: antes de reiniciar nginx, `nginx -t`. Si falla, enseña la línea y no reinicies. Un servicio que cae por falta de memoria volverá a caer: dilo si `oom` > 0.

## Encontrar el culpable

**1. Pedir la página y leer el registro.** Provoca el error y lo lee justo después:

```sh
T=$(date +%s); curl -ksS -o /dev/null --max-time 30 --resolve "D:443:127.0.0.1" "https://D/?wie=$T"
tail -n 200 /var/log/nginx/D.error.log
tail -n 50 "$R/wp-content/debug.log" 2>/dev/null
```

**2. Preguntar a WordPress.** `wpx eval 'echo "WIE_CARGA_OK";'` imprime el error con su ruta. Ejemplo real:

```
Uncaught Error: Call to undefined function funcion_que_no_existe() in /…/wp-content/plugins/malo/malo.php:3
```

`culpable(texto) -> Culpable | None`: busca `wp-content/(plugins|themes|mu-plugins)/([^/]+)/…(:\d+| on line \d+)`. Si hay varias rutas, vale la que sigue a la primera ` in `; el resto es la pila de llamadas.

**3. Confirmar.** `wpx eval 'echo "WIE_CARGA_OK";' --skip-plugins=malo` debe cargar. No cambia nada en el sitio.

**4. Buscar por mitades**, si no hay ruta: con la lista de `wpx plugin list --status=active --field=name --skip-plugins --skip-themes`, prueba saltando todos; si carga, ve partiendo por la mitad. Con `n` plugins son unas `log2(n)` pruebas. Si saltando todos no carga, prueba `--skip-themes`. Los `mu-plugins` cargan siempre: no se pueden saltar.

**5. Fallo que solo sale en la web.** Si la consola carga y la portada da 500, el culpable sale solo del registro. Si no hay registro, dilo; no adivines.

## Arreglos

- Plugin: anota `wpx option get active_plugins --format=json --skip-plugins --skip-themes`, `copia.tablas(["<prefijo>options"])` y `wpx plugin deactivate malo --skip-plugins --skip-themes`. Si falla, renombra la carpeta a `malo.wie-off`.
- Tema: activa el tema por defecto instalado (`twenty*`) más nuevo. Si no hay, `wpx theme install twentytwentyfive`. Antes avisa: el diseño cambiará.
- mu-plugin: renombrar a `.wie-off`.
- Tras cada arreglo, `vaciar(s)` y foto. Si no mejora, **se deshace** y sigue con la siguiente causa. Hasta 5 vueltas.
- Al terminar, dice qué hacer después: `wie update … --version` para volver a la versión anterior del plugin, o avisar a su autor.

**Si no se puede ni conectar por SSH:** hasta ahí llega; muestra qué responde el servidor en 22, 80 y 443 y que se mire el panel del proveedor.

## Disco lleno

Sin espacio, MariaDB se para y no se puede ni hacer una copia: por eso va antes. Lista lo que más ocupa y propone por orden, cada cosa con su pregunta:

```sh
du -xsk /var/log /var/cache/apt /var/www/*/backup /var/www/*/wie-backups /var/www/*/htdocs/wp-content/debug.log 2>/dev/null | sort -rn | head -n 15
```

1. `apt-get clean`
2. `journalctl --vacuum-size=200M`
3. Registros ya rotados: `find /var/log -type f -name '*.gz' -mtime +7 -delete`
4. Vaciar un `debug.log` enorme: `: > ruta`

Copias de `wie` y de WordOps: solo se listan; las borra el usuario. Estos cuatro no se pueden deshacer: dilo en la pregunta.

## Errores que no debes cometer

- Usar órdenes de WP-CLI sin `--skip-plugins --skip-themes` para arreglar: fallarían por lo mismo.
- Desactivar todos los plugins «para probar» en el sitio real.
- Aplicar dos arreglos a la vez: no se sabría cuál era.
- Activar `WP_DEBUG_DISPLAY`: enseña rutas a los visitantes.
- Mostrar líneas de registro enteras: llevan IP.

## Tareas

### E8-T1 · Diagnóstico desde fuera y del servidor
**Depende de:** E3-T2, E1-T4 · **Prioridad:** p0 · **Etiqueta:** `step-50-rescue-diagnostico`
**Ficheros:** `wie/rescue.py`, `wie/cli.py`, `tests/test_rescue.py`

Puntos 1 a 5 y `--json`.

**Terminado cuando**
1. CUANDO el disco está lleno y MariaDB parada EL SISTEMA DEBE señalar el disco como causa.
2. CUANDO `nginx -t` falla EL SISTEMA DEBE no proponer reiniciarlo.
3. CUANDO el dominio apunta a otro servidor EL SISTEMA DEBE decirlo y no tocar este.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_rescue.py
```

### E8-T2 · Encontrar el plugin culpable
**Depende de:** E8-T1 · **Prioridad:** p0 · **Etiqueta:** `step-51-rescue-culpable`
**Ficheros:** `wie/rescue.py`, `tests/test_rescue.py`

**Terminado cuando**
1. CUANDO el error nombra un plugin y la pila nombra otro EL SISTEMA DEBE señalar el primero.
2. CUANDO no hay ruta y hay 16 plugins EL SISTEMA DEBE encontrarlo con 6 pruebas o menos.
3. CUANDO busca EL SISTEMA DEBE no ejecutar `deactivate` ni renombrar nada.
4. CUANDO el error está en un `mu-plugin` EL SISTEMA DEBE reconocerlo.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_rescue.py
```

### E8-T3 · Aplicar un arreglo y volver a mirar
**Depende de:** E8-T2, E1-T8, E2-T2 · **Prioridad:** p0 · **Etiqueta:** `step-52-rescue-arreglar`
**Ficheros:** `wie/rescue.py`, `tests/test_rescue.py`

**Terminado cuando**
1. CUANDO el arreglo no mejora la web EL SISTEMA DEBE deshacerlo antes de probar otro.
2. CUANDO hay dos plugins rotos EL SISTEMA DEBE arreglarlos en dos vueltas, con una pregunta cada una.
3. CUANDO se responde `n` EL SISTEMA DEBE salir con código 2 sin cambios.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_rescue.py
```

### E8-T4 · Disco lleno
**Depende de:** E8-T1 · **Prioridad:** p1 · **Etiqueta:** `step-53-rescue-disco`
**Ficheros:** `wie/rescue.py`, `tests/test_rescue.py`

**Terminado cuando**
1. CUANDO se lista el espacio EL SISTEMA DEBE no ofrecer borrar copias.
2. CUANDO se propone una limpieza EL SISTEMA DEBE decir que no se puede deshacer y preguntar por cada una.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_rescue.py
```

### E8-T5 · Prueba real y documentación
**Depende de:** E8-T3, E1-T9 · **Prioridad:** p1 · **Etiqueta:** `step-54-rescue-en-ci`
**Ficheros:** `tests/e2e/linux.sh`, `README.md`

En CI: crea un plugin `malo` con una función que no existe, actívalo escribiendo `active_plugins` con `wp option update … --format=json --skip-plugins`, ejecuta `wie rescue` y comprueba que la portada vuelve a responder 200.

**Terminado cuando**
1. CUANDO se lee `linux.sh` EL SISTEMA DEBE tener ese paso.
2. CUANDO se busca `wie rescue` en el README EL SISTEMA DEBE encontrarlo.

**Comprobar**
```bash
bash -n tests/e2e/linux.sh
grep -q "wie rescue" tests/e2e/linux.sh
grep -q "wie rescue" README.md
```

## Fuera de alcance

Reparar código de plugins, recuperar bases de datos InnoDB corruptas y entrar por la consola del proveedor.
