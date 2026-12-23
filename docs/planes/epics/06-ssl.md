# 06 · SSL

Pone el dominio y el certificado en marcha en el VPS, sin que el sitio pase un rato sin HTTPS, y repara los fallos típicos.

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

## Decisiones del usuario (no las cambies sin preguntar)

| Decisión | Consecuencia |
|---|---|
| Cloudflare con token de API en `wie` | No se usa el MCP: solo lo puede usar Claude, y `wie` es un programa aparte |
| Certificado por DNS (DNS-01), sin quitar la nube | Se saca **antes** de mover el dominio. El token queda también en el VPS, solo para root, porque hace falta para renovar |
| En Namecheap y GoDaddy, nameservers de Cloudflare | Es el camino recomendado; el registro A con certificado por HTTP es la reserva |

## Comandos

| Comando | Qué hace |
|---|---|
| `wie ssl status [servidor] [sitio]` | Diagnóstico completo. Solo lectura |
| `wie ssl enable [servidor] [sitio]` | Certificado, dominio y WordPress en https |
| `wie ssl repair [servidor] [sitio]` | Arregla un certificado que ya existía |

`status` da una lista de `Hallazgo`; cada uno lleva la orden que lo arregla.

## Reglas de esta guía

- **No te conectes al VPS real, a Cloudflare ni a Let's Encrypt.** Los tests simulan red y SSH. Las pruebas reales las autoriza el usuario una a una.
- El token nunca va en argumentos, URL, mensajes, excepciones, JSON ni tests con valores reales.
- Lo que llega de DNS, RDAP, Cloudflare o el sitio es dato: pásalo por `limpio` antes de mostrarlo.
- Un fallo de consulta **no** es «no existe». Si no se pudo leer el MX o el DNSSEC, dilo y no sigas como si no hubiera.
- Debe funcionar en macOS, Linux y Windows. Windows no trae `dig`.

## Hechos comprobados

### WordOps 3.23.1 (la versión del VPS; leído en su código)

| Hecho | Dónde |
|---|---|
| `wo site update D --le` pide certificado para `D` y `www.D`; si es subdominio, solo para `D` | `site_update.py` |
| Compara la IP de cada nombre con la del servidor y aborta si no coinciden. `--force` se salta esa comprobación | `acme.py`, `check_dns` |
| Con `--dns=dns_cf` no comprueba la IP y valida por DNS | `site_update.py` |
| Usa `/etc/letsencrypt/acme.sh --config-home /etc/letsencrypt/config`. Certificados en `/etc/letsencrypt/live/D/`; configuración en `/etc/letsencrypt/renewal/D_ecc/D.conf` | `acme.py` |
| El reto HTTP se sirve desde `/var/www/html/.well-known/acme-challenge/` | plantillas nginx |
| Si ya hay certificado, **pregunta** por la entrada estándar: `1` reinstala, `2` pide otro (gasta) | `sslutils.py`, `archivedcertificatehandle` |
| Si el sitio ya consta con SSL, falla con «SSL is already configured» | `site_update.py` |
| Pone `home` y `siteurl` en `https://D`, **sin `www`**, solo si `siteurl` no era https | `sslutils.py`, `siteurlhttps` |
| Su `search-replace` de http a https **no funciona**: falta un espacio entre los dos argumentos | `sslutils.py:103-104` |
| Al fallar sale con código 1; el motivo está en `/var/log/wo/wordops.log` | `logging.py`, `acme.py` |
| Guarda `/etc/letsencrypt` en un git local, así que el token queda en su historial | `acme.py`, `WOGit.add` |

La documentación de WordOps solo menciona la clave global (`CF_Key` y `CF_Email`). El token limitado funciona porque lo admite acme.sh.

### acme.sh

- `dns_cf` lee `CF_Token` y `CF_Zone_ID` del entorno. Con los dos, guarda el token **por dominio** en `D.conf`, con permisos 600 (comprobado desde la 3.0.4). Sin `CF_Zone_ID` lo guarda global y un dominio pisaría a otro.
- `--staging` usa los servidores de prueba de Let's Encrypt. `--config-home <carpeta>` aísla cuenta, certificados y configuración.
- Con sudo puede negarse a funcionar si falta `--force`.
- Hasta la 3.1.1, como mínimo, renovaba a los 60 días; la actual, a los 30.

### Let's Encrypt

- 5 validaciones fallidas por nombre, cuenta y hora (se recupera 1 cada 12 minutos).
- 5 certificados con los mismos nombres cada 7 días, contando los pedidos desde cualquier servidor (se recupera 1 cada 34 horas). Revocar no lo reinicia.
- Servidores de prueba: 200 fallos por hora, aparte de los reales.
- Al rechazar por límite, el mensaje incluye `retry after <fecha> UTC`.
- El reto HTTP va siempre al puerto 80, sigue hasta 10 redirecciones y prefiere IPv6 si hay AAAA.
- Desde el 2027-02-10 los certificados duran 64 días; desde el 2028-02-16, 45.

### Cloudflare (base `https://api.cloudflare.com/client/v4`)

| Uso | Petición | Permiso |
|---|---|---|
| Buscar zona | `GET /zones?name=ejemplo.com` → `id`, `status` (`pending`, `active`…), `name_servers` | Zone: Read |
| Listar registros | `GET /zones/{id}/dns_records?per_page=100&page=N` | DNS: Edit |
| Cambiar varios a la vez | `POST /zones/{id}/dns_records/batch` con `deletes`, `patches`, `puts`, `posts` (en ese orden, una sola transacción) | DNS: Edit |
| Leer modo SSL | `GET /zones/{id}/settings/ssl` y `/settings/ssl_automatic_mode` | Zone Settings: Edit |
| Cambiar modo SSL | `PATCH` a esas rutas con `{"value": …}`: primero `ssl_automatic_mode=custom`, luego `ssl=strict` | Zone Settings: Edit |
| Certificado público | `GET /zones/{id}/ssl/certificate_packs` (sin `status`, solo activos) → `hosts`, `status` | SSL and Certificates: Read |

- `ttl: 1` significa automático. Solo A, AAAA y CNAME admiten `proxied`.
- El modo SSL es de **toda la zona**, no de un nombre.
- Strict exige en el servidor un certificado vigente, de una CA pública o de Cloudflare Origin CA, y que cubra el nombre. Si no, error 526.
- Con modo Flexible, un servidor que redirige a https produce un bucle infinito.
- En una zona nueva, el certificado público tarda de 15 minutos a 24 h desde que se activa, aunque los registros estén en gris. Cubre la raíz y un nivel de subdominios.
- Cambiar nameservers con DNSSEC activo puede dejar el dominio inaccesible: primero se desactiva en el registrador.
- El escaneo de registros al crear la zona puede dejarse alguno.

### Otros

- **RDAP:** `https://data.iana.org/rdap/dns.json` da el servidor de cada TLD. Tienen `.com`, `.net`, `.org`, `.ec` y `.ar`; no tienen `.es`, `.mx`, `.co`, `.io`, `.cl`, `.pe` ni `.us`.
- **Nameservers:** `*.ns.cloudflare.com` es Cloudflare; `*.registrar-servers.com`, Namecheap; `*.domaincontrol.com`, GoDaddy.
- **Namecheap:** Domain List → Manage → Nameservers → Custom DNS → marca verde. Registros: Manage → Advanced DNS → Host Records.
- **Python de `wie`:** el módulo `ssl` valida bien con los certificados del sistema en macOS y distingue nombre incorrecto, autofirmado y caducado.

### Sin verificar: compruébalo o dilo

- El ensayo con acme.sh aislado (ver «Órdenes en el VPS») está deducido de su código; no se ha ejecutado.
- Los nombres del panel de GoDaddy (su ayuda rechaza lecturas automáticas). Usa un texto genérico: «en la configuración DNS del dominio, cambia los nameservers por unos propios».
- Reconocer un certificado de Cloudflare Origin CA por el texto `CloudFlare Origin` dentro del certificado.
- Cómo se comporta un reto HTTP con la nube naranja puesta: Cloudflare no lo documenta.


## Comportamiento de `enable`

Es repetible: mira el estado real y hace solo lo que falta. No guarda estado propio.

### Decisión inicial

| Situación | Qué hace |
|---|---|
| Zona en Cloudflare y activa | Camino principal, desde B |
| DNS en otro sitio | Menú: 1) pasarlo a Cloudflare (recomendado) → A; 2) dejarlo y cambiar el registro A → reserva; 3) seguir más tarde → código 2 |
| Zona en Cloudflare, pero el usuario no da token | Reserva, con las instrucciones manuales de Cloudflare |
| No se pudo consultar el DNS | Error claro; no se cambia nada |

### A. Pasar el DNS a Cloudflare

1. Pide al usuario que cree la zona en el panel de Cloudflare (plan Free) y espera a que pulse Enter.
2. Pide el token (B.1) y busca la zona.
3. Compara los registros de la zona con los del DNS actual (`comparar_zona`). Muestra los que faltan y, tras confirmar, los añade en gris.
4. `@` y `www` deben quedar **como están hoy, en gris y apuntando al hosting antiguo**. Si no, propone corregirlos. Así, cambiar los nameservers no altera nada para los visitantes. En gris, porque el certificado público de Cloudflare aún no existe.
5. Si hay registro DS, para: hay que desactivar DNSSEC en el registrador y volver cuando el DS ya no aparezca.
6. Muestra los dos `name_servers` y dónde pegarlos.
7. Espera a que la zona pase a `active`. Si el usuario no quiere esperar (hasta 24 h), imprime el comando para seguir y sale con código 2.
8. Continúa en B.

### B. Camino principal

1. **Token.** Llavero → si no hay, muestra el enlace y lo pide sin eco → lo prueba con `GET /zones?name=` → lo guarda.
2. **Comprobaciones que frenan:** MX al propio dominio, IP del VPS no pública, falta de sudo.
3. **Certificado.** Si el VPS ya sirve uno válido para todos los nombres, se salta. Si no:
   - 1.ª confirmación. Dice qué nombres cubre, que se aceptan las condiciones de Let's Encrypt y que **el token quedará en el VPS, solo para root**;
   - ensayo; si falla, muestra el motivo y para, sin haber gastado;
   - **un** intento real, sin reintentos;
   - comprueba el https por la IP del VPS, validando certificado y nombre. El éxito lo decide esta prueba, no el código de salida de `wo`.
4. **WordPress** (ver «Órdenes en el VPS»): https en `home` y `siteurl`, enlaces y cachés.
5. **Mover el dominio.** 2.ª confirmación, con la tabla antes → después:

   ```
   A      ejemplo.com   203.0.113.9 → 198.51.100.7   nube naranja
   CNAME  www           → ejemplo.com                nube naranja
   AAAA   ejemplo.com   2001:db8::1 → se quita
   SSL    full → strict
   ```

   Primero el lote de DNS y, justo después, el modo SSL.
6. **Comprobar desde fuera**, cada 10 s hasta 3 minutos. Si falla, o si el usuario pulsa Ctrl+C aquí, ofrece volver a los registros y al modo SSL anteriores.
7. **Renovación:** comprueba que está programada y que su fecha es anterior a la caducidad.
8. Resumen final.

### Nube naranja y strict: reglas exactas

- Si el certificado público de Cloudflare no está activo para algún nombre, ese nombre va **en gris** y se dice: «repite el comando cuando esté listo». El sitio funciona, porque el VPS ya tiene certificado.
- Antes de poner strict, si el modo no es ya `strict`, prueba el https de los demás registros con nube naranja. Si alguno no tiene certificado válido, o no se pudo comprobar, lo lista y pregunta «¿Poner strict igualmente? [s/n]», por defecto `n`.
- Con `n` y modo actual `full`: se queda en `full`.
- Con `n` y modo `flexible` u `off`: **no** se pone la nube naranja (habría bucle); `@` y `www` quedan en gris.

### Correo: MX al propio dominio

Típico de cPanel: `MX 0 ejemplo.com`. Al mover el A, el correo deja de llegar. Se detecta si el destino del MX es el dominio, `www`, o un CNAME hacia ellos.

- Si la IP actual ya es la del VPS, no se hace nada.
- Si no, propone A `mail` → IP antigua, en gris, y MX → `mail.ejemplo.com`. Si `mail` ya tiene A propio, se usa ese. Si el usuario no acepta, no se mueve el dominio.
- Avisa además de los CNAME que apuntan al dominio (`ftp`, `webmail`…): también pasarán al VPS.

### Reserva: registro A y certificado por HTTP

Aquí el orden cambia, porque Let's Encrypt necesita que el dominio ya llegue al VPS:

1. Dice qué poner: A `@` → IP, CNAME `www` → dominio, quitar AAAA antiguos. En Cloudflare, en gris. Avisa de que habrá unos minutos de aviso de certificado.
2. Espera a que los nameservers del dominio respondan la IP (cada 15 s, 10 minutos; luego pregunta si seguir).
3. Ensayo, un intento real y comprobación, como en B.3. Si el ensayo funcionó y WordOps se queja de la IP (aborta antes de gastar), se repite con `--force`.
4. WordPress y comprobación desde fuera.
5. En Cloudflare sin token: indica que ponga Full (strict) y luego la nube naranja.

### `wie ssl status [servidor] [sitio]`

Solo lectura: el diagnóstico completo y lo que haría `enable`. Cubre lo que BRIEFING pedía a `wie check-dns`.

### Salidas

- `status --json` y `enable --json` nunca cambian ni preguntan nada. Claves en español, como `salva`: `command`, `mode`, `dominio`, `dns`, `vps`, `wordpress`, `cloudflare`, `cambios`, `pendiente`.
- Cada elemento de `pendiente` lleva `recurso`, `tipo`, `evidencia`, `confianza`, `riesgo` y `recomendacion` (regla de AGENTS.md).
- Códigos: 0 todo bien, 1 error, 2 algo pendiente o cancelado.


## Comportamiento de `repair`

Mira en este orden, propone **un** arreglo, pregunta, lo aplica y vuelve a mirar.

| Qué ve | Arreglo |
|---|---|
| nginx sirve un certificado distinto o más viejo que el de `live/D/fullchain.pem` | `nginx -t && systemctl reload nginx`. No gasta intentos |
| Hay certificado válido en `live/D` y el sitio no lo usa | `printf '1\n' \| wo site update D --le`: lo reinstala sin pedir otro |
| Caducado o a menos de 30 días | Renovar (abajo) |
| Falta `www` y es el dominio principal | Pedir uno nuevo con los dos nombres (abajo) |
| No hay renovación programada | WordOps: `/etc/letsencrypt/acme.sh --home /etc/letsencrypt --config-home /etc/letsencrypt/config --install-cronjob`. Certbot: `systemctl enable --now certbot.timer` |
| Error 526 en público y certificado del VPS malo | Lo mismo que caducado. **No** cambies el modo SSL de Cloudflare: bajarlo a Full esconde el fallo |
| Bucle de redirecciones con modo `flexible` | Certificado válido en el VPS y después `strict`, con las reglas de `enable` |
| Contenido mixto (`http://D` en la portada) | El punto 3 de «WordPress»: `_reemplazar_url` |
| Límite de Let's Encrypt | Muestra la fecha de `retry after` y para. No hay arreglo antes |

**Renovar con WordOps.** El reto por HTTP no llega si la nube naranja redirige o el dominio no apunta al VPS:

```sh
/etc/letsencrypt/acme.sh --home /etc/letsencrypt --config-home /etc/letsencrypt/config --renew -d D --ecc --force 2>&1
```

- Antes, el ensayo de `enable` con el mismo método que use el certificado (`Le_Webroot='dns_cf'` es DNS). Si el ensayo falla, no se renueva.
- Si estaba por HTTP y el dominio pasa por Cloudflare, ofrece pasar a DNS: pide el token y emite como en `enable`.
- **Un** intento real. Después, `nginx -t && systemctl reload nginx` y `certificado_servido`.

**Pedir uno nuevo con los dos nombres:** la misma orden del ensayo, sin `--staging` y con `--config-home /etc/letsencrypt/config`; después `--install-cert -d D --ecc --key-file /etc/letsencrypt/live/D/key.pem --fullchain-file /etc/letsencrypt/live/D/fullchain.pem --reloadcmd 'systemctl reload nginx'`. Copia antes `live/D` con `copia.fichero(..., root=True)`.

**Certbot:** `certbot renew --cert-name D --dry-run` y, si va bien, `certbot renew --cert-name D --force-renewal`.

**Sin verificar:** las órdenes de `repair` están deducidas del código de WordOps y acme.sh; no se han ejecutado.

## Ficheros y funciones

### `wie/domain.py` (ya existe desde la guía 01; se amplía)

```python
@dataclass
class Respuesta:
    datos: list[str]          # solo el tipo pedido, sin punto final
    zona: str | None          # dueño del SOA, en la respuesta o en la autoridad

def consultar(nombre, tipo, servidor="1.1.1.1") -> Respuesta | None
    # None = no se pudo consultar. NXDOMAIN o sin datos = Respuesta([]).

def zona_de(dominio) -> str | None        # dueño del SOA: blog.ejemplo.com -> ejemplo.com
def nombres_del_sitio(dominio, zona)      # [D, www.D] si D es la zona; si no, [D]
def registrador(zona) -> str | None       # RDAP; None si el TLD no tiene o falla
def proveedor_dns(nameservers) -> str     # "Cloudflare", "Namecheap", "GoDaddy" u "otro"
def mx_al_propio_dominio(dominio) -> list[str] | None
def diagnosticar(dominio, ip_vps) -> Diagnostico
def comparar_zona(zona, ns_actuales, registros_cf) -> list[dict]   # los que faltan
def esperar(condicion, cada, maximo) -> bool
```

- `consultar` usa `dig +noall +comments +answer +authority <tipo> <nombre> @<servidor>`. El estado está en la línea `status: X`: solo `NOERROR` y `NXDOMAIN` son respuesta válida. No uses `+short`: oculta los errores. Cada registro es `nombre ttl clase tipo datos` (`split(None, 4)`).
- Sin `dig`, DNS por HTTPS como ahora: `Status` 0 o 3 es válido; registros en `Answer` y `Authority`. Códigos: A 1, NS 2, CNAME 5, SOA 6, MX 15, TXT 16, AAAA 28, DS 43, CAA 257. No permite preguntar a un nameserver concreto: avisa de que puede haber caché.
- `registrador`: lee `dns.json` de IANA, pide `<servidor>domain/<zona>` y busca en `entities` la que tenga `registrar` en `roles`; el nombre está en `vcardArray[1]`, en el elemento `fn`, posición 3.
- `comparar_zona` pregunta a un nameserver actual por A, AAAA, CNAME, MX y TXT de estos nombres: `@`, `www`, `mail`, `webmail`, `smtp`, `imap`, `pop`, `ftp`, `cpanel`, `autodiscover`, `autoconfig`, `_dmarc` y, con `._domainkey`: `default`, `google`, `selector1`, `selector2`, `k1`, `s1`, `s2`, `mail`, `dkim`. Pregunta antes por un nombre al azar: si responde, hay comodín, y las respuestas iguales a esa se ignoran. **Avisa siempre** de que puede haber registros con otros nombres, sobre todo DKIM: hay que comparar con el panel antiguo.

### `wie/cloudflare.py` (nuevo)

```python
class CloudflareError(Exception): ...

class Cliente:
    def __init__(self, token)                  # repr sin token
    def _pedir(self, metodo, ruta, cuerpo=None)
    def zona(self, nombre) -> dict | None
    def registros(self, zona_id) -> list[dict]          # recorre todas las páginas
    def aplicar_lote(self, zona_id, lote)
    def modo_ssl(self, zona_id) -> tuple[str, str]      # (ssl, automático)
    def poner_modo_ssl(self, zona_id, modo, automatico="custom")
    def certificado_publico(self, zona_id, nombre) -> bool

def enlace_token(dominio) -> str
def obtener_token(zona) -> tuple[Cliente, dict] | None
def calcular_cambios(registros, dominio, nombres, ip, naranja: dict[str, bool]) -> dict
def calcular_vuelta(actuales, anteriores, nombres) -> dict
```

- Errores: lee `errors[].message` del JSON. Con 401 o 403, «al token le falta un permiso o no incluye este dominio», y la lista de permisos.
- Token: formato `^[A-Za-z0-9_-]{30,200}$` antes de usarlo. Se pide con `typer.prompt(hide_input=True)`, como la clave en `importar._pedir_admin`. Llavero: `plataforma.llavero_guardar("wie-cloudflare", zona, token)` y `llavero_leer`. Sin llavero, se pide cada vez.
- Enlace: `https://dash.cloudflare.com/profile/api-tokens?` más `urlencode` de `permissionGroupKeys` (JSON), `accountId=*`, `zoneId=all` y `name=wie <dominio>`:

  ```json
  [{"key":"zone","type":"read"},{"key":"dns","type":"edit"},
   {"key":"zone_settings","type":"edit"},{"key":"ssl_and_certificates","type":"read"}]
  ```

  Di al usuario que en «Zone Resources» elija **solo ese dominio**.
- `calcular_cambios` es una función pura. Solo mira A, AAAA y CNAME de los nombres del sitio; **nunca** toca otros registros:

| Hay | Resultado |
|---|---|
| Un A | `patches`: contenido, `proxied`, `ttl: 1` |
| Varios A | Se cambia el primero y se borran los demás |
| AAAA | Se borra |
| CNAME en la raíz | Se borra y se crea el A |
| Nada en la raíz | Se crea el A |
| `www` con CNAME | Se cambia a `ejemplo.com` |
| `www` con A o AAAA | Se borran y se crea el CNAME |
| `www` no existe | Se crea el CNAME |
| Subdominio | Solo un A para ese nombre |
| Ya está todo igual | Lote vacío: no se llama a la API |

- `calcular_vuelta`: borra los A, AAAA y CNAME actuales de esos nombres y crea los anteriores con `type`, `name`, `content`, `proxied` y `ttl`. Guarda la lista anterior **antes** de aplicar y muéstrala.

### `wie/certificate.py` (puede existir ya con `certificado_servido`, de la guía 03)

Contiene `ssl_app = typer.Typer(...)`, registrado como `ssl` igual que `salva_app` en `wie/salva.py:52`. No llames `ssl.py` al módulo: taparía el de Python.

```python
from wie.session import WieError      # no hace falta otra clase de error

def certificado_servido(nombre, ip, puerto=443) -> dict
    # {"valido", "nombres", "emisor", "caduca", "motivo"}
def pedir(url, ips: dict[str, str]) -> dict
    # {"codigo", "saltos", "final", "cuerpo", "error"}
def estado_vps(remoto, dominio) -> dict
def ensayar(remoto, ctx) -> tuple[bool, str]
def emitir(remoto, ctx) -> tuple[bool, str]
def wordpress_https(remoto, dominio) -> dict
def comprobar_publico(remoto, dominio, nombres) -> list[str]     # problemas; [] = bien
def activar(s) -> int                                            # código de salida
```

`certificado_servido`, probado en el Python de `wie`:

```python
ctx = ssl.create_default_context()
try:
    with socket.create_connection((ip, puerto), 10) as s, \
         ctx.wrap_socket(s, server_hostname=nombre) as t:
        cert = t.getpeercert()   # notAfter, subjectAltName, issuer
except ssl.SSLCertVerificationError as exc:
    motivo = exc.verify_message
except OSError as exc:
    motivo = f"no responde en el puerto {puerto} ({exc})"
```

Si el puerto 443 no responde desde fuera, recuerda abrirlo en el cortafuegos del VPS y en el del proveedor (en OCI, la Security List).

`pedir` usa `curl -sS -L --max-redirs 5 --max-time 30`, un `--resolve host:puerto:ip` por nombre y puerto, y `-w '\n%{http_code} %{num_redirects} %{url_effective}'`. **Sin `-k`.**


### `wie/importar.py`

| Cambio | Dónde |
|---|---|
| `_probar_web`: el https solo cuenta como bueno si `certificado_servido` es válido. Hoy usa `-k` y puede dar por buena la web de otro sitio del VPS. Un https sin certificado no es un fallo si http responde | `_probar_web` |
| Mostrar en el resumen quién lleva el DNS y a dónde apunta. Si no está en Cloudflare, avisar: «el cambio de DNS tarda hasta 24 h; hazlo antes con `wie ssl enable` para que la copia no se quede vieja» | `_mostrar_resumen` |
| Sustituir la explicación del DNS y la línea de SSL por «¿Preparar ahora el certificado y el dominio? [s/n]», por defecto `n`. Con `s`, `certificate.activar(s)`; con `n`, imprime el comando | `_ejecutar` |

- `certificate.py` importa de `importar.py`. Al revés, el `import` va **dentro** de la función, para evitar el ciclo.
- Un fallo del SSL **no revierte la importación**: captura `WieError`, muestra el motivo y cómo seguir.

## Órdenes en el VPS

`D` es el dominio; `Z`, el id de la zona. Todo valor pasa por `shlex.quote`. El token entra por stdin con `como_root(script, entrada=(token + "\n").encode())`. Antes de mostrar cualquier salida, sustituye el token por `***`.

**Estado (solo lectura).** Emite líneas `WIE\tclave\tvalor` y léelas con `_parse_claves`:
- `wo --version`; si existe `/etc/letsencrypt/acme.sh`; nginx, apache2 o httpd activos; `certbot --version` y `certbot plugins`.
- `openssl x509 -noout -enddate -issuer -ext subjectAltName` de `/etc/letsencrypt/live/D/fullchain.pem`. Un emisor con `STAGING` no vale.
- De `/etc/letsencrypt/renewal/D_ecc/D.conf`, **solo** `grep -E '^(Le_NextRenewTime|Le_Webroot)='`. Ese fichero contiene el token: no lo leas entero nunca.
- Renovación: `crontab -l` con `acme.sh`; `systemctl list-timers --all` o `/etc/cron.d/certbot`.

**Ensayo con WordOps:**

```sh
IFS= read -r CF_Token; export CF_Token; export CF_Zone_ID=Z
T=$(mktemp -d) || exit 1
trap 'rm -rf "$T"' EXIT
/etc/letsencrypt/acme.sh --home /etc/letsencrypt --config-home "$T" --issue --staging \
  --force --dns dns_cf -d D -d www.D -k ec-256 2>&1
```

En la reserva, sin las líneas del token y con `-w /var/www/html` en vez de `--dns dns_cf`.

**Real con WordOps:**

```sh
IFS= read -r CF_Token; export CF_Token; export CF_Zone_ID=Z
wo site update D --le --dns=dns_cf </dev/null 2>&1
```

- `</dev/null` a propósito: si WordOps preguntase algo, falla en vez de gastar un certificado.
- Si `live/D` ya tiene un certificado válido para todos los nombres pero el sitio no lo usa: `printf '1\n' | wo site update D --le` lo reinstala sin pedir otro.
- Si falla, busca en las últimas 200 líneas de `/var/log/wo/wordops.log` las que tengan `retry after`, `rateLimited`, `Verify error` o `error`.
- Certificado caducado en un sitio que ya consta con SSL: es trabajo de `wie ssl repair`.

**Sin WordOps:** certbot, con instalador `nginx` o `apache` según el que esté activo.

```sh
umask 077; mkdir -p /etc/letsencrypt; F=/etc/letsencrypt/wie-cloudflare-D.ini
IFS= read -r T; printf 'dns_cloudflare_api_token = %s\n' "$T" > "$F"

certbot certonly --dry-run -a dns-cloudflare --dns-cloudflare-credentials "$F" \
  -d D -d www.D -n --agree-tos --register-unsafely-without-email
certbot run -a dns-cloudflare -i nginx --dns-cloudflare-credentials "$F" --cert-name D \
  -d D -d www.D -n --agree-tos --register-unsafely-without-email --redirect --keep-until-expiring
```

- Si el ensayo falla y el fichero del token no existía antes, bórralo.
- En la reserva, `-a nginx` o `-a apache`, sin credenciales.
- Si falta certbot o el plugin y hay `apt-get`, ofrece instalar `certbot python3-certbot-dns-cloudflare` y `python3-certbot-nginx` o `python3-certbot-apache`. Sin apt, di qué instalar y para.

**WordPress**, como dueño del sitio, con `remoto.run` y `wpx`:
1. Lee `home` y `siteurl` **antes** de emitir: WordOps puede quitar el `www`.
2. Después de emitir, `wpx option update home` y `siteurl` con esos mismos valores en `https://`.
3. `_reemplazar_url` para `D` y `www.D` con estos pares: `http://X` → `https://X` y `http:\/\/X` → `https:\/\/X` (JSON escapado de Divi y Elementor).
4. `vaciar(s, poner_prefijo=True)`: se ha cambiado la base de datos.

**Prueba de que el dominio llega al VPS:** crea `$R/wie-<token al azar>.txt` como dueño, pídelo por `https://D/…` resolviendo con 1.1.1.1, compara el contenido y bórralo en un `finally`.

**Comprobación pública:** `http://D`, `https://D` y, si procede, las dos con `www` acaban en el `home` https con 200; `https://<home>/wp-login.php` da 200; la portada no contiene `src="http://D` ni `href="http://D`; ningún código 52x.


## Errores que no debes cometer

- Reintentar la emisión real, o hacerla sin ensayo correcto justo antes.
- Pedir un certificado cuando ya hay uno válido.
- Mover el dominio antes de que el VPS sirva https válido por su IP (camino principal).
- Poner strict sin mirar los demás subdominios de la zona.
- Decir «no toques los MX: el correo sigue igual», como hace hoy `_explicar_dns`. Es falso si el MX apunta al propio dominio.
- Comprobar `www` en un subdominio: hoy `_evaluar_dns` lo hace siempre.
- Dar por buena la IP de SSH sin mirar `ipaddress.ip_address(ip).is_global`. Si no es pública, pregunta la IP.
- Mostrar `D.conf`, el `.ini` de certbot o el registro de WordOps enteros.

- Bajar el modo SSL de Cloudflare para tapar un error 526.

## Tareas

### E6-T1 · Diagnóstico y `wie ssl status`
**Depende de:** E1-T4, E1-T5 · **Prioridad:** p0 · **Etiqueta:** `step-37-ssl-estado`
**Ficheros:** `wie/domain.py`, `wie/certificate.py`, `wie/cli.py`, `tests/test_domain.py`, `tests/test_certificate.py`

**Terminado cuando**
1. CUANDO el DNS apunta al servidor viejo, a Cloudflare con proxy o al VPS EL SISTEMA DEBE distinguir los tres casos.
2. CUANDO la consulta da SERVFAIL EL SISTEMA DEBE devolver `None`; con NXDOMAIN, una lista vacía.
3. CUANDO el dominio es un subdominio EL SISTEMA DEBE no comprobar `www`.
4. CUANDO el MX apunta al propio dominio EL SISTEMA DEBE avisar de que el correo dejaría de llegar.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_domain.py tests/test_certificate.py
```

### E6-T2 · Cliente de Cloudflare y cálculo de cambios
**Depende de:** E6-T1 · **Prioridad:** p0 · **Etiqueta:** `step-38-ssl-cloudflare`
**Ficheros:** `wie/cloudflare.py`, `tests/test_cloudflare.py`

**Terminado cuando**
1. CUANDO se da cada fila de la tabla de `calcular_cambios` EL SISTEMA DEBE devolver ese lote.
2. CUANDO falla una petición EL SISTEMA DEBE no incluir el token en la excepción, el `repr` ni la salida.
3. CUANDO todo está ya igual EL SISTEMA DEBE no llamar a la API de cambios.
4. CUANDO hay más de 100 registros EL SISTEMA DEBE leer todas las páginas.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_cloudflare.py
```

### E6-T3 · Ensayo, emisión y WordPress en https
**Depende de:** E6-T2, E2-T2, E1-T8 · **Prioridad:** p0 · **Etiqueta:** `step-39-ssl-emitir`
**Ficheros:** `wie/certificate.py`, `tests/test_certificate.py`

**Terminado cuando**
1. CUANDO falla el ensayo EL SISTEMA DEBE no ejecutar la orden real.
2. CUANDO el ensayo va bien EL SISTEMA DEBE ejecutar la orden real exactamente una vez.
3. CUANDO ya hay un certificado válido EL SISTEMA DEBE no pedir otro.
4. CUANDO Let's Encrypt rechaza por límite EL SISTEMA DEBE mostrar la fecha y no reintentar.
5. CUANDO el sitio usa `www` EL SISTEMA DEBE conservarlo en `home` y `siteurl`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_certificate.py
```

### E6-T4 · Mover el dominio con vuelta atrás
**Depende de:** E6-T3 · **Prioridad:** p0 · **Etiqueta:** `step-40-ssl-mover`
**Ficheros:** `wie/certificate.py`, `tests/test_certificate.py`

`wie ssl enable` queda completo para zonas activas en Cloudflare.

**Terminado cuando**
1. CUANDO la comprobación pública falla EL SISTEMA DEBE ofrecer restaurar los registros y el modo SSL anteriores.
2. CUANDO otro subdominio con nube naranja no tiene https válido EL SISTEMA DEBE preguntar antes de poner strict.
3. CUANDO el modo es `flexible` y se responde `n` EL SISTEMA DEBE dejar `@` y `www` en gris.
4. CUANDO se usa `--json` EL SISTEMA DEBE no preguntar ni cambiar nada.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_certificate.py tests/test_cloudflare.py
```

### E6-T5 · Pasar a Cloudflare y camino de reserva
**Depende de:** E6-T4 · **Prioridad:** p1 · **Etiqueta:** `step-41-ssl-nameservers`
**Ficheros:** `wie/certificate.py`, `wie/domain.py`, `tests/test_certificate.py`, `tests/test_domain.py`

**Terminado cuando**
1. CUANDO el dominio tiene DNSSEC activo EL SISTEMA DEBE no pedir el cambio de nameservers.
2. CUANDO faltan registros de correo en la zona nueva EL SISTEMA DEBE listarlos antes de seguir.
3. CUANDO hay comodín EL SISTEMA DEBE ignorar las respuestas iguales a él.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_certificate.py tests/test_domain.py
```

### E6-T6 · Reparar un certificado
**Depende de:** E6-T3 · **Prioridad:** p1 · **Etiqueta:** `step-42-ssl-reparar`
**Ficheros:** `wie/certificate.py`, `tests/test_certificate.py`

**Terminado cuando**
1. CUANDO nginx sirve un certificado más viejo que el del disco EL SISTEMA DEBE recargar nginx sin pedir otro.
2. CUANDO `nginx -t` falla EL SISTEMA DEBE no recargar.
3. CUANDO está caducado y el ensayo falla EL SISTEMA DEBE no renovar.
4. CUANDO hay error 526 EL SISTEMA DEBE no cambiar el modo SSL de Cloudflare.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_certificate.py
```

### E6-T7 · Ofrecer el SSL al importar
**Depende de:** E6-T4 · **Prioridad:** p1 · **Etiqueta:** `step-43-ssl-en-importar`
**Ficheros:** `wie/importar.py`, `tests/test_importar.py`, `tests/e2e/linux.sh`

La prueba de importar envía hoy `ci7x_\nn\ns\n1\ns\n`. El `1` respondía al menú de DNS; ahora será `n` a «¿Preparar ahora…?».

**Terminado cuando**
1. CUANDO el SSL falla EL SISTEMA DEBE conservar la importación y decir cómo seguir.
2. CUANDO se responde `n` EL SISTEMA DEBE imprimir el comando `wie ssl enable`.

**Comprobar**
```bash
uv run --no-project pytest -q tests/test_importar.py
bash -n tests/e2e/linux.sh
```

### E6-T8 · Documentar SSL
**Depende de:** E6-T5, E6-T6, E6-T7 · **Prioridad:** p1 · **Etiqueta:** `step-44-ssl-documentar`
**Ficheros:** `README.md`, `BRIEFING.md`, `docs/caso-01.md`

README: los tres comandos, el token y cómo retirarlo. Borrar el fichero del VPS no basta, porque WordOps lo guarda en git: hay que revocarlo en Cloudflare. BRIEFING §7: el DNS se puede cambiar por API, siempre con aprobación.

**Terminado cuando**
1. CUANDO se busca `wie ssl enable` en el README EL SISTEMA DEBE encontrarlo junto a cómo revocar el token.

**Comprobar**
```bash
grep -q "wie ssl enable" README.md
grep -qi "revoc" README.md
```

## Pruebas reales (después, cada una con permiso del usuario)

1. `wie ssl status` de un sitio (solo lectura).
2. Un subdominio de prueba, de principio a fin, en una zona que ya esté en strict; borrarlo después. Aquí se comprueba por primera vez el ensayo con acme.sh.
3. Una importación real.

## Fuera de alcance

Crear la zona o cambiar nameservers por API, HSTS, y paneles como cPanel o Plesk.

## Fuentes

- Let's Encrypt: [límites](https://letsencrypt.org/docs/rate-limits/), [servidores de prueba](https://letsencrypt.org/docs/staging-environment/), [retos](https://letsencrypt.org/docs/challenge-types/), [de 90 a 45 días](https://letsencrypt.org/2025/12/02/from-90-to-45)
- Cloudflare: [modos SSL](https://developers.cloudflare.com/ssl/origin-configuration/ssl-modes/), [lote de DNS](https://developers.cloudflare.com/api/resources/dns/subresources/records/), [enlace de token](https://developers.cloudflare.com/fundamentals/api/how-to/account-owned-token-template/), [Universal SSL](https://developers.cloudflare.com/ssl/edge-certificates/universal-ssl/enable-universal-ssl/), [cambio de nameservers](https://developers.cloudflare.com/dns/zone-setups/full-setup/setup/)
- Código: [WordOps 3.23.1](https://github.com/WordOps/WordOps/tree/v3.23.1/wo), [acme.sh `dns_cf`](https://github.com/acmesh-official/acme.sh/blob/master/dnsapi/dns_cf.sh)
- [Certbot](https://eff-certbot.readthedocs.io/en/stable/using.html) y [su plugin de Cloudflare](https://certbot-dns-cloudflare.readthedocs.io/)
