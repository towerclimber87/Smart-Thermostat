#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run this with sudo: sudo ./scripts/install-native.sh" >&2
  exit 1
fi

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

write_if_changed() {
  local target="$1"
  local mode="${2:-}"
  local tmp
  tmp="$(mktemp)"
  cat >"$tmp"
  if [[ ! -f "$target" ]] || ! cmp -s "$tmp" "$target"; then
    mkdir -p "$(dirname "$target")"
    if [[ -n "$mode" ]]; then
      install -m "$mode" "$tmp" "$target"
    else
      install -m 0644 "$tmp" "$target"
    fi
  fi
  rm -f "$tmp"
}

configure_sd_endurance_logging() {
  # This unit is an appliance, so retaining logs after a reboot is less valuable
  # than avoiding constant flash writes. Current-boot journalctl remains fully
  # available in RAM. ForwardToSyslog=no also prevents a traditional rsyslog
  # daemon from duplicating journal traffic into /var/log on the SD card.
  local target="/etc/systemd/journald.conf.d/90-smart-thermostat-sd-endurance.conf"
  local tmp
  local changed=0
  tmp="$(mktemp)"
  cat >"$tmp" <<'EOF'
[Journal]
Storage=volatile
ForwardToSyslog=no
RuntimeMaxUse=32M
RuntimeMaxFileSize=8M
MaxRetentionSec=2d
EOF
  if [[ ! -f "$target" ]] || ! cmp -s "$tmp" "$target"; then
    install -d -m 0755 "$(dirname "$target")"
    install -m 0644 "$tmp" "$target"
    changed=1
  fi
  rm -f "$tmp"
  if [[ "$changed" -eq 1 ]]; then
    systemctl restart systemd-journald.service 2>/dev/null || true
    echo "Configured volatile system journal for SD-card endurance."
  else
    echo "Volatile system journal already configured."
  fi
}

report_sd_endurance_risks() {
  # Report higher-risk OS settings but do not change them automatically. Disk
  # swap and root-filesystem mount options depend on the Pi's RAM/image layout;
  # changing either blindly can reduce stability or make the unit unbootable.
  if command -v swapon >/dev/null 2>&1; then
    if swapon --noheadings --show=NAME,TYPE 2>/dev/null | grep -Eq '[[:space:]]file$'; then
      echo "SD endurance note: disk-backed swap is active. It was left unchanged for safety."
    fi
  fi
  if command -v findmnt >/dev/null 2>&1; then
    local root_opts
    root_opts="$(findmnt -no OPTIONS / 2>/dev/null || true)"
    if [[ -n "$root_opts" && ",$root_opts," != *,noatime,* ]]; then
      echo "SD endurance note: root filesystem is not mounted noatime. It was left unchanged for boot safety."
    fi
  fi
}

# Prefer the real owner of the project folder. The panel Fetch Update path runs
# this installer from a root-owned transient systemd unit, where SUDO_USER and
# logname can be empty or wrong. If we guess the wrong user here, the native
# service gets written with the wrong HOME/XAUTHORITY and the screen can land at
# a black tty with a blinking cursor.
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
  APP_HOME="$(eval echo "~${APP_USER}")"
fi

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

configure_git_deploy_exclusions() {
  # GitHub can keep repo-only supporting documents here, but the tablet should
  # not spend SD-card space deploying them. Sparse checkout prevents future
  # fetch/reset runs from materializing top-level Supporting/ on the unit.
  [[ -d "$APP_DIR/.git" ]] || return 0
  mkdir -p "$APP_DIR/.git/info"
  cat >"$APP_DIR/.git/info/sparse-checkout" <<'SPARSE_CHECKOUT'
/*
!/Supporting/
!/Supporting/**
SPARSE_CHECKOUT
  chown "$APP_USER:$APP_USER" "$APP_DIR/.git/info/sparse-checkout" 2>/dev/null || true
  run_as_app_user git -C "$APP_DIR" config core.sparseCheckout true || true
  run_as_app_user git -C "$APP_DIR" config core.sparseCheckoutCone false || true
  rm -rf "$APP_DIR/Supporting"
  run_as_app_user git -C "$APP_DIR" read-tree -mu HEAD 2>/dev/null || true
  rm -rf "$APP_DIR/Supporting"
}

if [[ ! -f "$APP_DIR/server.py" || ! -f "$APP_DIR/native_app/main.py" ]]; then
  echo "This does not look like the SmartThermostatNative folder: $APP_DIR" >&2
  exit 1
fi

REQUIRED_PACKAGES=(
  python3
  python3-pyqt5
  python3-openpyxl
  python3-pil
  python3-cryptography
  avahi-daemon
  xserver-xorg
  xinit
  x11-xserver-utils
  libxtst6
  xserver-xorg-legacy
  unclutter
  dbus-x11
)
MISSING_PACKAGES=()
for pkg in "${REQUIRED_PACKAGES[@]}"; do
  if ! dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q "install ok installed"; then
    MISSING_PACKAGES+=("$pkg")
  fi
done
if (( ${#MISSING_PACKAGES[@]} )); then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y "${MISSING_PACKAGES[@]}"
else
  echo "Native UI dependencies already installed; skipping apt package refresh."
fi

# Photo sync discovery uses avahi-browse even when Samba is unavailable.
if ! dpkg-query -W -f='${Status}' avahi-utils 2>/dev/null | grep -q "install ok installed"; then
  if ! (apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends avahi-utils); then
    echo "Optional mDNS discovery utility unavailable; UDP photo discovery remains available." >&2
  fi
fi

# Provision optional photo sharing without starting the distro's default Samba
# server. Existing Samba installations are not reconfigured or stopped.
if ! dpkg-query -W -f='${Status}' samba 2>/dev/null | grep -q "install ok installed"; then
  systemctl mask smbd.service nmbd.service samba-ad-dc.service 2>/dev/null || true
fi
PHOTO_SHARE_PACKAGES=()
for pkg in samba samba-vfs-modules; do
  if ! dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q "install ok installed"; then
    PHOTO_SHARE_PACKAGES+=("$pkg")
  fi
done
if (( ${#PHOTO_SHARE_PACKAGES[@]} )); then
  if apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${PHOTO_SHARE_PACKAGES[@]}"; then
    echo "Optional network photo sharing packages installed (dedicated service remains on demand)."
  else
    echo "Network photo sharing dependencies unavailable; other thermostat features remain available." >&2
  fi
fi

configure_sd_endurance_logging
report_sd_endurance_risks

# Let systemd launch the appliance X server as the pi user. Only touch the
# config file when content actually changes, so updates do not create avoidable
# SD-card metadata writes.
write_if_changed /etc/X11/Xwrapper.config <<EOF
allowed_users=anybody
needs_root_rights=yes
EOF

APP_UID="$(id -u "$APP_USER" 2>/dev/null || echo 0)"
APP_GID="$(id -g "$APP_USER" 2>/dev/null || echo 0)"
CURRENT_OWNER="$(stat -c '%u:%g' "$APP_DIR" 2>/dev/null || echo '')"
if [[ "$CURRENT_OWNER" != "$APP_UID:$APP_GID" ]]; then
  chown -R "$APP_USER:$APP_USER" "$APP_DIR"
else
  echo "Project ownership already correct; skipping recursive chown."
fi

configure_git_deploy_exclusions

# The backend writes live settings to data/*.json through temp files such as
# thermostat-state.json.tmp. Manual restores and sudo-run updates can leave the
# data folder or restored JSON files owned by root even when the project folder
# itself is owned by the panel user. That causes both failures below:
#   - Set temp failed: [Errno 13] Permission denied: .../data/thermostat-state.json.tmp
#   - git reset unable to unlink old data/*.json: Permission denied
# Repair the writable runtime data area every install, even when the project
# owner already looked correct.
install -d -o "$APP_USER" -g "$APP_USER" -m 0775 "$APP_DIR/data"
chown -R "$APP_USER:$APP_USER" "$APP_DIR/data" 2>/dev/null || true
find "$APP_DIR/data" -type d -exec chmod u+rwx,g+rx {} + 2>/dev/null || true
find "$APP_DIR/data" -type f -name '*.json' -exec chmod u+rw,g+rw {} + 2>/dev/null || true
find "$APP_DIR/data" -maxdepth 1 -type f -name '*.tmp' -delete 2>/dev/null || true

for script in "$APP_DIR/scripts/native-xinit.sh" "$APP_DIR/scripts/run-native.sh" "$APP_DIR/scripts/safe-native-update.sh"; do
  [[ -x "$script" ]] || chmod +x "$script"
done

# Stop and disable browser/web kiosk services if they exist. The new backend still listens on 8080 for local API calls.
for svc in smart-thermostat-kiosk.service smart-thermostat-web.service smart-thermostat-native.service; do
  systemctl stop "$svc" 2>/dev/null || true
  systemctl disable "$svc" 2>/dev/null || true
done

# The native UI owns tty1. If getty keeps tty1, xinit can hang and leave the terminal visible.
systemctl disable --now getty@tty1.service 2>/dev/null || true

# Make sure the touch UI user can access display, input, and GPU devices on Raspberry Pi OS.
usermod -aG tty,video,input,render "$APP_USER" 2>/dev/null || true

# Let the native panel start the self-update transient systemd unit without a
# password prompt. The actual update runs as a separate root-owned systemd unit,
# outside the backend service cgroup, so restarting the backend will not kill it.
SUDOERS_FILE="/etc/sudoers.d/smart-thermostat-panel"
SYSTEMD_RUN_BIN="$(command -v systemd-run || echo /usr/bin/systemd-run)"
SYSTEMCTL_BIN="$(command -v systemctl || echo /usr/bin/systemctl)"
MOUNT_BIN="$(command -v mount || echo /usr/bin/mount)"
UMOUNT_BIN="$(command -v umount || echo /usr/bin/umount)"

# USB config backups must never mount inside the Git checkout. Older builds used
# data/usb-mounts, which can make git clean fail with "Device or resource busy".
# Clean that legacy folder up and use a runtime folder outside the repo instead.
LEGACY_USB_ROOT="$APP_DIR/data/usb-mounts"
if [[ -d "$LEGACY_USB_ROOT" ]]; then
  python3 - <<PY_CLEANUP
from pathlib import Path
import shutil, subprocess
root = Path(${LEGACY_USB_ROOT@Q})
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
    print(f'Could not inspect legacy USB mounts: {exc}')
for mount in sorted(mounts, key=lambda p: len(str(p)), reverse=True):
    print(f'Unmounting legacy USB mount: {mount}')
    subprocess.run(['umount', str(mount)], check=False)
shutil.rmtree(root, ignore_errors=True)
PY_CLEANUP
fi
RUNTIME_USB_ROOT="/run/smart-thermostat-backend/usb-mounts"
mkdir -p "$RUNTIME_USB_ROOT"
chown "$APP_USER:$APP_USER" "$RUNTIME_USB_ROOT" 2>/dev/null || true

write_if_changed "$SUDOERS_FILE" 0440 <<EOF
$APP_USER ALL=(root) NOPASSWD: $SYSTEMD_RUN_BIN, $SYSTEMCTL_BIN, $MOUNT_BIN, $UMOUNT_BIN
EOF
# An unchanged file can still have incorrect owner/mode on an older unit.
# sudo rejects such a file, including requests to launch the photo share.
chown root:root "$SUDOERS_FILE"
chmod 0440 "$SUDOERS_FILE"
if command -v visudo >/dev/null 2>&1; then
  visudo -cf "$SUDOERS_FILE" >/dev/null
fi

# Advertise the native thermostat backend to Home Assistant over mDNS/DNS-SD.
# The HA custom integration listens for _iha-thermostat._tcp.local.; this Avahi
# service makes the native-only panel discoverable without needing the old web UI.
mkdir -p /etc/avahi/services
python3 - <<PY_AVAHI
from pathlib import Path
import html
import json
import os
import socket

app_dir = Path(${APP_DIR@Q})
service_path = Path('/etc/avahi/services/iha-thermostat.service')

def safe_slug(value: str) -> str:
    return ''.join(ch.lower() if ch.isalnum() else '-' for ch in str(value or '')).strip('-')

def raspberry_pi_serial() -> str:
    for candidate in (Path('/sys/firmware/devicetree/base/serial-number'), Path('/proc/device-tree/serial-number')):
        try:
            value = candidate.read_bytes().decode('utf-8', errors='ignore').replace('\x00', '').strip()
        except OSError:
            value = ''
        if value:
            slug = safe_slug(value)
            if slug:
                return slug
    try:
        for line in Path('/proc/cpuinfo').read_text(encoding='utf-8', errors='ignore').splitlines():
            if line.lower().startswith('serial') and ':' in line:
                slug = safe_slug(line.split(':', 1)[1].strip())
                if slug:
                    return slug
    except OSError:
        pass
    return ''

def primary_mac_address() -> str:
    candidates = []
    try:
        interfaces = list(Path('/sys/class/net').iterdir())
    except OSError:
        interfaces = []
    for interface in interfaces:
        name = interface.name
        if name == 'lo':
            continue
        try:
            raw_mac = (interface / 'address').read_text(encoding='utf-8').strip().lower()
        except OSError:
            continue
        compact = ''.join(ch for ch in raw_mac if ch in '0123456789abcdef')
        if len(compact) != 12 or compact in {'000000000000', 'ffffffffffff'}:
            continue
        priority = 50
        if name.startswith('eth'):
            priority = 0
        elif name.startswith('en'):
            priority = 5
        elif name.startswith('wlan'):
            priority = 10
        elif name.startswith('wl'):
            priority = 15
        candidates.append((priority, name, compact))
    if candidates:
        candidates.sort()
        return candidates[0][2]
    return ''

def read_name() -> str:
    for candidate in (app_dir / 'data' / 'thermostat-state.json', app_dir / 'data' / 'panel-config.json'):
        try:
            data = json.loads(candidate.read_text(encoding='utf-8'))
        except Exception:
            continue
        for path in (('thermostat', 'name'), ('config', 'thermostat', 'name')):
            current = data
            for key in path:
                current = current.get(key) if isinstance(current, dict) else None
            if isinstance(current, str) and current.strip():
                return current.strip()[:80]
    return 'IHA Thermostat'

def stable_serial() -> str:
    configured = os.environ.get('SMART_THERMOSTAT_SERIAL', '').strip()
    if configured:
        return configured
    board_serial = raspberry_pi_serial()
    if board_serial:
        return f'iha-smart-thermostat-pi-{board_serial}'
    mac_address = primary_mac_address()
    if mac_address:
        return f'iha-smart-thermostat-mac-{mac_address}'
    for machine_path in (Path('/etc/machine-id'), Path('/var/lib/dbus/machine-id')):
        try:
            machine_id = machine_path.read_text(encoding='utf-8').strip()
        except OSError:
            machine_id = ''
        if machine_id:
            return f'iha-smart-thermostat-machine-{machine_id[:12]}'
    hostname = safe_slug(socket.gethostname() or 'local')
    return f'iha-smart-thermostat-host-{hostname or "local"}'

name = read_name()
serial = stable_serial()
mac_address = primary_mac_address()
xml = f"""<?xml version="1.0" standalone='no'?><!--*-nxml-*-->
<!DOCTYPE service-group SYSTEM "avahi-service.dtd">
<service-group>
  <name replace-wildcards="yes">{html.escape(name)} on %h</name>
  <service>
    <type>_iha-thermostat._tcp</type>
    <port>8080</port>
    <txt-record>path=/api/discovery</txt-record>
    <txt-record>api_path=/api</txt-record>
    <txt-record>serial={html.escape(serial)}</txt-record>
    <txt-record>unique_id={html.escape(serial)}</txt-record>
    <txt-record>id={html.escape(serial)}</txt-record>
    <txt-record>mac_address={html.escape(mac_address)}</txt-record>
    <txt-record>name={html.escape(name)}</txt-record>
  </service>
</service-group>
"""
current = ''
try:
    current = service_path.read_text(encoding='utf-8')
except OSError:
    pass
if current != xml:
    service_path.write_text(xml, encoding='utf-8')
    print(f'Wrote Home Assistant discovery service: {service_path} ({serial})')
else:
    print(f'Home Assistant discovery service already current: {service_path} ({serial})')
PY_AVAHI
systemctl enable --now avahi-daemon.service 2>/dev/null || true
systemctl restart avahi-daemon.service 2>/dev/null || true

sed -e "s|@APP_DIR@|$APP_DIR|g" -e "s|@APP_USER@|$APP_USER|g" -e "s|@APP_HOME@|$APP_HOME|g" \
  "$APP_DIR/systemd/smart-thermostat-backend.service.template" | write_if_changed /etc/systemd/system/smart-thermostat-backend.service
sed -e "s|@APP_DIR@|$APP_DIR|g" -e "s|@APP_USER@|$APP_USER|g" -e "s|@APP_HOME@|$APP_HOME|g" \
  "$APP_DIR/systemd/smart-thermostat-native.service.template" | write_if_changed /etc/systemd/system/smart-thermostat-native.service

# Install optional safeguards without touching fstab, root mount options or
# existing Wi-Fi credentials. NetworkManager must already be the Wi-Fi manager.
for service in smart-thermostat-boot-integrity smart-thermostat-network-failover; do
  sed -e "s|@APP_DIR@|$APP_DIR|g" \
    "$APP_DIR/systemd/${service}.service.template" | write_if_changed "/etc/systemd/system/${service}.service"
done

# The privileged supervisor is copied to a root-owned path; the repository's
# photo importer runs as the non-root application user. Never enable this
# service globally: the backend starts it only with both photo switches enabled.
systemctl stop smart-thermostat-photo-share.service 2>/dev/null || true
# A cloned image may retain a /dev/null unit mask. This is our own optional
# service, never globally enabled; it remains gated by saved photo settings.
systemctl unmask smart-thermostat-photo-share.service 2>/dev/null || true
systemctl --runtime unmask smart-thermostat-photo-share.service 2>/dev/null || true
# Remove only the exact temporary troubleshooting override now covered by the unit.
photo_fix=/etc/systemd/system/smart-thermostat-photo-share.service.d/10-ram-inbox-fix.conf
if [[ -f "$photo_fix" ]] && cmp -s "$photo_fix" <(printf '[Service]\nRuntimeDirectory=\nRuntimeDirectory=smart-thermostat-photo-share\n'); then
  rm -f "$photo_fix"
fi
if ! getent passwd iha-photos >/dev/null; then
  useradd --system --user-group --no-create-home --shell /usr/sbin/nologin iha-photos
fi
install -d -m 0755 /usr/local/libexec /run/smart-thermostat-photo-inbox
# Recreate the mount point after reboot without using a conflicting RuntimeDirectory.
printf '%s\n' 'd /run/smart-thermostat-photo-inbox 0755 root root -' | write_if_changed /etc/tmpfiles.d/smart-thermostat-photo-share.conf
systemd-tmpfiles --create /etc/tmpfiles.d/smart-thermostat-photo-share.conf || true
install -o root -g root -m 0755 "$APP_DIR/scripts/photo-share-service.py" /usr/local/libexec/iha-photo-share-service.py
sed -e "s|@APP_DIR@|$APP_DIR|g" -e "s|@APP_USER@|$APP_USER|g" \
  "$APP_DIR/systemd/smart-thermostat-photo-share.service.template" | write_if_changed /etc/systemd/system/smart-thermostat-photo-share.service

# Hostname helper is root-owned and accepts only the saved display name.
# No broad new sudo permission or device/network configuration changes.
install -o root -g root -m 0755 "$APP_DIR/scripts/panel-hostname.py" /usr/local/libexec/iha-panel-hostname.py
sed -e "s|@APP_DIR@|$APP_DIR|g" \
  "$APP_DIR/systemd/smart-thermostat-hostname.service.template" | write_if_changed /etc/systemd/system/smart-thermostat-hostname.service
cat "$APP_DIR/systemd/smart-thermostat-hostname.timer" | write_if_changed /etc/systemd/system/smart-thermostat-hostname.timer

systemctl daemon-reload
systemctl reset-failed smart-thermostat-photo-share.service 2>/dev/null || true
systemctl enable --now smart-thermostat-hostname.timer || true
systemctl start --no-block smart-thermostat-hostname.service || true
systemctl enable smart-thermostat-backend.service
systemctl enable smart-thermostat-native.service
systemctl restart smart-thermostat-backend.service
systemctl restart smart-thermostat-native.service
# A one-shot validation creates verified recovery snapshots before starting the guard.
# It is safe to repeat and does not change boot files unless cmdline is clearly corrupt.
/usr/bin/python3 "$APP_DIR/scripts/boot-integrity-guard.py" --once || true
systemctl enable --now smart-thermostat-boot-integrity.service || true
if command -v nmcli >/dev/null 2>&1 && systemctl is-active --quiet NetworkManager.service; then
  systemctl enable --now smart-thermostat-network-failover.service || true
else
  echo "Ethernet/Wi-Fi failover not enabled: NetworkManager is not active."
fi

echo "Installed SmartThermostatNative from $APP_DIR"
echo "Backend: systemctl status smart-thermostat-backend.service"
echo "Native UI: systemctl status smart-thermostat-native.service"
