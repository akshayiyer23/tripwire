#!/usr/bin/env bash
# The morning run for a PRIVATE config, on your own machine (it never runs in GitHub Actions).
# Reads the config name from .env (TRIPWIRE_PRIVATE_CONFIG), so no private name is in this file.
# Schedule it with cron:  0 7 * * 1-5  /path/to/tripwire/scripts/daily_local.sh
set -euo pipefail
cd "$(dirname "$0")/.."
config="$(grep -E '^TRIPWIRE_PRIVATE_CONFIG=' .env | cut -d= -f2- | tr -d '"' || true)"
if [ -z "${config}" ]; then
  echo "Set TRIPWIRE_PRIVATE_CONFIG=<config name> in .env" >&2
  exit 1
fi
flags=""
grep -qE '^SLACK_WEBHOOK_URL=.+' .env && flags="--send-slack"
mkdir -p data/logs
{
  uv run tripwire run --config "${config}"
  uv run tripwire daily --config "${config}" ${flags}
} >> "data/logs/daily_$(date +%Y%m%d).log" 2>&1
