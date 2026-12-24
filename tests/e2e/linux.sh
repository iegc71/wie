#!/usr/bin/env bash
# Prueba de punta a punta en un Linux desechable (CI): la misma máquina hace de
# computadora (cliente `wie`) y de VPS (SSH, MariaDB, WordPress, systemd).
# Instala paquetes, cambia /var/www y monta un volumen: no la ejecutes en tu equipo.
set -euo pipefail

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
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq mariadb-server openssh-server >/dev/null
sudo systemctl start mariadb
php -m | grep -qi mysqli || sudo apt-get install -y -qq php-cli php-mysql >/dev/null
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

crear_sitio() { # carpeta_web  base_de_datos  url  prefijo
  local raiz=$1 bd=$2 url=$3 prefijo=$4
  base_de_datos "$bd"
  wp core download --path="$raiz" --quiet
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

paso "Todo correcto"
