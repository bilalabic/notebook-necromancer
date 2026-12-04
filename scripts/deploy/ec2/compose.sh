#!/usr/bin/env bash
# Run `docker compose` for the engine with the production override layers.
# Usage: scripts/deploy/ec2/compose.sh <docker compose arguments...>
# Works from any directory; the repo root is two levels above this script's folder.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
root="$(cd "$here/../../.." && pwd)"

files=(-f "$root/docker-compose.yml" -f "$here/docker-compose.prod.yml")
# Layer the gate and egress production override when the root compose defines `gate`.
if grep -Eq '^  gate:' "$root/docker-compose.yml"; then
  files+=(-f "$here/docker-compose.prod.gate.yml")
fi

# Match the host Docker socket GID so the non-root `gate` container can connect to it on Ubuntu EC2.
if [ -z "${DOCKER_GID:-}" ] && [ -S /var/run/docker.sock ]; then
  sock_gid="$(stat -c %g /var/run/docker.sock 2>/dev/null || true)"
  if [[ "$sock_gid" =~ ^[0-9]+$ ]]; then
    export DOCKER_GID="$sock_gid"
  fi
fi

cd "$root"
exec docker compose --project-directory "$root" "${files[@]}" "$@"
