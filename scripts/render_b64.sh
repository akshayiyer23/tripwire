#!/usr/bin/env bash
# Copy a Render env value to the clipboard: the private config or seed, base64 on one line.
#   scripts/render_b64.sh config   -> TRIPWIRE_CONFIG_B64
#   scripts/render_b64.sh seed     -> TRIPWIRE_SEED_B64
# Reads TRIPWIRE_PRIVATE_CONFIG from .env itself. Prints nothing on success (errors only).
set -euo pipefail
cd "$(dirname "$0")/.."

name=$(grep -E '^TRIPWIRE_PRIVATE_CONFIG=' .env 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'"'"' \r')
if [ -z "$name" ]; then
  echo "TRIPWIRE_PRIVATE_CONFIG is not set in .env" >&2
  exit 1
fi

case "${1:-}" in
  config) file="config/${name}.yaml" ;;
  seed) file="data/seeds/companies_${name}.csv" ;;
  *) echo "usage: scripts/render_b64.sh config|seed" >&2; exit 2 ;;
esac

if [ ! -f "$file" ]; then
  echo "file not found (check TRIPWIRE_PRIVATE_CONFIG in .env)" >&2
  exit 1
fi
base64 < "$file" | tr -d '\n' | pbcopy
