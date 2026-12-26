#!/usr/bin/env bash
# Steps shared by the live installer (install.sh) and the SD card image build (image/stage-wildnetwork).
#   provision.sh --live    on a running Raspberry Pi: also reloads systemd and (re)starts the services
#   provision.sh --image   inside the image chroot: installs and enables only; nothing is started,
#                          no setup code is made (each Base makes its own at first boot)
#   provision.sh --update  run by wnupdate.py with a new release: only the Base files and units, then daemon-reload;
#                          no packages, no wdx-agent download, configs untouched, nothing (re)started
# Environment: WN_USER (required), WN_BASE_URL, WN_SRC (repository root; default: the folder above this script).
set -euo pipefail

MODE="${1:-}"
case "$MODE" in --live|--image|--update) ;; *) echo "usage: $0 --live|--image|--update"; exit 2 ;; esac
say() { printf '\033[1;36m%s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m%s\033[0m\n' "$*"; }

SRC="${WN_SRC:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
BASE_URL="${WN_BASE_URL:-https://wlnw.org}"
RUN_USER="${WN_USER:?WN_USER is required}"
RUN_GROUP="$(id -gn "$RUN_USER")"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"
APP_DIR="$RUN_HOME/birdnet-go-app"

if [ "$MODE" != --update ]; then
# --- packages ------------------------------------------------------------------------------------------------
# dnsmasq-base: NetworkManager needs it for the hotspot's DHCP (shared mode). alsa-utils: microphone detection.
# avahi-daemon: <host>.local and the _wlnw-base._tcp service that apps look for.
# bluez, python3-dbus, python3-gi: Bluetooth pickup (wnble.py).
PKGS=(network-manager modemmanager dnsmasq-base sqlite3 python3 curl ca-certificates alsa-utils avahi-daemon bluez python3-dbus python3-gi)
# The image carries BirdNET-Go as a container, so it needs Docker; BirdNET-Go's own installer adds it on a live install.
# pi-bluetooth brings up the Pi's onboard Bluetooth radio (Raspberry Pi OS has it already on a live install).
[ "$MODE" = --image ] && PKGS+=(docker.io pi-bluetooth)
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq "${PKGS[@]}" >/dev/null
if [ "$MODE" = --image ]; then
  usermod -aG docker,audio "$RUN_USER"
  # pi-gen installs cloud-init even when the image does not use it; keep it from changing the host name, users or
  # SSH keys at boot. The Base sets those itself at first boot.
  if [ -d /etc/cloud ]; then touch /etc/cloud/cloud-init.disabled; fi
fi

# --- wdx-agent -----------------------------------------------------------------------------------------------
install -d -m 755 /opt/wdx-agent /opt/wnbase
tmp="$(mktemp)"
if curl -fsSL "$BASE_URL/agent/wdx_agent.py" -o "$tmp" && grep -q "def pending_batch" "$tmp"; then
  install -m 755 "$tmp" /opt/wdx-agent/wdx_agent.py
  say "wdx-agent downloaded from $BASE_URL"
elif [ -f "$SRC/wdx_agent.py" ]; then
  install -m 755 "$SRC/wdx_agent.py" /opt/wdx-agent/wdx_agent.py
  warn "Download failed; using the copy of wdx_agent.py next to install.sh"
elif [ -f /opt/wdx-agent/wdx_agent.py ]; then
  warn "Download failed; keeping the wdx-agent already installed"
else
  rm -f "$tmp"; echo "Could not get wdx_agent.py (offline?). Put a copy next to install.sh and run again."; exit 1
fi
rm -f "$tmp"
fi

# --- wnbase --------------------------------------------------------------------------------------------------
install -d -m 755 /opt/wnbase
for f in wnbase.py wnble.py bleproto.py wnupdate.py mic.py bngauth.py wnnet.py tzgrid.py tzgrid.dat hotspot.sh firstboot.sh ssh-key.sh birdnet-go-unit.sh birdnet-go-check.sh setup-file.sh firewall.nft; do
  install -m 755 "$SRC/base/$f" "/opt/wnbase/$f"
done

if [ "$MODE" != --update ]; then

# --- configs (kept when present) -----------------------------------------------------------------------------
if [ ! -f /etc/wdx-agent.ini ]; then
  # In the image the station name is filled in at first boot, from the new host name.
  NAME="$( [ "$MODE" = --live ] && hostname || true )"
  cat > /etc/wdx-agent.ini <<INI
[agent]
endpoint = $BASE_URL/api/v1/events
api_key =
source = birdnet-go
# The Base's Wildlife Network key only accepts this system name.
system = wildnetwork-base
sensor_model = Wildlife Network Base
path = $APP_DIR/data/birdnet.db
station_name = $NAME
# latitude and longitude are added by the Base setup (wdx-agent cannot read them empty)
round_coords = 2
min_confidence = 0.7
interval_seconds = 60
status_interval_seconds = 900
state_file = /var/lib/wdx-agent/state.json
INI
  say "Wrote /etc/wdx-agent.ini"
else
  say "Keeping /etc/wdx-agent.ini"
fi
chmod 640 /etc/wdx-agent.ini
chown "root:$RUN_GROUP" /etc/wdx-agent.ini
install -d -m 755 -o "$RUN_USER" -g "$RUN_GROUP" /var/lib/wdx-agent
install -d -m 755 /etc/wnbase /var/lib/wnbase /etc/avahi/services

if [ ! -f /etc/wnbase/wnbase.ini ]; then
  cat > /etc/wnbase/wnbase.ini <<INI
[wnbase]
port = 80
agent_config = /etc/wdx-agent.ini
agent_module = /opt/wdx-agent/wdx_agent.py
agent_service = wdx-agent
# Empty: the path in /etc/wdx-agent.ini
birdnet_db =
clips_dir = $APP_DIR/data/clips
# BirdNET-Go settings; wnbase writes the station location here so its species range filter is right
birdnet_config = $APP_DIR/config/config.yaml
birdnet_container = birdnet-go
setup_code_file = /etc/wnbase/setup-code

[base]
# Time zone of the Base and BirdNET-Go, an IANA name such as Asia/Kolkata. Empty: looked up from the station location.
timezone =
# no: do not install new versions of the Base software and wdx-agent by themselves (Setup > Advanced)
auto_update = yes

[hotspot]
ifname = wlan0
ssid_prefix = Wildlife Network-
# yes: keep the hotspot up even when the Wi-Fi radio could join a known network
force = no
# At boot, how long home Wi-Fi gets before the hotspot starts; in hotspot mode, how often home Wi-Fi is tried
# again (only while no phone is on the hotspot); how long a dropped home Wi-Fi may be away before the hotspot.
boot_wait_seconds = 90
retry_seconds = 300
fallback_seconds = 180

[ble]
# Bluetooth pickup: a phone next to the Base collects detections and reads its status without joining its Wi-Fi.
enabled = yes
# How often the Base says it is there, in milliseconds (higher = less power, phones take longer to find it)
adv_interval_ms = 1000
# Detections per batch, wrong setup codes allowed per window (all phones together), idle session timeout
max_batch = 200
auth_fail_limit = 10
auth_fail_window_seconds = 600
idle_seconds = 120
# Also the older sign-in of BirdEcho before 0.25 (weaker against a recorded sign-in); no once every phone is updated
legacy_auth = yes
INI
  say "Wrote /etc/wnbase/wnbase.ini"
fi

# --- persistent journal (logs survive a power cut; capped at 200 MB) -------------------------------------------
install -d -m 755 /etc/systemd/journald.conf.d
install -m 644 "$SRC/systemd/journald.conf.d/wnbase.conf" /etc/systemd/journald.conf.d/wnbase.conf
install -d -m 2755 -g systemd-journal /var/log/journal 2>/dev/null || install -d -m 2755 /var/log/journal
if [ "$MODE" = --live ]; then
  systemctl restart systemd-journald || true
  journalctl --flush >/dev/null 2>&1 || true
fi
fi

# --- Bluetooth pickup packages (every mode, so Bases that update themselves get it too) --------------------------
# wn-ble.service only starts once these are there; an update must never fail because of them.
if ! dpkg -s bluez python3-dbus python3-gi >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  if [ "$MODE" = --update ]; then
    timeout 600 apt-get -o DPkg::Lock::Timeout=120 update -qq >/dev/null 2>&1 || true
    timeout 600 apt-get -o DPkg::Lock::Timeout=120 install -y -qq --no-install-recommends bluez python3-dbus python3-gi \
      >/dev/null 2>&1 || warn "Could not install the Bluetooth packages now; the next update tries again."
  fi
fi
systemctl enable bluetooth.service >/dev/null 2>&1 || true

# --- operating system security updates (every mode, so Bases that update themselves get it too) ---------------
# Debian security updates only (apt/52wnbase-unattended-upgrades); a restart only when an update needs one, at 05:30.
if ! dpkg -s unattended-upgrades >/dev/null 2>&1; then
  export DEBIAN_FRONTEND=noninteractive
  if [ "$MODE" = --update ]; then
    # An update must never fail because of this: without internet or with apt busy, the next update tries again.
    timeout 600 apt-get -o DPkg::Lock::Timeout=120 update -qq >/dev/null 2>&1 || true
    timeout 600 apt-get -o DPkg::Lock::Timeout=120 install -y -qq --no-install-recommends unattended-upgrades >/dev/null 2>&1 \
      || warn "Could not install unattended-upgrades now; the next update tries again."
  else
    apt-get install -y -qq --no-install-recommends unattended-upgrades >/dev/null
  fi
fi
if dpkg -s unattended-upgrades >/dev/null 2>&1; then
  install -m 644 "$SRC/apt/52wnbase-unattended-upgrades" /etc/apt/apt.conf.d/52wnbase-unattended-upgrades
  install -m 644 "$SRC/apt/20wnbase-auto-upgrades" /etc/apt/apt.conf.d/20wnbase-auto-upgrades
  systemctl enable apt-daily.timer apt-daily-upgrade.timer >/dev/null 2>&1 || true
  [ "$MODE" = --image ] || systemctl start apt-daily.timer apt-daily-upgrade.timer >/dev/null 2>&1 || true
fi

# --- services ------------------------------------------------------------------------------------------------
# The hotspot used to be started by wn-hotspot.service and a timer, and its profile connected by itself, so after a
# power cut it could take the radio before home Wi-Fi had finished scanning. wn-net.service decides now.
for u in wn-hotspot.timer wn-hotspot.service; do
  systemctl disable "$u" >/dev/null 2>&1 || true
  [ "$MODE" = --live ] && systemctl stop "$u" >/dev/null 2>&1 || true
  rm -f "/etc/systemd/system/$u"
done
for u in wnbase.service wn-net.service wn-ble.service wnbase-update.service wnbase-update.timer wnbase-update-boot.timer; do
  install -m 644 "$SRC/systemd/$u" /etc/systemd/system/
done
sed "s/__USER__/$RUN_USER/" "$SRC/systemd/wdx-agent.service" > /etc/systemd/system/wdx-agent.service
chmod 644 /etc/systemd/system/wdx-agent.service
# Automatic updates: once a night at a random time and 10 minutes after boot (wnupdate.py; off in Setup).
UNITS=(wnbase.service wn-net.service wdx-agent.service wn-ble.service wnbase-update.timer wnbase-update-boot.timer)
if [ "$MODE" = --image ]; then
  for u in wn-firstboot.service wn-ssh-key.service; do
    sed "s/__USER__/$RUN_USER/" "$SRC/systemd/$u" > "/etc/systemd/system/$u"
    chmod 644 "/etc/systemd/system/$u"
  done
  UNITS+=(wn-firstboot.service wn-ssh-key.service docker.service)
fi
# wdx-agent starts after network-online.target; with NetworkManager that target only means something when
# NetworkManager-wait-online is enabled (it gives up after a while, so a Base without a network still starts).
UNITS+=(NetworkManager-wait-online.service)
# Works in a chroot too: enabling only writes the symlinks.
systemctl enable "${UNITS[@]}" >/dev/null 2>&1

if [ "$MODE" = --update ]; then
  systemctl daemon-reload
  # The timers themselves: enabling does not start a timer on a running system.
  systemctl start wnbase-update.timer wnbase-update-boot.timer >/dev/null 2>&1 || true
fi

if [ "$MODE" = --live ]; then
  systemctl daemon-reload
  # Also fixes an existing hotspot profile (autoconnect no). On a Base installed over Wi-Fi it finds home Wi-Fi
  # connected and leaves it alone.
  systemctl restart wn-net.service
  systemctl restart wnbase.service
  systemctl restart wn-ble.service || true
  systemctl restart wdx-agent.service || true
  systemctl start wnbase-update.timer wnbase-update-boot.timer >/dev/null 2>&1 || true
fi
