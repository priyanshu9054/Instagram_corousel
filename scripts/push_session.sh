#!/usr/bin/env bash
# Push the local Instagram session into the running deployment.
#
# The deploy has no persistent volume, so its session lives only in the
# container's filesystem and is gone after every redeploy/restart. Run this once
# after each deploy and the bot can post again. (The alternative is setting
# INSTAGRAM_SESSION_JSON in the host's variables, which survives redeploys.)
#
#   ./scripts/push_session.sh                      # uses APP_URL below
#   ./scripts/push_session.sh https://other.host   # or override it
set -euo pipefail

cd "$(dirname "$0")/.."

APP_URL="${1:-${APP_URL:-https://insta-atrocious-machiavellin.up.railway.app}}"
SESSION_FILE=".ig_session/instagrapi_settings.json"

if [ ! -f "$SESSION_FILE" ]; then
  echo "No session at $SESSION_FILE — run scripts/ig_login.py first." >&2
  exit 1
fi

# shellcheck disable=SC1091
KEY="$(grep -E '^API_TRIGGER_KEY=' .env | cut -d= -f2- | tr -d '"'"'"' ')"
if [ -z "$KEY" ]; then
  echo "API_TRIGGER_KEY not found in .env" >&2
  exit 1
fi

echo "Pushing $SESSION_FILE -> $APP_URL/session/upload"
curl -sS --max-time 30 -X POST "$APP_URL/session/upload" \
  -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  -d @"$SESSION_FILE"
echo
curl -sS --max-time 20 "$APP_URL/session/status" -H "x-api-key: $KEY"
echo
