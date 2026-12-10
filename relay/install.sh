#!/usr/bin/env bash
# One-shot installer for the WeChat test-account relay.
# Run on the clean server as root: bash install.sh
set -euo pipefail
cd "$(dirname "$0")"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker not found, installing..."
  curl -fsSL https://get.docker.com | sh
fi
docker compose version >/dev/null 2>&1 || { echo "docker compose plugin missing"; exit 1; }

if [ ! -f .env ]; then
  read -rp "Relay domain (e.g. wx.example.com): " RELAY_DOMAIN
  RELAY_DOMAIN="${RELAY_DOMAIN:?domain required}"
  read -rp "Test account appID: " WX_APPID
  read -rsp "Test account appsecret (hidden): " WX_SECRET; echo
  WX_TOKEN="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  RELAY_TOKEN="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  umask 077
  cat > .env <<EOF
WX_APPID=$WX_APPID
WX_SECRET=$WX_SECRET
WX_TOKEN=$WX_TOKEN
RELAY_TOKEN=$RELAY_TOKEN
RELAY_DOMAIN=$RELAY_DOMAIN
FEATURE_TEXT=我能做的事都在这里啦：\\n1. 聊天问答\\n2. 画图
EOF
  echo ".env written (mode 600)."
fi

docker compose up -d
DOMAIN="$(grep '^RELAY_DOMAIN=' .env | cut -d= -f2)"
echo "Waiting for HTTPS (Caddy certificate)..."
for i in $(seq 1 30); do
  if curl -fsS -m 5 "https://$DOMAIN/healthz" >/dev/null 2>&1; then
    echo "OK: https://$DOMAIN/healthz is up."
    break
  fi
  sleep 5
  [ "$i" = 30 ] && echo "Not up yet; check: docker compose logs caddy"
done

echo
echo "Next steps:"
echo "1. Test-account backend > API IP whitelist: add this server's public IP."
echo "2. Test-account backend > interface config: URL = https://$DOMAIN/wx"
echo "   Token = value of WX_TOKEN in .env (run: grep WX_TOKEN .env)"
echo "3. Send RELAY_TOKEN to Muse via the secure form (grep RELAY_TOKEN .env)."
