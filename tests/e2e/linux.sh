#!/usr/bin/env bash
# Prueba de punta a punta en un Linux desechable (CI): la misma máquina hace de
# computadora (cliente `wie`) y de VPS (SSH, MariaDB, WordPress, systemd).
# Instala paquetes, cambia /var/www y monta un volumen: no la ejecutes en tu equipo.
set -Eeuo pipefail
trap 'echo "Falló la línea $LINENO: $BASH_COMMAND" >&2' ERR

if [ "${CI:-}" != "true" ]; then
  echo "Solo para CI: modifica el sistema." >&2
  exit 1
fi

REPO=$PWD
WPCLI_VERSION=${WPCLI_VERSION:-3.0.1}
USUARIO=$(id -un)
paso() { printf '\n=== %s\n' "$*"; }

paso "Servidor: MariaDB, SSH, WordPress CLI"
sudo systemctl stop mysql 2>/dev/null || true
sudo DEBIAN_FRONTEND=noninteractive apt-get purge -y -qq 'mysql-*' >/dev/null 2>&1 || true
sudo rm -rf /etc/mysql /var/lib/mysql
sudo apt-get update -qq
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq mariadb-server openssh-server mawk >/dev/null
# El awk y el sh que trae un Ubuntu Server: la imagen de CI puede traer gawk.
sudo update-alternatives --set awk /usr/bin/mawk >/dev/null
[ "$(basename "$(readlink -f "$(command -v awk)")")" = mawk ]
[ "$(basename "$(readlink -f /bin/sh)")" = dash ]
sudo systemctl start mariadb
php -m | grep -qi mysqli || sudo apt-get install -y -qq php-cli php-mysql >/dev/null
# Antes de arrancar la web, que solo carga las extensiones al empezar.
PHP_V=$(php -r 'echo PHP_MAJOR_VERSION, ".", PHP_MINOR_VERSION;')
php -r 'exit(extension_loaded("redis") ? 0 : 1);' || sudo apt-get install -y -qq "php$PHP_V-redis" >/dev/null
php -r 'exit(extension_loaded("redis") ? 0 : 1);'
sudo curl -fsSL -o /usr/local/bin/wp \
  "https://github.com/wp-cli/wp-cli/releases/download/v$WPCLI_VERSION/wp-cli-$WPCLI_VERSION.phar"
sudo chmod 755 /usr/local/bin/wp

# Como en el VPS real: /var/www es un enlace a otra carpeta.
sudo mv /var/www /srv/web 2>/dev/null || sudo mkdir -p /srv/web
sudo ln -s /srv/web /var/www

# Volumen aparte para las salvas.
truncate -s 2G "$RUNNER_TEMP/volumen.img"
mkfs.ext4 -q -F "$RUNNER_TEMP/volumen.img"
sudo mkdir -p /mnt/salvas
sudo mount -o loop "$RUNNER_TEMP/volumen.img" /mnt/salvas

# Acceso SSH por clave a esta misma máquina.
chmod 755 "$HOME"
mkdir -p "$HOME/.ssh"
chmod 700 "$HOME/.ssh"
CLAVE="$HOME/.ssh/wie_ci"
ssh-keygen -q -t ed25519 -N '' -f "$CLAVE"
cat "$CLAVE.pub" >> "$HOME/.ssh/authorized_keys"
chmod 600 "$HOME/.ssh/authorized_keys"
sudo systemctl start ssh
ssh-keyscan -H 127.0.0.1 >> "$HOME/.ssh/known_hosts" 2>/dev/null
DESTINO="$USUARIO@127.0.0.1"
ssh -i "$CLAVE" -o BatchMode=yes "$DESTINO" true

base_de_datos() {
  sudo mariadb -e "CREATE DATABASE $1; CREATE USER '$1'@'localhost' IDENTIFIED BY 'solo-ci'; GRANT ALL ON $1.* TO '$1'@'localhost';"
}

# Con el `tar` del sistema: `wp core download` de WP-CLI 2.12.0 corta las rutas de más de
# 100 caracteres, y el núcleo queda con ficheros que `wie check` da por alterados.
curl -fsSL -o "$RUNNER_TEMP/wordpress.tar.gz" https://wordpress.org/latest.tar.gz

crear_sitio() { # carpeta_web  base_de_datos  url  prefijo  [paquete de WordPress]
  local raiz=$1 bd=$2 url=$3 prefijo=$4 paquete=${5:-$RUNNER_TEMP/wordpress.tar.gz}
  base_de_datos "$bd"
  mkdir -p "$raiz"
  tar -xzf "$paquete" -C "$raiz" --strip-components=1
  wp config create --path="$raiz" --dbname="$bd" --dbuser="$bd" --dbpass=solo-ci \
    --dbprefix="$prefijo" --quiet
  wp config set DISABLE_WP_CRON true --raw --path="$raiz" --quiet
  wp core install --path="$raiz" --url="$url" --title="Sitio $bd" --admin_user=admin \
    --admin_password=solo-ci-clave --admin_email=admin@example.com --skip-email --quiet
}

paso "Tres sitios: el que se salva, el que se exporta y uno limpio donde importar"
for sitio in prueba destino; do
  temporal="$RUNNER_TEMP/$sitio"
  crear_sitio "$temporal" "$sitio" "http://$sitio.test" wp_
  sudo mkdir -p "/var/www/$sitio.test/conf/nginx"
  sudo cp -a "$temporal" "/var/www/$sitio.test/htdocs"
  sudo mv "/var/www/$sitio.test/htdocs/wp-config.php" "/var/www/$sitio.test/wp-config.php"
  # Como en WordOps: toda la carpeta del sitio es de www-data.
  sudo chown -R www-data:www-data "/var/www/$sitio.test"
done
ORIGEN="$HOME/domains/origen.test/public_html"
ls -ld "$HOME" "$HOME"/domains 2>&1 || true
mkdir -p "$ORIGEN"
crear_sitio "$ORIGEN" origen "http://origen.test" orig_
wp post create --path="$ORIGEN" --post_title="Entrada que debe viajar" --post_status=publish --quiet
mkdir -p "$ORIGEN/wp-content/uploads"
echo "fichero que debe viajar" > "$ORIGEN/wp-content/uploads/viaja.txt"

paso "Servidor web en el puerto 80"
cat > "$RUNNER_TEMP/router.php" <<'PHP'
<?php
$host = explode(':', $_SERVER['HTTP_HOST'])[0];
$raiz = "/var/www/$host/htdocs";
if (!preg_match('/^[a-z]+\.test$/', $host) || !is_dir($raiz)) { http_response_code(404); return true; }
chdir($raiz);
$_SERVER['DOCUMENT_ROOT'] = $raiz;
$_SERVER['SCRIPT_NAME'] = '/index.php';
$_SERVER['SCRIPT_FILENAME'] = "$raiz/index.php";
require "$raiz/index.php";
PHP
sudo env PHP_CLI_SERVER_WORKERS=4 sh -c "nohup $(command -v php) -S 127.0.0.1:80 '$RUNNER_TEMP/router.php' >'$RUNNER_TEMP/web.log' 2>&1 &"
sleep 2
curl -fsS -o /dev/null --resolve prueba.test:80:127.0.0.1 http://prueba.test/

paso "Instalar wie como dice el README"
uv tool install -q --python 3.12 -e "$REPO"
export PATH="$HOME/.local/bin:$PATH"
wie --version
cd "$RUNNER_TEMP"

wpp() { sudo -u www-data wp --path=/var/www/prueba.test/htdocs "$@"; }
huella() { sudo find /var/www/prueba.test/htdocs/wp-content/uploads -type f -exec sha256sum {} + | sort | sha256sum; }

paso "salva: plan (debe ver el volumen real)"
wie salva programar "$DESTINO" -i "$CLAVE" --json | tee plan.json
grep -q '/mnt/salvas/wie-salvas' plan.json

paso "salva programar"
echo s | wie salva programar "$DESTINO" -i "$CLAVE" --sitio prueba.test \
  --destino /mnt/salvas/wie-salvas --hora 03:00
systemctl is-active wie-salva.timer
sudo test -x /usr/local/lib/wie/restic
wie backup status "$DESTINO" -i "$CLAVE"

paso "El servicio de systemd hace la salva como lo hará de noche"
sudo systemctl start wie-salva.service
[ "$(systemctl show -p Result --value wie-salva.service)" = success ]

paso "Restaurar: cambiar el sitio y volver atrás"
sudo mkdir -p /var/www/prueba.test/htdocs/wp-content/uploads
echo original | sudo tee /var/www/prueba.test/htdocs/wp-content/uploads/dato.txt >/dev/null
wpp option update blogname "Antes del cambio" --quiet
wie salva ahora "$DESTINO" -i "$CLAVE"
ANTES=$(huella)
wpp option update blogname "Despues del cambio" --quiet
echo cambiado | sudo tee /var/www/prueba.test/htdocs/wp-content/uploads/dato.txt >/dev/null
# La lista va de la más nueva a la más vieja: la 1 es la que se acaba de hacer.
printf '1\ns\nn\n' | wie salva restaurar "$DESTINO" -i "$CLAVE" 2>&1 | tee restaurar.log
[ "$(wpp option get blogname)" = "Antes del cambio" ]
[ "$(huella)" = "$ANTES" ]
[ "$(sudo stat -c %U /var/www/prueba.test/htdocs)" = www-data ]
if grep -qE "La web no responde|No pude probar la web" restaurar.log; then exit 1; fi

wie salva probar "$DESTINO" -i "$CLAVE"
wie salva lista "$DESTINO" -i "$CLAVE"

paso "undo: copiar un plugin y wp_options, cambiarlos y volver atrás"
PLUGIN=/var/www/prueba.test/htdocs/wp-content/plugins/wie-ci
sudo -u www-data mkdir "$PLUGIN"
printf '<?php\n// Plugin Name: wie-ci\n' | sudo -u www-data tee "$PLUGIN/wie-ci.php" >/dev/null
wpp plugin activate wie-ci --quiet
wpp option add wie_ci antes --quiet
ANTES=$(sudo sha256sum "$PLUGIN/wie-ci.php")
# Con el Python donde está instalado wie: todavía no hay comando que cree una copia.
"$(uv tool dir)/wie/bin/python" - "$DESTINO" "$CLAVE" <<'PY'
import sys
from pathlib import Path

from wie.session import abrir_sitio
from wie.undo import Copia

servidor, clave = sys.argv[1], Path(sys.argv[2])
with abrir_sitio(servidor, "prueba.test", clave, None, comando="e2e", as_json=False, escribe=True) as s:
    copia = Copia.crear(s, "e2e")
    copia.carpeta("wp-content/plugins/wie-ci")
    copia.tablas(["wp_options"])
    copia.terminar()
PY
echo '// cambiado' | sudo -u www-data tee -a "$PLUGIN/wie-ci.php" >/dev/null
wpp option update wie_ci despues --quiet
# Respuestas: la única copia y confirmar.
printf '1\ns\n' | wie undo "$DESTINO" prueba.test -i "$CLAVE" 2>&1 | tee undo.log
[ "$(sudo sha256sum "$PLUGIN/wie-ci.php")" = "$ANTES" ]
[ "$(sudo stat -c %U "$PLUGIN/wie-ci.php")" = www-data ]
[ "$(wpp option get wie_ci)" = antes ]

paso "sites: el sitio queda guardado, se entra solo por el dominio y se olvida"
wie sites list --json | tee sites.json
grep -q '"prueba.test"' sites.json
# Sin servidor ni clave: salen de lo guardado. Con --json solo lista las copias.
wie undo prueba.test --json | tee copias.json
grep -q 'prueba.test' copias.json
echo s | wie sites forget prueba.test
wie sites list --json | tee sites.json
if grep -q '"prueba.test"' sites.json; then exit 1; fi

paso "export"
mkdir -p "$RUNNER_TEMP/salida"
printf 'origen.test\n%s\n' "$RUNNER_TEMP/salida" | wie export "$DESTINO" -i "$CLAVE"
ZIP="$RUNNER_TEMP/salida/origen.test.zip"
test -s "$ZIP"

paso "importar en un WordPress limpio"
# Respuestas: prefijo nuevo, sin administrador, confirmar, DNS opción 1, borrar el respaldo.
printf 'ci7x_\nn\ns\n1\ns\n' | wie importar "$ZIP" "$DESTINO" -i "$CLAVE" -d destino.test 2>&1 | tee importar.log
grep -q "El sitio responde" importar.log
grep -q "origen.test → destino.test" importar.log
wpd() { sudo -u www-data wp --path=/var/www/destino.test/htdocs "$@"; }
[ "$(wpd config get table_prefix)" = ci7x_ ]
[ "$(wpd option get siteurl)" = "http://destino.test" ]
wpd post list --field=post_title | grep -qx "Entrada que debe viajar"
grep -qx "fichero que debe viajar" /var/www/destino.test/htdocs/wp-content/uploads/viaja.txt

# ---------------------------------------------------------------------------
# Guías 02 (cache) y 03 (check). Van al final: Redis y nginx cambiarían lo que
# hacen las pruebas de arriba.
# ---------------------------------------------------------------------------

# corre <código esperado> <fichero> orden...: la salida estándar va al fichero.
corre() {
  local esperado=$1 salida=$2 rc=0
  shift 2
  "$@" >"$salida" || rc=$?
  cat "$salida"
  [ "$rc" = "$esperado" ] || { echo "Salió con $rc y se esperaba $esperado: $*" >&2; return 1; }
}
# cumple <json> <expresión de Python sobre d>
cumple() {
  python3 -I -c 'import json, sys
d = json.load(open(sys.argv[1]))
sys.exit(0 if eval(sys.argv[2]) else "No se cumple: " + sys.argv[2] + "\n" + json.dumps(d, ensure_ascii=False))' "$@"
}
# `! orden` no detiene un script con `set -e`.
nunca() { if "$@"; then echo "No debía cumplirse: $*" >&2; return 1; fi; }
web200() {
  local codigo
  codigo=$(curl -s -o /dev/null -w '%{http_code}' --max-time 30 --resolve "$1:80:127.0.0.1" "http://$1/")
  [ "$codigo" = 200 ] || { echo "$1 responde $codigo" >&2; return 1; }
}
# Por nginx (puerto 8080), que es quien guarda páginas y escribe el registro de errores.
pagina() { # host [ruta]
  curl -s -o /dev/null -w '%{http_code}' --max-time 30 -H "Host: $1" "http://127.0.0.1:8080${2:-/}"
}

paso "nginx, PHP-FPM y Redis, como en un VPS (la web sigue en el puerto 80 con php -S)"
printf '#!/bin/sh\nexit 101\n' | sudo tee /usr/sbin/policy-rc.d >/dev/null  # nada arranca al instalar
sudo chmod 755 /usr/sbin/policy-rc.d
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nginx "php$PHP_V-fpm" redis-server >/dev/null
sudo rm /usr/sbin/policy-rc.d
sudo rm -f /etc/nginx/sites-enabled/*
sudo mkdir -p /etc/nginx/common
echo '# Como en WordOps: marca los sitios con las páginas en Redis.' | sudo tee /etc/nginx/common/redis-php >/dev/null
echo 'fastcgi_cache_path /var/run/nginx-cache levels=1:2 keys_zone=WIE:10m inactive=60m;' \
  | sudo tee /etc/nginx/conf.d/wie-cache.conf >/dev/null

bloque() { # dominio  socket_de_php  [línea de más]
  cat <<NGINX
server {
  listen 127.0.0.1:8080;
  server_name $1 www.$1;
  root /var/www/$1/htdocs;
  index index.php;
  error_log /var/log/nginx/$1.error.log;
  access_log off;
  ${3:-}
  location / {
    try_files \$uri \$uri/ /index.php?\$args;
  }
  location ~ \.php\$ {
    include fastcgi_params;
    fastcgi_param SCRIPT_FILENAME \$document_root\$fastcgi_script_name;
    fastcgi_param PHP_VALUE "log_errors=1\ndisplay_errors=0";
    fastcgi_pass unix:$2;
    fastcgi_cache WIE;
    fastcgi_cache_key "\$scheme\$request_method\$host\$request_uri";
    fastcgi_cache_valid 200 301 302 30m;
    fastcgi_ignore_headers Cache-Control Expires Set-Cookie;
  }
}
NGINX
}
# Dos dominios en un fichero y el vecino primero, con «otro» PHP: su socket es un
# enlace al real, así que funciona pero nginx dice 7.4.
{
  bloque destino.test /run/php/wie-php7.4-fpm.sock
  bloque prueba.test "/run/php/php$PHP_V-fpm.sock" 'include common/redis-php;'
} | sudo tee /etc/nginx/sites-available/prueba.test >/dev/null
sudo ln -s /etc/nginx/sites-available/prueba.test /etc/nginx/sites-enabled/prueba.test
sudo nginx -t
# Habilitado y parado sería un hallazgo de verdad, pero no de esta prueba.
sudo systemctl disable --now apache2 >/dev/null 2>&1 || true
sudo systemctl enable -q "php$PHP_V-fpm" nginx redis-server
sudo systemctl restart "php$PHP_V-fpm" nginx redis-server
sudo ln -sfn "/run/php/php$PHP_V-fpm.sock" /run/php/wie-php7.4-fpm.sock
[ "$(pagina prueba.test)" = 200 ]
[ "$(pagina destino.test)" = 200 ]
web200 prueba.test

paso "check: un sitio sano no tiene hallazgos altos falsos ni nada sin revisar"
rc=0
wie check "$DESTINO" prueba.test -i "$CLAVE" --json >sano.json || rc=$?
cat sano.json
python3 -I - sano.json "$rc" "$PHP_V" <<'PY'
import json
import sys

d = json.load(open(sys.argv[1]))
rc, php = int(sys.argv[2]), sys.argv[3]
datos, hallazgos = d["datos"], d["hallazgos"]
assert (d["command"], d["sitio"]) == ("check", "prueba.test"), d
inspectores = {"server", "php", "wordpress", "database", "cron", "errors", "ssl", "backups", "web"}
assert set(datos) == inspectores, sorted(datos)
assert not [h for h in hallazgos if h["tipo"] == "sin revisar" or "error interno" in h["evidencia"]], hallazgos
assert not [h for h in hallazgos if h["riesgo"] == "alto"], hallazgos
# Lo único que puede salir en «medio» por la máquina de CI: disco, memoria, lentitud
# y un PHP a menos de 90 días de quedarse sin parches.
de_la_maquina = {"disco lleno", "poca memoria", "lenta", "soporte a punto de terminar"}
assert not [h for h in hallazgos if h["riesgo"] == "medio" and h["tipo"] not in de_la_maquina], hallazgos
assert rc == (2 if any(h["riesgo"] == "medio" for h in hallazgos) else 0), rc
# Lo único que no se puede saber: un dominio .test no existe en Internet.
sin_saber = {h["recurso"] for h in hallazgos if h["confianza"] == "desconocido"}
assert sin_saber <= {"www.prueba.test", "dominio prueba.test", "correo de prueba.test"}, hallazgos

# Que cada inspector haya leído de verdad lo suyo.
server = datos["server"]
assert server["root"] and server["nginx_t"] == "ok", server
for servicio in ("nginx", "mariadb", "redis-server", f"php{php}-fpm"):
    assert server["servicios"].get(servicio) == "active", (servicio, server)
assert server["discos"] and server["inodos"] is not None and server["memoria"]["MemTotal"], server
p = datos["php"]  # la versión de su bloque, no la del vecino del mismo fichero
assert p["version"] == php and p["vhost"] == "/etc/nginx/sites-enabled/prueba.test", p
assert "memory_limit" in p["limites"] and p["user_ini"] == {} and p["max_children"] == 0, p
w = datos["wordpress"]
assert {"akismet", "wie-ci"} <= {e["name"] for e in w["plugins"]} and w["temas"], w
assert w["nucleo"] is not None and w["vulnerabilidades"] is not None, w
assert w["nucleo_alterados"] == [] and w["plugins_alterados"] == [] and not w["plugins_incompletos"], w
assert w["uploads_php"] == [] and w["ajustes"]["blog_public"] == "1", w
db = datos["database"]
assert db["bytes"] > 0 and 0 < db["autoload"] <= 800_000 and db["prefijo"] == "wp_", db
assert db["danadas"] == [], db
cron = datos["cron"]
assert cron["eventos"] and cron["ahora"] and cron["desactivado"] is True and cron["acciones"] is False, cron
errores = datos["errors"]
assert errores["registros"] == {"nginx": "ok", "debug": "no_existe"} and errores["errores"] == [], errores
salvas = datos["backups"]["salvas"]
assert salvas["incluido"] and salvas["horas"] is not None, salvas
assert not (salvas["fallo"] or salvas["sin_verificar"] or salvas["sin_volumen"]), salvas
web = datos["web"]
assert web["carga"] and web["completa"] and web["portada_vista"], web
assert len(web["paginas"]) >= 3 and web["paginas"][0]["codigo"] == "200", web
assert not [x for x in web["paginas"] if x["error"]], web
PY

paso "check: --only"
rc=0
wie check "$DESTINO" prueba.test -i "$CLAVE" --only wordpress,cron --json >solo.json || rc=$?
[ "$rc" = 0 ] || [ "$rc" = 2 ]
cumple solo.json 'set(d["datos"]) == {"wordpress", "cron"}'
corre 0 solo.json wie check "$DESTINO" prueba.test -i "$CLAVE" --only ssl --json
cumple solo.json 'set(d["datos"]) == {"ssl"} and all(h["riesgo"] in ("bajo", "info") for h in d["hallazgos"])'
corre 1 solo.json wie check "$DESTINO" prueba.test -i "$CLAVE" --only noexiste --json
cumple solo.json '"--only" in d["error"] and "datos" not in d'
# destino.test no está en las salvas y no tiene plugin de copias.
corre 2 solo.json wie check "$DESTINO" destino.test -i "$CLAVE" --only backups --json
cumple solo.json '[(h["tipo"], h["riesgo"]) for h in d["hallazgos"]] == [("sin salvas", "medio")]'

paso "check: problemas sembrados"
WEB=/var/www/prueba.test/htdocs
sudo cp -p "$WEB/wp-admin/about.php" about.orig
sudo cp -p "$WEB/wp-content/plugins/akismet/akismet.php" akismet.orig
printf '\n// alterado por la prueba\n' | sudo -u www-data tee -a "$WEB/wp-admin/about.php" >/dev/null
printf '\n// alterado por la prueba\n' | sudo -u www-data tee -a "$WEB/wp-content/plugins/akismet/akismet.php" >/dev/null
echo '<?php // sembrado' | sudo -u www-data tee "$WEB/wp-content/uploads/wie-ci.php" >/dev/null
wpp option update blog_public 0 --quiet
wpp eval 'add_option("wie_ci_gordo", str_repeat("a", 900000), "", true);'
wpp cron event schedule wie_ci_atrasado "$(($(date +%s) - 7200))" --quiet
# Un fatal de verdad por nginx y PHP-FPM, con un correo y una IP en el mensaje.
CORREO=persona@ejemplo.com
IP=203.0.113.7
sudo -u www-data mkdir -p /var/www/destino.test/htdocs/wp-content/plugins/wie-vecino
for roto in "$WEB/wp-content/plugins/wie-ci/roto.php" \
  /var/www/destino.test/htdocs/wp-content/plugins/wie-vecino/roto.php; do
  printf "<?php\nthrow new RuntimeException('Pago rechazado a %s desde %s');\n" "$CORREO" "$IP" \
    | sudo -u www-data tee "$roto" >/dev/null
done
for _ in 1 2 3; do
  [ "$(pagina prueba.test "/wp-content/plugins/wie-ci/roto.php?correo=$CORREO")" = 500 ]
done
[ "$(pagina destino.test /wp-content/plugins/wie-vecino/roto.php)" = 500 ]
sudo grep -q 'PHP Fatal error' /var/log/nginx/prueba.test.error.log
sudo grep -qF "$CORREO" /var/log/nginx/prueba.test.error.log
sudo grep -qF "$IP" /var/log/nginx/prueba.test.error.log

# Esta primera pasada deja además escrito lo que WordPress cambia solo al visitarlo.
corre 2 sembrado.txt wie check "$DESTINO" prueba.test -i "$CLAVE" 2>sembrado.err \
  || { cat sembrado.err >&2; false; }
grep -q '● ALTO' sembrado.txt
grep -q 'wie_ci_atrasado' sembrado.txt

paso "check no escribe: ni en los ficheros ni en la base de datos"
huella_ficheros() {
  sudo find /var/www/prueba.test/ /etc/nginx -printf '%p %y %m %u:%g %s %T@ %l\n' | sort
  sudo find /var/www/prueba.test/ /etc/nginx -type f -exec sha256sum {} + | sort
}
huella_bd() { # sin los transients, que WordPress renueva solo
  sudo mariadb-dump --skip-comments --skip-extended-insert --order-by-primary prueba \
    | sed -E 's/ AUTO_INCREMENT=[0-9]+//' \
    | grep -vE "^INSERT INTO \`wp_options\` VALUES \([0-9]+,'_(site_)?transient_"
}
huella_ficheros >ficheros.antes
huella_bd >bd.antes
corre 2 sembrado.json wie check "$DESTINO" prueba.test -i "$CLAVE" --json 2>sembrado-json.err \
  || { cat sembrado-json.err >&2; false; }
huella_ficheros >ficheros.despues
huella_bd >bd.despues
diff ficheros.antes ficheros.despues
diff bd.antes bd.despues
python3 -I - sembrado.json <<'PY'
import json
import sys

d = json.load(open(sys.argv[1]))
datos, hallazgos = d["datos"], d["hallazgos"]
assert not [h for h in hallazgos if h["tipo"] == "sin revisar" or "error interno" in h["evidencia"]], hallazgos
de_la_maquina = {"disco lleno", "poca memoria", "lenta", "soporte a punto de terminar"}
graves = {
    (h["recurso"], h["tipo"], h["riesgo"]): h["evidencia"]
    for h in hallazgos
    if h["riesgo"] in ("alto", "medio") and h["tipo"] not in de_la_maquina
}
# Clave del hallazgo y lo que tiene que decir su evidencia.
esperados = {
    ("WordPress", "no indexable", "alto"): "blog_public",
    ("uploads", "PHP en uploads", "alto"): "wp-content/uploads/wie-ci.php",
    ("cron", "tareas atrasadas", "medio"): "wie_ci_atrasado",
    ("WordPress", "ficheros alterados", "alto"): "wp-admin/about.php",
    ("plugin akismet", "ficheros alterados", "alto"): "akismet.php",
    ("base de datos", "carga automática grande", "medio"): "cargan solas",
    ("plugin wie-ci", "PHP Fatal error", "alto"): "3 veces",
}
assert set(graves) == set(esperados), (set(esperados) - set(graves), set(graves) - set(esperados), hallazgos)
for clave, texto in esperados.items():
    assert texto in graves[clave], (clave, graves[clave])
w = datos["wordpress"]
assert w["nucleo_alterados"] == ["wp-admin/about.php"], w
assert w["plugins_alterados"] == [{"plugin": "akismet", "fichero": "akismet.php"}], w
assert w["uploads_php"] == ["wp-content/uploads/wie-ci.php"] and w["ajustes"]["blog_public"] == "0", w
assert datos["database"]["autoload"] > 900_000, datos["database"]
errores = datos["errors"]["errores"]
assert [(e["tipo"], e["clase"], e["componente"], e["fichero"], e["veces"]) for e in errores] == [
    ("Fatal error", "plugin", "wie-ci", "roto.php", 3)
], errores
PY
# Ni el correo ni la IP del registro, ni en la salida normal, ni en el JSON, ni en los avisos.
for f in sembrado.txt sembrado.err sembrado.json sembrado-json.err; do
  nunca grep -qF -e "$CORREO" -e "$IP" "$f"
done

paso "check --all: con sitios rotos salen todos y el código es 2"
# Las copias de trabajo del principio también son WordPress para quien los busca.
rm -rf "$RUNNER_TEMP/prueba" "$RUNNER_TEMP/destino"
# Uno sin base de datos y otro del que ni siquiera se puede saber el dominio.
sudo mariadb -e "ALTER USER 'origen'@'localhost' IDENTIFIED BY 'rota';"
mkdir -p "$HOME/roto/wp-content"
echo '<?php' >"$HOME/roto/wp-config.php"
corre 2 todos.json wie check "$DESTINO" -i "$CLAVE" --all --json 2>todos.err \
  || { cat todos.err >&2; false; }
cat todos.err
nunca grep -qF -e "$CORREO" -e "$IP" todos.json todos.err
python3 -I - todos.json "$PHP_V" "$ORIGEN" "$HOME/roto" <<'PY'
import json
import sys

d = json.load(open(sys.argv[1]))
php, origen, roto = sys.argv[2:]
sitios = {s["ruta"]: s for s in d["sitios"]}
prueba, destino = "/var/www/prueba.test/htdocs", "/var/www/destino.test/htdocs"
assert {prueba, destino, origen, roto} <= set(sitios) and len(sitios) == len(d["sitios"]), sorted(sitios)
assert "error interno" not in json.dumps(d), d
assert set(d["servidor"]["datos"]) == {"server"}, d["servidor"]
assert not [h for h in d["servidor"]["hallazgos"] if h["riesgo"] == "alto"], d["servidor"]


def graves(sitio):
    return {(h["recurso"], h["tipo"], h["riesgo"]) for h in sitio["hallazgos"]}


def componentes(sitio):
    return {e["componente"] for e in sitio["datos"]["errors"]["errores"]}


p, des, ori, mal = (sitios[r] for r in (prueba, destino, origen, roto))
for s, dominio in ((p, "prueba.test"), (des, "destino.test"), (ori, "origen.test")):
    assert s["sitio"] == dominio and s["error"] is None, s
    assert "server" not in s["datos"], s
for s in (p, des):
    assert not [h for h in s["hallazgos"] if h["tipo"] == "sin revisar"], s
# Cada uno, la versión y los errores de su bloque de nginx.
assert p["datos"]["php"]["version"] == php and des["datos"]["php"]["version"] == "7.4", (p, des)
assert ("PHP 7.4", "sin soporte", "alto") in graves(des), des
assert componentes(p) == {"wie-ci"} and "wie-vecino" in componentes(des), (p, des)
assert ("WordPress", "no carga", "alto") in graves(ori) and "wordpress" not in ori["datos"], ori
assert mal["sitio"] is None and "no sé su dominio" in mal["error"], mal
assert mal["datos"] == {} and mal["hallazgos"] == [], mal
PY
corre 2 todos.txt wie check "$DESTINO" -i "$CLAVE" --all --only php
for dominio in prueba.test destino.test origen.test; do grep -q "^$dominio " todos.txt; done
grep -q "$HOME/roto .*no se pudo revisar" todos.txt

# Quitar lo sembrado.
rm -rf "$HOME/roto"
sudo mariadb -e "ALTER USER 'origen'@'localhost' IDENTIFIED BY 'solo-ci';"
sudo cp -p about.orig "$WEB/wp-admin/about.php"
sudo cp -p akismet.orig "$WEB/wp-content/plugins/akismet/akismet.php"
sudo rm -rf "$WEB/wp-content/uploads/wie-ci.php" "$WEB/wp-content/plugins/wie-ci/roto.php" \
  /var/www/destino.test/htdocs/wp-content/plugins/wie-vecino
wpp option update blog_public 1 --quiet
wpp option delete wie_ci_gordo --quiet
wpp cron event delete wie_ci_atrasado --quiet

paso "cache status: las capas que hay de verdad"
for sitio in prueba destino; do
  sudo -u www-data mkdir -p "/var/www/$sitio.test/htdocs/wp-content/et-cache"
done
corre 0 estado.json wie cache status "$DESTINO" prueba.test -i "$CLAVE" --json
cumple estado.json 'd["command"] == "cache status" and d["sitio"] == "prueba.test" and d["plugins"] == []'
cumple estado.json 'd["divi"] is True and d["nginx"] is True and d["paginas_redis"] is True and d["hallazgos"] == []'
cumple estado.json 'd["objetos"] == {"tipo": "ninguna", "activa": False, "prefijo": False}'
corre 0 estado.json wie cache status "$DESTINO" destino.test -i "$CLAVE" --json
cumple estado.json 'd["paginas_redis"] is False and d["nginx"] is True'

paso "cache redis-enable: en los dos sitios, sin vaciar el Redis de nadie"
redis-cli set otra-app:sesion intacta >/dev/null
redis-cli set sin-prefijo intacta >/dev/null
# Con --json no cambia nada.
corre 0 redis.json wie cache redis-enable "$DESTINO" destino.test -i "$CLAVE" --json
cumple redis.json '(d["objetos"], d["prefijo"], d["plugin"]) == ("ninguna", False, False)'
nunca test -e /var/www/destino.test/htdocs/wp-content/object-cache.php
activar() { # dominio
  echo s | corre 0 "activar-$1.log" wie cache redis-enable "$DESTINO" "$1" -i "$CLAVE"
  grep -q "Redis activado" "activar-$1.log"
  grep -q "La web no ha empeorado" "activar-$1.log"
  test -f "/var/www/$1/htdocs/wp-content/object-cache.php"
  web200 "$1"
}
activar destino.test
PD=$(wpd config get WP_REDIS_PREFIX)
[[ $PD == destino.test-????: ]]
wpd eval 'wp_cache_set("wie_ci", "vecino", "wie");'
redis-cli set "${PD}wie-centinela" intacta >/dev/null
ajenas_intactas() {
  [ "$(redis-cli get otra-app:sesion)" = intacta ]
  [ "$(redis-cli get sin-prefijo)" = intacta ]
  [ "$(redis-cli get "${PD}wie-centinela")" = intacta ]
  [ "$(wpd eval 'echo wp_cache_get("wie_ci", "wie");')" = vecino ]
}
huella_destino() { sudo find /var/www/destino.test/ -type f -exec sha256sum {} + | sort; }
ajenas_intactas
sudo -u www-data touch /var/www/destino.test/htdocs/wp-content/et-cache/vecino.css
huella_destino >destino.antes
activar prueba.test
PP=$(wpp config get WP_REDIS_PREFIX)
[[ $PP == prueba.test-????: ]]
wpp plugin is-active redis-cache
ajenas_intactas
corre 0 estado.json wie cache status "$DESTINO" prueba.test -i "$CLAVE" --json
cumple estado.json 'd["objetos"] == {"tipo": "redis", "activa": True, "prefijo": True} and d["hallazgos"] == []'
nunca grep -qF "$PP" estado.json

paso "cache flush: vacía lo de este sitio y nada más"
sudo -u www-data touch /var/www/prueba.test/htdocs/wp-content/et-cache/mio.css
wpp transient set wie_ci mio 3600 --quiet
wpp eval 'wp_cache_set("wie_ci", "mio", "wie");'
redis-cli set "${PP}wie-centinela" mio >/dev/null
# Páginas en Redis como las de `--wpredis`: dos de este sitio y tres que se le parecen.
for clave in httpGETprueba.test/ httpsGETwww.prueba.test/pagina \
  httpGETprueba.test.mx/ httpGETotro-prueba.test/ httpGETdestino.test/; do
  redis-cli set "nginx-cache:$clave" pagina >/dev/null
done
# Páginas en nginx. Los hosts desconocidos caen en el primer bloque, el del vecino.
[ "$(pagina prueba.test)" = 200 ]
[ "$(pagina destino.test)" = 200 ]
for host in www.prueba.test prueba.test.mx otro-prueba.test; do pagina "$host" >/dev/null; done
claves_nginx() { sudo grep -rah -m1 '^KEY: ' /var/run/nginx-cache | sort; }
claves_nginx >nginx.antes
cat nginx.antes
for host in prueba.test www.prueba.test destino.test prueba.test.mx otro-prueba.test; do
  grep -qxF "KEY: httpGET$host/" nginx.antes
done
MIAS='^KEY: httpGET(www\.)?prueba\.test/'
N=$(grep -cE "$MIAS" nginx.antes)

sin_vaciar() {
  claves_nginx | diff nginx.antes -
  [ "$(redis-cli get "${PP}wie-centinela")" = mio ]
  [ "$(redis-cli exists 'nginx-cache:httpGETprueba.test/')" = 1 ]
  test -e /var/www/prueba.test/htdocs/wp-content/et-cache/mio.css
}
corre 0 flush.json wie cache flush "$DESTINO" prueba.test -i "$CLAVE" --json
cumple flush.json 'd["command"] == "cache flush" and d["objetos"]["tipo"] == "redis"'
sin_vaciar
echo n | corre 2 flush.log wie cache flush "$DESTINO" prueba.test -i "$CLAVE"
sin_vaciar
corre 1 flush.log wie cache flush "$DESTINO" prueba.test -i "$CLAVE" --whole-server 2>flush.err \
  || { cat flush.err >&2; false; }
grep -q "no tiene WordOps" flush.err
sin_vaciar

echo s | corre 0 flush.log wie cache flush "$DESTINO" prueba.test -i "$CLAVE"
grep -q "✓ Divi" flush.log
grep -q "✓ transients" flush.log
grep -q "✓ Redis" flush.log
grep -q "✓ nginx: $N páginas" flush.log
grep -q "✓ páginas en Redis: 2" flush.log
grep -q "La portada responde 200" flush.log
claves_nginx >nginx.despues
grep -vE "$MIAS" nginx.antes | diff - nginx.despues
[ "$(redis-cli exists "${PP}wie-centinela")" = 0 ]
[ "$(wpp eval 'var_export(wp_cache_get("wie_ci", "wie"));')" = false ]
[ "$(wpp eval 'var_export(get_transient("wie_ci"));')" = false ]
[ "$(redis-cli exists 'nginx-cache:httpGETprueba.test/' 'nginx-cache:httpsGETwww.prueba.test/pagina')" = 0 ]
[ "$(redis-cli exists 'nginx-cache:httpGETprueba.test.mx/' 'nginx-cache:httpGETotro-prueba.test/' \
  'nginx-cache:httpGETdestino.test/')" = 3 ]
nunca test -e /var/www/prueba.test/htdocs/wp-content/et-cache/mio.css
ajenas_intactas
huella_destino | diff destino.antes -
web200 prueba.test
web200 destino.test

paso "cache redis-disable"
corre 0 redis.json wie cache redis-disable "$DESTINO" prueba.test -i "$CLAVE" --json
cumple redis.json '(d["objetos"], d["prefijo"], d["plugin"]) == ("redis", True, True)'
test -f "$WEB/wp-content/object-cache.php"
echo s | corre 0 quitar.log wie cache redis-disable "$DESTINO" prueba.test -i "$CLAVE"
grep -q "Caché de objetos quitada" quitar.log
grep -q "La web no ha empeorado" quitar.log
nunca test -e "$WEB/wp-content/object-cache.php"
nunca wpp plugin is-active redis-cache
web200 prueba.test
web200 destino.test
[ -z "$(redis-cli --scan --pattern "${PP}*")" ]
ajenas_intactas
huella_destino | diff destino.antes -
corre 0 estado.json wie cache status "$DESTINO" prueba.test -i "$CLAVE" --json
cumple estado.json 'd["objetos"]["tipo"] == "ninguna" and d["objetos"]["activa"] is False'
corre 0 estado.json wie cache status "$DESTINO" destino.test -i "$CLAVE" --json
cumple estado.json 'd["objetos"] == {"tipo": "redis", "activa": True, "prefijo": True}'

# ---------------------------------------------------------------------------
# Guía 04 (update). Al final: instala plugins y un sitio más, que cambiarían lo
# que revisan las pruebas de arriba. Contra WordPress y wordpress.org de verdad.
# ---------------------------------------------------------------------------

version_de() { wpp plugin get "$1" --field=version; }
# dato <json> <expresión de Python sobre d>: su valor.
dato() { python3 -I -c 'import json, sys; d = json.load(open(sys.argv[1])); print(eval(sys.argv[2]))' "$@"; }
wup() { wie update "$DESTINO" prueba.test -i "$CLAVE" "$@"; }
PENDIENTE='[(p["tipo"], p["slug"], p["ahora"], p["salta"]) for p in d["pendientes"]]'

paso "update: un plugin de verdad desde una versión anterior"
wpp plugin install contact-form-7 --version=6.0 --activate --quiet
[ "$(version_de contact-form-7)" = 6.0 ]
huella_cf7() { sudo find "$WEB/wp-content/plugins/contact-form-7" -type f -exec sha256sum {} + | sort; }
huella_cf7 >cf7.antes
corre 0 update.json wup --only contact-form-7 --json
cumple update.json 'd["command"] == "update" and d["sitio"] == "prueba.test"'
cumple update.json "$PENDIENTE == [('plugin', 'contact-form-7', '6.0', '')]"
NUEVA=$(dato update.json 'd["pendientes"][0]["nueva"]')
# De 6.0 a la última hay más que un parche: --minor lo deja fuera.
corre 0 update.json wup --only contact-form-7 --minor --json
cumple update.json 'd["pendientes"] == []'
# Nada de esto cambia: algo sin instalar, --version sin --only y un «no».
corre 1 update.log wup --only contact-form-7,wie-no-instalado 2>update.err \
  || { cat update.err >&2; false; }
grep -q "no está instalado: wie-no-instalado" update.err
corre 1 update.log wup --version 6.0.1
printf 'todos\nn\n' | corre 2 update.log wup --only contact-form-7
grep -q "no se ha cambiado nada" update.log
[ "$(version_de contact-form-7)" = 6.0 ]
huella_cf7 | diff cf7.antes -

printf 'todos\ns\n' | corre 0 update.log wup --only contact-form-7
grep -qF "✓ contact-form-7 $NUEVA" update.log
grep -q "Hechos 1, repuestos 0" update.log
[ "$(version_de contact-form-7)" = "$NUEVA" ]
wpp plugin is-active contact-form-7
web200 prueba.test

paso "update: wie undo devuelve la versión de antes"
# La copia más nueva es la 1, la de la actualización.
printf '1\ns\n' | corre 0 undo.log wie undo "$DESTINO" prueba.test -i "$CLAVE"
[ "$(version_de contact-form-7)" = 6.0 ]
huella_cf7 | diff cf7.antes -
wpp plugin is-active contact-form-7
web200 prueba.test

paso "update --version: una versión exacta, para subir y para bajar"
for version in 6.0.1 6.0; do
  echo s | corre 0 update.log wup --only contact-form-7 --version "$version"
  grep -qF "✓ contact-form-7 $version" update.log
  [ "$(version_de contact-form-7)" = "$version" ]
  wpp plugin is-active contact-form-7
  web200 prueba.test
done

paso "update: una versión nueva que rompe la web se repone"
ROTO="$WEB/wp-content/plugins/wie-roto"
sudo -u www-data mkdir "$ROTO"
printf '<?php\n/*\nPlugin Name: wie-roto\nVersion: 1.0\n*/\n' \
  | sudo -u www-data tee "$ROTO/wie-roto.php" >/dev/null
wpp plugin activate wie-roto --quiet
# La 2.0, en un zip de esta máquina: se carga y da un fatal.
sudo -u www-data python3 -I - /var/www/prueba.test/wie-roto.zip <<'PY'
import sys
import zipfile

with zipfile.ZipFile(sys.argv[1], "w") as z:
    z.writestr(
        "wie-roto/wie-roto.php",
        "<?php\n/*\nPlugin Name: wie-roto\nVersion: 2.0\n*/\n"
        "ini_set('display_errors', '0');\nwie_roto_no_existe();\n",
    )
PY
# WordPress la ofrece como cualquier actualización. Un mu-plugin se carga también
# con --skip-plugins, así que `wie` la ve al listar.
sudo -u www-data mkdir -p "$WEB/wp-content/mu-plugins"
sudo -u www-data tee "$WEB/wp-content/mu-plugins/wie-ci-oferta.php" >/dev/null <<'PHP'
<?php
add_filter('site_transient_update_plugins', function ($t) {
    $f = 'wie-roto/wie-roto.php';
    $codigo = @file_get_contents(WP_PLUGIN_DIR . '/' . $f);
    if (false === $codigo || false === strpos($codigo, 'Version: 1.0')) {
        return $t;
    }
    if (!is_object($t)) {
        $t = (object) array('response' => array());
    }
    $t->response[$f] = (object) array('id' => $f, 'slug' => 'wie-roto', 'plugin' => $f,
        'new_version' => '2.0', 'package' => '/var/www/prueba.test/wie-roto.zip', 'url' => '');
    return $t;
});
PHP
huella_roto() { sudo find "$ROTO" -type f -exec sha256sum {} + | sort; }
huella_roto >roto.antes
corre 0 update.json wup --only wie-roto --json
cumple update.json "$PENDIENTE == [('plugin', 'wie-roto', '1.0', '')]"
cumple update.json 'd["pendientes"][0]["nueva"] == "2.0"'
printf 'todos\ns\n' | corre 2 update.log wup --only wie-roto
grep -q "✗ wie-roto 2.0" update.log
grep -q "responde 500" update.log
grep -q "Repuesta la 1.0" update.log
grep -q "Hechos 0, repuestos 1" update.log
[ "$(version_de wie-roto)" = 1.0 ]
huella_roto | diff roto.antes -
[ "$(sudo stat -c %U "$ROTO/wie-roto.php")" = www-data ]
wpp plugin is-active wie-roto
nunca test -e "$WEB/.maintenance"
web200 prueba.test
wpp plugin deactivate wie-roto --quiet
sudo rm -rf "$ROTO" "$WEB/wp-content/mu-plugins/wie-ci-oferta.php" /var/www/prueba.test/wie-roto.zip

paso "update: WordPress desde una versión anterior, primero --minor y luego a la última"
VIEJO=6.8
curl -fsSL -o "$RUNNER_TEMP/wordpress-viejo.tar.gz" "https://wordpress.org/wordpress-$VIEJO.tar.gz"
crear_sitio "$RUNNER_TEMP/nucleo" nucleo "http://nucleo.test" wp_ "$RUNNER_TEMP/wordpress-viejo.tar.gz"
sudo mkdir -p /var/www/nucleo.test/conf/nginx
sudo cp -a "$RUNNER_TEMP/nucleo" /var/www/nucleo.test/htdocs
sudo mv /var/www/nucleo.test/htdocs/wp-config.php /var/www/nucleo.test/wp-config.php
sudo chown -R www-data:www-data /var/www/nucleo.test
# La copia de trabajo también sería WordPress para quien busca el sitio.
rm -rf "$RUNNER_TEMP/nucleo"
wpn() { sudo -u www-data wp --path=/var/www/nucleo.test/htdocs "$@"; }
wun() { wie update "$DESTINO" nucleo.test -i "$CLAVE" --only core "$@"; }
# La base de datos está al día con los ficheros: `core update-db` corrió.
base_al_dia() {
  [ "$(wpn option get db_version)" = \
    "$(wpn eval 'require ABSPATH . WPINC . "/version.php"; echo $wp_db_version;')" ]
}
[ "$(wpn core version)" = "$VIEJO" ]
web200 nucleo.test

corre 0 update.json wun --minor --json
cumple update.json "$PENDIENTE == [('core', 'core', '$VIEJO', '')]"
cumple update.json "d['pendientes'][0]['nueva'].startswith('$VIEJO.')"
MENOR=$(dato update.json 'd["pendientes"][0]["nueva"]')
printf 'todos\ns\n' | corre 0 update.log wun --minor
grep -qF "✓ WordPress $MENOR" update.log
[ "$(wpn core version)" = "$MENOR" ]
wpn core verify-checksums
base_al_dia
web200 nucleo.test

corre 0 update.json wun --json
cumple update.json "$PENDIENTE == [('core', 'core', '$MENOR', '')]"
ULTIMA=$(dato update.json 'd["pendientes"][0]["nueva"]')
nunca test "${ULTIMA#"$VIEJO".}" != "$ULTIMA"
printf 'todos\ns\n' | corre 0 update.log wun
grep -qF "✓ WordPress $ULTIMA" update.log
grep -q "Hechos 1, repuestos 0" update.log
[ "$(wpn core version)" = "$ULTIMA" ]
wpn core verify-checksums
base_al_dia
nunca test -e /var/www/nucleo.test/htdocs/.maintenance
[ "$(sudo stat -c %U /var/www/nucleo.test/htdocs/wp-includes/version.php)" = www-data ]
web200 nucleo.test

paso "Todo correcto"
