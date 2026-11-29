#!/usr/bin/env bash
# Nainstaluje systemd timer pro denní auto-update. Spusť jednou na serveru: sudo deploy/install-auto-update.sh
set -euo pipefail
APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_USER="${SUDO_USER:-$(stat -c %U "$APP_DIR")}"
for f in klikuj-update.service klikuj-update.timer; do
  sed -e "s|__APP_DIR__|$APP_DIR|g" -e "s|__USER__|$APP_USER|g" "$APP_DIR/deploy/$f" > "/etc/systemd/system/$f"
done
systemctl daemon-reload
systemctl enable --now klikuj-update.timer
systemctl list-timers klikuj-update.timer --no-pager
