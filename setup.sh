#!/usr/bin/env bash
# Sets up the read-only Telegram connector on this server. Safe to run again.
#   bash setup.sh tg.example.com
# It never asks for Telegram keys or codes: those are yours (see README, steps 1 and 3).
set -euo pipefail
cd "$(dirname "$0")"

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
stop() { printf '\n\033[33m%s\033[0m\n' "$*"; exit 0; }

command -v docker >/dev/null || { echo "Docker is not installed. Install it first: https://docs.docker.com/engine/install/"; exit 1; }
docker compose version >/dev/null 2>&1 || { echo "Docker Compose plugin is missing (docker compose)."; exit 1; }

get() { grep -E "^$1=" .env | head -n1 | cut -d= -f2- || true; }
put() {
  local key="$1" value="$2"
  if grep -qE "^$key=" .env; then
    local tmp; tmp="$(mktemp)"
    awk -v k="$key" -v v="$value" 'BEGIN{FS=OFS="="} $1==k{print k"="v; next} {print}' .env > "$tmp" && cat "$tmp" > .env && rm -f "$tmp"
  else
    echo "$key=$value" >> .env
  fi
}
rand() { python3 -c "import secrets,sys; print(secrets.token_urlsafe(int(sys.argv[1])))" "$1" 2>/dev/null || openssl rand -base64 "$1" | tr -d '/+=\n'; }

# 1) .env with generated secrets
if [ ! -f .env ]; then cp .env.example .env; fi
chmod 600 .env
[ -n "$(get CONNECT_PASSWORD)" ] || put CONNECT_PASSWORD "$(rand 18)"
[ -n "$(get STATIC_TOKEN)" ]     || put STATIC_TOKEN "$(rand 36)"
[ -n "$(get DISPLAY_TZ)" ]       || put DISPLAY_TZ "Asia/Almaty"

DOMAIN="${1:-$(get DOMAIN)}"
if [ -z "$DOMAIN" ] && [ -t 0 ]; then read -rp "Domain for the connector (e.g. tg.example.com): " DOMAIN; fi
[ -n "$DOMAIN" ] || stop "Run again with the domain: bash setup.sh tg.example.com"
DOMAIN="${DOMAIN#https://}"; DOMAIN="${DOMAIN%%/*}"
put DOMAIN "$DOMAIN"
put PUBLIC_URL "https://$DOMAIN"

# 2) data folder owned by the container user
mkdir -p data
if [ "$(id -u)" = "0" ]; then chown 10001:10001 data; else sudo chown 10001:10001 data 2>/dev/null || true; fi
chmod 700 data

say "Building the image..."
docker compose build

# 3) Telegram keys: the owner's step
if [ -z "$(get TG_API_ID)" ] || [ -z "$(get TG_API_HASH)" ]; then
  stop "Owner's step: put TG_API_ID and TG_API_HASH from https://my.telegram.org into $(pwd)/.env, then run: bash setup.sh"
fi

# 4) Telegram login: the owner's step
if [ ! -f data/telegram.session ] && ! sudo -n test -f data/telegram.session 2>/dev/null; then
  stop "Owner's step: sign in to Telegram once (phone, code, 2FA password are typed by you):
    cd $(pwd) && docker compose run --rm telegram-mcp python login.py
Then run: bash setup.sh"
fi

# 5) start, with Caddy only if 80/443 are free
port_busy() { (ss -ltnH 2>/dev/null || netstat -ltn 2>/dev/null) | awk '{print $4}' | grep -qE "[:.]$1\$"; }
caddy_running=$(docker compose --profile caddy ps -q caddy 2>/dev/null || true)
if [ -n "$caddy_running" ] || { ! port_busy 80 && ! port_busy 443; }; then
  say "Starting the server and Caddy (HTTPS)..."
  docker compose --profile caddy up -d
  PROXY=caddy
else
  say "Ports 80/443 are already used by another web server. Starting only the connector on 127.0.0.1:8765."
  docker compose up -d telegram-mcp
  PROXY=other
fi

for _ in $(seq 1 20); do
  curl -fsS http://127.0.0.1:8765/health >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS http://127.0.0.1:8765/health >/dev/null && echo "Connector is running locally." || { echo "Connector did not start. Logs:"; docker compose logs --tail 50 telegram-mcp; exit 1; }

if [ "$PROXY" = other ]; then
  cat <<NGINX

Add this to your nginx config (then get a certificate, e.g. certbot --nginx -d $DOMAIN):

server {
    server_name $DOMAIN;
    location / {
        proxy_pass http://127.0.0.1:8765;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_buffering off;
        proxy_read_timeout 3600s;
        access_log off;
    }
}
NGINX
fi

say "Done."
echo "Connector URL for Claude:  https://$DOMAIN/mcp"
echo "Connection password:       run   grep CONNECT_PASSWORD $(pwd)/.env"
