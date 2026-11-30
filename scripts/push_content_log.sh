#!/usr/bin/env bash
# Push the local content log into the running deployment.
#
# The deployment can rebuild most of its log from the Instagram API, but not the
# quotes: a quote is rendered into the image and never written to the caption, so
# the only copy is in the log of whichever machine published the post. A post made
# from here is therefore one the deployment's quote dedupe can't see, and could
# repeat. This hands those quotes over. The upload merges, so running it twice is
# harmless.
#
#   ./scripts/push_content_log.sh                      # uses APP_URL below
#   ./scripts/push_content_log.sh https://other.host   # or override it
set -euo pipefail

cd "$(dirname "$0")/.."

APP_URL="${1:-${APP_URL:-https://insta-atrocious-machiavellin.up.railway.app}}"
LOG_FILE="assets/content_log.json"

if [ ! -f "$LOG_FILE" ]; then
  echo "No content log at $LOG_FILE — nothing to push." >&2
  exit 1
fi

KEY="$(grep -E '^API_TRIGGER_KEY=' .env | cut -d= -f2- | tr -d '"'"'"' ')"
if [ -z "$KEY" ]; then
  echo "API_TRIGGER_KEY not found in .env" >&2
  exit 1
fi

echo "Pushing $LOG_FILE -> $APP_URL/content-log/upload"
curl -sS --max-time 60 -X POST "$APP_URL/content-log/upload" \
  -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  -d @"$LOG_FILE"
echo
