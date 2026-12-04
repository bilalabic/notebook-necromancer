#!/usr/bin/env bash
# Move the engine to another commit and restart it. Also the rollback: pass the previous ref.
#
#   sudo bash /opt/notebook-necromancer/scripts/deploy/ec2/update.sh origin/main
#   sudo bash /opt/notebook-necromancer/scripts/deploy/ec2/update.sh <previous-sha>
#
# Prints the commit it leaves, so the line can be kept for a rollback. To change the
# environment, rerun setup.sh with --env-file or --ssm-prefix instead.
set -euo pipefail

APP_DIR=/opt/notebook-necromancer
APP_USER=necro
REF="${1:?usage: update.sh <ref: origin/<branch>, tag or commit SHA>}"

[ "$(id -u)" -eq 0 ] || { echo "update: run as root (sudo)" >&2; exit 1; }
[[ "$REF" =~ ^[A-Za-z0-9._/-]+$ ]] || { echo "update: bad ref" >&2; exit 1; }

git_as() { sudo -u "$APP_USER" git -C "$APP_DIR" "$@"; }

if [ -n "$(git_as status --porcelain --untracked-files=no)" ]; then
  echo "update: $APP_DIR has local changes" >&2
  exit 1
fi
echo "update: currently at $(git_as rev-parse HEAD)"
git_as fetch --quiet --tags --prune origin
git_as checkout --quiet --detach "$REF"
echo "update: now at $(git_as rev-parse HEAD)"

(cd "$APP_DIR" && sudo -u "$APP_USER" "$APP_DIR/scripts/deploy/ec2/compose.sh" config --quiet)
# The unit file may have changed in the new commit.
install -m 644 "$APP_DIR/scripts/deploy/ec2/necromancer.service" /etc/systemd/system/necromancer.service
systemctl daemon-reload
# ExecStartPre rebuilds the images (arm64, on this box) before the new containers start.
systemctl restart necromancer.service
echo "update: restarted; follow with: journalctl -u necromancer -f"
