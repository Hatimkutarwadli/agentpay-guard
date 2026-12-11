#!/usr/bin/env bash
# First-time setup and updates on a fresh Ubuntu VM (tested target: Oracle Cloud Always Free,
# Ubuntu 24.04, ARM). Run from the repo root:   bash deploy/deploy.sh [hostname]
# Safe to re-run: it never overwrites .env.prod, and an update is just a rebuild.
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v docker >/dev/null 2>&1; then
  echo "Installing Docker (official convenience script)..."
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
  echo "Docker installed. Log out and back in (for the docker group), then run this again."
  exit 0
fi

if [ ! -f .env.prod ]; then
  host="${1:-}"
  if [ -z "$host" ]; then
    # No domain needed: sslip.io turns 203-0-113-7.sslip.io into 203.0.113.7, and Caddy can
    # get a real HTTPS certificate for that name.
    ip="$(curl -fsS https://api.ipify.org)"
    host="${ip//./-}.sslip.io"
  fi
  umask 077 # .env.prod is readable by this user only
  cat > .env.prod <<ENV
SITE_ADDRESS=$host
POSTGRES_PASSWORD=$(openssl rand -hex 32)
ADMIN_API_KEY=$(openssl rand -hex 32)
SIM_WEBHOOK_SECRET=$(openssl rand -hex 32)
GEMINI_API_KEY=
ENV
  echo "Wrote .env.prod for https://$host (add GEMINI_API_KEY there for the Compiler/Explainer)."
fi

# Oracle's Ubuntu images block everything but SSH in iptables, on top of the cloud firewall
# (the VCN security list, which you open in the console: see docs/DEPLOY.md).
if sudo iptables -S INPUT 2>/dev/null | grep -q -- "-j REJECT"; then
  for port in 80 443; do
    sudo iptables -C INPUT -p tcp --dport "$port" -j ACCEPT 2>/dev/null ||
      sudo iptables -I INPUT 1 -p tcp --dport "$port" -j ACCEPT
  done
  command -v netfilter-persistent >/dev/null && sudo netfilter-persistent save || true
fi

# The API container runs as uid 10001 (not root), and writes anchors to ./anchors. If Docker
# created the folder it would belong to root and every export would fail.
mkdir -p anchors && sudo chown 10001 anchors

PROD="docker compose --env-file .env.prod -f docker-compose.prod.yml"
$PROD up -d --build --wait
$PROD exec -T api python -m app.seed
if grep -q '^GEMINI_API_KEY=.\+' .env.prod; then
  $PROD exec -T api python -m app.explainer.ingest
fi

host="$(grep ^SITE_ADDRESS= .env.prod | cut -d= -f2)"
echo
echo "Up: https://$host  (log in with ADMIN_API_KEY from .env.prod:  grep ADMIN_API_KEY .env.prod)"
