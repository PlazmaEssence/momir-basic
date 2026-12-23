#!/bin/bash
# Installs the single-process version on a small Pi. Normally run for you by
# scripts/deploy_lite.sh. On the Pi: sudo bash scripts/setup_lite.sh
# Doesn't touch Wi-Fi and doesn't install the control panel; use
# pi-wifi-fallback for those.
set -euo pipefail

[[ "$(uname -s)" == Linux && $EUID -eq 0 ]] || { echo "Run this with sudo on the Pi." >&2; exit 1; }
REAL_USER="${SUDO_USER:?Run this with sudo, not as root}"
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if systemctl is-enabled --quiet momir.service 2>/dev/null; then
  echo "The full Momir setup is installed here and uses the same ports. Disable it first." >&2
  exit 1
fi

# Raspberry Pi OS's own packages: compiling these on a Zero W takes hours.
packages=(python3-fastapi python3-uvicorn python3-pil python3-usb python3-python-multipart
          python3-serial python3-requests python3-qrcode python3-yaml python3-venv)
if ! dpkg -s "${packages[@]}" >/dev/null 2>&1; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "${packages[@]}"
fi
if [[ ! -x "$PROJECT_DIR/.venv/bin/python" ]]; then
  sudo -u "$REAL_USER" python3 -m venv --system-site-packages "$PROJECT_DIR/.venv"
fi
if ! "$PROJECT_DIR/.venv/bin/pip" show -q python-escpos 2>/dev/null; then
  sudo -u "$REAL_USER" "$PROJECT_DIR/.venv/bin/pip" install -q --only-binary :all: python-escpos
fi
usermod -aG lp "$REAL_USER"  # USB printer access

sed -e "s#__PROJECT_DIR__#${PROJECT_DIR}#g" -e "s#__USER__#${REAL_USER}#g" \
  "$PROJECT_DIR/scripts/momir-lite.service" > /etc/systemd/system/momir-lite.service
systemctl daemon-reload
systemctl enable --quiet momir-lite.service
systemctl restart momir-lite.service
echo "Installed. Cards: port 8000. Upload: port 8001. Logs: journalctl -u momir-lite -f"
