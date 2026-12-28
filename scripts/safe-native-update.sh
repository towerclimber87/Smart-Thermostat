#!/usr/bin/env bash
set -Eeuo pipefail

APP_DIR="${SMART_THERMOSTAT_UPDATE_APP_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$APP_DIR"
if [[ "$(id -u)" -ne 0 ]]; then
  exec sudo env SMART_THERMOSTAT_UPDATE_APP_DIR="$APP_DIR" /bin/bash "${BASH_SOURCE[0]}" "$@"
fi

APP_USER="${SUDO_USER:-}"
if [[ -z "$APP_USER" || "$APP_USER" == "root" ]]; then
  APP_USER="$(stat -c '%U' "$APP_DIR" 2>/dev/null || true)"
fi
if [[ -z "$APP_USER" || "$APP_USER" == "UNKNOWN" || "$APP_USER" == "root" ]]; then
  APP_USER="$(logname 2>/dev/null || true)"
fi
if [[ -z "$APP_USER" || "$APP_USER" == "root" ]]; then
  if id david >/dev/null 2>&1; then
    APP_USER="david"
  elif id pi >/dev/null 2>&1; then
    APP_USER="pi"
  else
    APP_USER="root"
  fi
fi
APP_HOME="$(getent passwd "$APP_USER" | cut -d: -f6)"
if [[ -z "$APP_HOME" || ! -d "$APP_HOME" ]]; then
  APP_HOME="$HOME"
fi
BACKUP_ROOT="$APP_HOME/thermostat-pi-data-backups"

run_as_app_user() {
  if [[ "$(id -u)" -eq 0 && "$APP_USER" != "root" ]]; then
    if command -v runuser >/dev/null 2>&1; then
      runuser -u "$APP_USER" -- "$@"
    else
      su -s /bin/bash "$APP_USER" -c "$(printf '%q ' "$@")"
    fi
  else
    "$@"
  fi
}

cleanup_legacy_usb_mounts() {
  local root="$APP_DIR/data/usb-mounts"
  [[ -d "$root" ]] || return 0
  python3 - <<PY_CLEANUP
from pathlib import Path
import shutil, subprocess
root = Path(${root@Q})
mounts = []
try:
    for line in Path('/proc/mounts').read_text(errors='ignore').splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        mount = Path(parts[1].replace('\\040', ' '))
        try:
            mount.resolve().relative_to(root.resolve())
            mounts.append(mount)
        except Exception:
            continue
except Exception as exc:
    raise RuntimeError(f'Could not inspect legacy USB mounts: {exc}') from exc
for mount in sorted(mounts, key=lambda p: len(str(p)), reverse=True):
    print(f'Unmounting legacy USB mount: {mount}')
    subprocess.run(['umount', str(mount)], check=True)
shutil.rmtree(root)
PY_CLEANUP
}

configure_git_deploy_exclusions() {
  # Keep repo-only supporting documents out of the wall-panel checkout. The
  # project can track a top-level Supporting/ folder in GitHub, but the tablet
  # update path should never deploy it to the unit.
  [[ -d "$APP_DIR/.git" ]] || return 0
  mkdir -p "$APP_DIR/.git/info"
  cat >"$APP_DIR/.git/info/sparse-checkout" <<'SPARSE_CHECKOUT'
/*
!/Supporting/
!/Supporting/**
SPARSE_CHECKOUT
  chown "$APP_USER:$APP_USER" "$APP_DIR/.git/info/sparse-checkout" 2>/dev/null || true
  run_as_app_user git config core.sparseCheckout true || true
  run_as_app_user git config core.sparseCheckoutCone false || true
  rm -rf "$APP_DIR/Supporting"
}

repair_data_permissions() {
  mkdir -p "$APP_DIR/data"
  chown -R "$APP_USER:$APP_USER" "$APP_DIR/data" 2>/dev/null || true
  find "$APP_DIR/data" -type d -exec chmod u+rwx,g+rx {} + 2>/dev/null || true
  find "$APP_DIR/data" -type f -name '*.json' -exec chmod u+rw,g+rw {} + 2>/dev/null || true
  find "$APP_DIR/data" -maxdepth 1 -type f -name '*.tmp' -delete 2>/dev/null || true
}

# Fetch before pausing HVAC / touchscreen services, minimizing downtime.
# Runtime settings must never be shipped in the incoming code revision.
run_as_app_user git fetch origin Development
if [[ -n "$(run_as_app_user git ls-tree -r --name-only origin/Development -- data/)" ]]; then
  echo "Refusing update: remote revision contains device-local data/ files" >&2
  exit 1
fi

old_umask=$(umask)
umask 077
mkdir -p "$BACKUP_ROOT"
backup_dir="$(mktemp -d "$BACKUP_ROOT/$(date +%F-%H%M%S)-XXXXXX")"
restore_required=0
services_paused=0
restore_data() {
  mkdir -p data || return 1
  cp -a "$backup_dir/data/." data/ || return 1
  diff -qr "$backup_dir/data" data || return 1
  sync || return 1
}
finish_update() {
  local rc=$?
  trap - EXIT
  if (( rc != 0 )); then
    echo "Update failed (exit $rc). Settings backup: $backup_dir" >&2
    if (( restore_required )); then
      if ! restore_data; then
        echo "ERROR: settings restore could not be verified; services remain stopped. Recover from $backup_dir/data" >&2
        exit "$rc"
      fi
      repair_data_permissions
    fi
    if (( services_paused )); then
      systemctl start smart-thermostat-backend.service smart-thermostat-native.service || true
    fi
  fi
  exit "$rc"
}
trap finish_update EXIT
services_paused=1
systemctl stop smart-thermostat-native.service
systemctl stop smart-thermostat-photo-share.service 2>/dev/null || true
systemctl stop smart-thermostat-backend.service
cleanup_legacy_usb_mounts
mkdir -p data "$backup_dir/data"
# Capture everything, including independently persisted shared settings and
# any future configuration files. Do not clean or mutate data before backup.
cp -a data/. "$backup_dir/data/"
diff -qr data "$backup_dir/data"
sync
echo "Verified settings backup: $backup_dir/data"

restore_required=1
repair_data_permissions
configure_git_deploy_exclusions
run_as_app_user git reset --hard origin/Development
run_as_app_user git clean -fd -e /data/
rm -rf "$APP_DIR/Supporting"
restore_data
restore_required=0
repair_data_permissions
chmod +x scripts/*.sh
umask "$old_umask"
# install-native already starts the services after configuration is restored.
if [[ "$(id -u)" -eq 0 ]]; then
  ./scripts/install-native.sh
else
  sudo ./scripts/install-native.sh
fi
services_paused=0
sleep 8
systemctl status smart-thermostat-backend.service smart-thermostat-native.service --no-pager -l
