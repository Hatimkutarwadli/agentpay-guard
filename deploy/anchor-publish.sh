#!/usr/bin/env bash
# Daily: anchor yesterday's ledger head (India time) and publish it OUTSIDE the database, to a
# separate public git repo or gist. Someone with database access could rewrite every hash in
# the chain, but they can't rewrite an anchor that is already public (SPEC Phase 1, DESIGN D1.x).
#
# Cron (VM clock in UTC; 18:35 UTC = 00:05 in India):
#   35 18 * * *  cd /home/ubuntu/agentpay-guard && bash deploy/anchor-publish.sh >> anchors.log 2>&1
# ANCHOR_REPO_DIR: a local clone of the public gist/repo, with push access (see docs/DEPLOY.md).
set -euo pipefail
cd "$(dirname "$0")/.."
day="$(TZ=Asia/Kolkata date -d yesterday +%F)"
docker compose --env-file .env.prod -f docker-compose.prod.yml exec -T api \
  python -m app.ledger.cli anchor "$day"

repo="${ANCHOR_REPO_DIR:-}"
if [ -n "$repo" ] && [ -f "anchors/$day.json" ]; then
  cp -n "anchors/$day.json" "$repo/" # -n: a published anchor is never overwritten
  git -C "$repo" add "$day.json"
  git -C "$repo" commit -q -m "anchor $day" && git -C "$repo" push -q || echo "nothing new to publish"
fi
