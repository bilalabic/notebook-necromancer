#!/usr/bin/env bash
# Idempotent setup of the engine host: Ubuntu Server 24.04 or 26.04 LTS (arm64) on an EC2 t4g.large.
# Run as root (sudo) over SSH. Safe to run again; each step checks its own state.
#
#   sudo bash setup.sh --ref origin/main --env-file /root/necro.env [--start]
#   sudo bash setup.sh --ref v0.1.0 --ssm-prefix /necro/prod --region eu-central-1 --start
#   sudo bash setup.sh --ref origin/main --skip-env
#
# Options:
#   --ref REF          git ref to check out: origin/<branch>, a tag or a commit SHA (required)
#   --repo-url URL     default https://github.com/bilalabic/notebook-necromancer.git
#   --env-file PATH    install this file as /opt/notebook-necromancer/.env (mode 600)
#   --ssm-prefix P     build .env from the SecureString parameters under P (needs the instance
#                      role to allow ssm:GetParametersByPath on P and kms:Decrypt on its key)
#   --region R         AWS region for --ssm-prefix (default: the instance's region)
#   --swap-gb N        swap file size in GB (default 4)
#   --skip-env         provision host without creating .env (cannot combine with --start/--env-file/--ssm-prefix)
#   --start            start the service when the setup is done
# Without --env-file, --ssm-prefix or --skip-env an existing .env is kept; with none, the script stops.
# Secrets are never printed.
set -euo pipefail

APP_DIR=/opt/notebook-necromancer
APP_USER=necro
REPO_URL=https://github.com/bilalabic/notebook-necromancer.git
SWAP_GB=4
REF="" ENV_FILE="" SSM_PREFIX="" REGION="" START=0 SKIP_ENV=0

log() { printf 'setup: %s\n' "$*"; }
die() { printf 'setup: ERROR: %s\n' "$*" >&2; exit 1; }

while [ $# -gt 0 ]; do
  case "$1" in
    --ref) REF="${2:?--ref needs a value}"; shift 2 ;;
    --repo-url) REPO_URL="${2:?--repo-url needs a value}"; shift 2 ;;
    --env-file) ENV_FILE="${2:?--env-file needs a value}"; shift 2 ;;
    --ssm-prefix) SSM_PREFIX="${2:?--ssm-prefix needs a value}"; shift 2 ;;
    --region) REGION="${2:?--region needs a value}"; shift 2 ;;
    --swap-gb) SWAP_GB="${2:?--swap-gb needs a value}"; shift 2 ;;
    --skip-env) SKIP_ENV=1; shift ;;
    --start) START=1; shift ;;
    -h|--help) sed -n '2,20p' "$0"; exit 0 ;;
    *) die "unknown option: $1" ;;
  esac
done

[ "$(id -u)" -eq 0 ] || die "run as root (sudo)"
[ -n "$REF" ] || die "--ref is required"
[[ "$REF" =~ ^[A-Za-z0-9._/-]+$ ]] || die "--ref has characters outside A-Z a-z 0-9 . _ / -"
[[ "$SWAP_GB" =~ ^[0-9]+$ ]] || die "--swap-gb must be a number"
[ -z "$ENV_FILE" ] || [ -z "$SSM_PREFIX" ] || die "use --env-file or --ssm-prefix, not both"
if [ "$SKIP_ENV" -eq 1 ]; then
  [ "$START" -eq 0 ] || die "--skip-env cannot be combined with --start"
  [ -z "$ENV_FILE" ] || die "--skip-env cannot be combined with --env-file"
  [ -z "$SSM_PREFIX" ] || die "--skip-env cannot be combined with --ssm-prefix"
fi

. /etc/os-release
[ "${ID:-}" = ubuntu ] && [[ "${VERSION_ID:-}" =~ ^(24\.04|26\.04)$ ]] || die "expected Ubuntu 24.04 or 26.04, found ${PRETTY_NAME:-unknown}"
[ "$(dpkg --print-architecture)" = arm64 ] || log "WARNING: not arm64 ($(dpkg --print-architecture)); the plan assumes a t4g.large"

# 1. Docker Engine and the compose plugin from Docker's apt repository.
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ca-certificates curl git jq >/dev/null
if ! dpkg -s docker-ce >/dev/null 2>&1 || ! docker compose version >/dev/null 2>&1; then
  log "installing Docker Engine"
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
    >/etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin >/dev/null
fi

# 2. Docker log rotation (container json-file logs would otherwise grow without limit).
daemon_json=/etc/docker/daemon.json
if [ ! -f "$daemon_json" ]; then
  log "writing $daemon_json"
  cat >"$daemon_json" <<'JSON'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "5" }
}
JSON
  systemctl restart docker
elif ! grep -q '"max-size"' "$daemon_json"; then
  die "$daemon_json exists without log rotation; add log-opts max-size/max-file by hand"
fi
systemctl enable --now docker >/dev/null

# 3. Service user. Membership of the docker group is root-equivalent on this host: keep the
#    box single-purpose and do not add other users to that group.
if ! id "$APP_USER" >/dev/null 2>&1; then
  log "creating user $APP_USER"
  useradd --system --create-home --shell /usr/sbin/nologin "$APP_USER"
fi
usermod -aG docker "$APP_USER"

# 4. Swap file (8 GB RAM; notebook installs and builds can spike).
if ! swapon --show=NAME --noheadings | grep -qx /swapfile; then
  log "creating ${SWAP_GB} GB swap file"
  [ -f /swapfile ] || { fallocate -l "${SWAP_GB}G" /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null; }
  swapon /swapfile
fi
grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab

# 5. Repository at the requested ref, owned by the service user.
if [ ! -d "$APP_DIR/.git" ]; then
  log "cloning $REPO_URL"
  install -d -o "$APP_USER" -g "$APP_USER" "$APP_DIR"
  sudo -u "$APP_USER" git clone --quiet "$REPO_URL" "$APP_DIR"
fi
if [ -n "$(sudo -u "$APP_USER" git -C "$APP_DIR" status --porcelain --untracked-files=no)" ]; then
  die "$APP_DIR has local changes; commit or discard them first"
fi
sudo -u "$APP_USER" git -C "$APP_DIR" fetch --quiet --tags --prune origin
sudo -u "$APP_USER" git -C "$APP_DIR" checkout --quiet --detach "$REF"
log "checked out $(sudo -u "$APP_USER" git -C "$APP_DIR" rev-parse --short HEAD) ($REF)"

# 6. Environment file, mode 600, owned by the service user.
umask 077
if [ -n "$ENV_FILE" ]; then
  [ -f "$ENV_FILE" ] || die "--env-file not found: $ENV_FILE"
  install -m 600 -o "$APP_USER" -g "$APP_USER" "$ENV_FILE" "$APP_DIR/.env"
  log "installed .env from $ENV_FILE (delete that copy when you are done)"
elif [ -n "$SSM_PREFIX" ]; then
  command -v aws >/dev/null 2>&1 || { log "installing the AWS CLI (snap)"; snap install aws-cli --classic >/dev/null; }
  tmp="$(mktemp "$APP_DIR/.env.XXXXXX")"
  trap 'rm -f "$tmp"' EXIT
  region_args=()
  [ -z "$REGION" ] || region_args=(--region "$REGION")
  aws "${region_args[@]}" ssm get-parameters-by-path --path "$SSM_PREFIX" --recursive \
    --with-decryption --output json \
    | jq -r '.Parameters[]
        | (.Name | split("/") | last) as $k
        | if ($k | test("^[A-Z][A-Z0-9_]*$") | not) then error("bad variable name: " + $k)
          elif (.Value | test("[\r\n]")) then error("multi-line value in " + $k)
          else $k + "=" + .Value end' >"$tmp"
  [ -s "$tmp" ] || die "no parameters found under $SSM_PREFIX"
  chown "$APP_USER:$APP_USER" "$tmp"
  chmod 600 "$tmp"
  mv "$tmp" "$APP_DIR/.env"
  trap - EXIT
  log "wrote .env from SSM parameters under $SSM_PREFIX ($(wc -l <"$APP_DIR/.env") variables)"
elif [ -f "$APP_DIR/.env" ]; then
  chown "$APP_USER:$APP_USER" "$APP_DIR/.env"
  chmod 600 "$APP_DIR/.env"
  log "kept the existing .env"
elif [ "$SKIP_ENV" -eq 1 ]; then
  log "skipping .env install (--skip-env); install .env before starting necromancer.service"
else
  die "no .env: pass --env-file or --ssm-prefix"
fi

# 7. Engine data volumes (worker and sandbox run as uid/gid 10001) and compose validation.
for vol in necro_runs necro_envs necro_data; do
  if ! docker volume inspect "$vol" >/dev/null 2>&1; then
    docker volume create \
      --label com.docker.compose.project=notebook-necromancer \
      --label "com.docker.compose.volume=$vol" \
      "$vol" >/dev/null
  fi
  mp="$(docker volume inspect -f '{{.Mountpoint}}' "$vol")"
  [ -n "$mp" ] && [ -d "$mp" ] || die "volume mountpoint not found for $vol"
  chown 10001:10001 "$mp"
done
(cd "$APP_DIR" && sudo -u "$APP_USER" "$APP_DIR/scripts/deploy/ec2/compose.sh" config --quiet)
log "engine volumes ready and compose configuration is valid"

# 8. systemd unit.
install -m 644 "$APP_DIR/scripts/deploy/ec2/necromancer.service" /etc/systemd/system/necromancer.service
systemctl daemon-reload
systemctl enable necromancer.service >/dev/null
log "service enabled"
if [ "$START" -eq 1 ]; then
  systemctl restart necromancer.service
  log "service started: journalctl -u necromancer -f"
else
  log "not started; run: sudo systemctl start necromancer"
fi
