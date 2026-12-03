#!/usr/bin/env bash
# Run `docker compose` for the engine with the production override layers.
# Usage: scripts/deploy/ec2/compose.sh <docker compose arguments...>
# Works from any directory; the repo root is two levels above this script's folder.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../../.." && pwd)"

files=(-f "$root/docker-compose.yml" -f "$here/docker-compose.prod.yml")
# The gate and egress services arrive with the code-pulse compose; layer their override only then.
if grep -Eq '^  gate:' "$root/docker-compose.yml"; then
  files+=(-f "$here/docker-compose.prod.gate.yml")
fi

exec docker compose --project-directory "$root" "${files[@]}" "$@"
