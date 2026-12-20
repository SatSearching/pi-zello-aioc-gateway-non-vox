#!/usr/bin/env bash
# Setup for Raspberry Pi OS (Debian Trixie, 64-bit). Run as your normal user (uses sudo).
set -euo pipefail

INSTALL_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_USER="${SUDO_USER:-$(id -un)}"
RUN_HOME="$(getent passwd "$RUN_USER" | cut -d: -f6)"

echo "==> Installing system packages"
sudo apt-get update
sudo apt-get install -y libopus0 portaudio19-dev python3-venv python3-dev build-essential

echo "==> Creating virtualenv and installing Python requirements"
python3 -m venv "$INSTALL_DIR/.venv"
"$INSTALL_DIR/.venv/bin/pip" install --upgrade pip
"$INSTALL_DIR/.venv/bin/pip" install -r "$INSTALL_DIR/requirements.txt"

echo "==> Adding $RUN_USER to dialout and audio groups"
sudo usermod -aG dialout,audio "$RUN_USER"

if [ ! -f "$INSTALL_DIR/config.json" ]; then
  cp "$INSTALL_DIR/config.example.json" "$INSTALL_DIR/config.json"
  chmod 600 "$INSTALL_DIR/config.json"
  echo "==> Created config.json - edit it with your Zello credentials"
fi
echo "==> Disabling USB autosuspend and WirePlumber capture lock for AIOC"
echo 'ACTION=="add", SUBSYSTEM=="usb", ATTR{idVendor}=="1209", ATTR{idProduct}=="7388", TEST=="power/control", ATTR{power/control}="on"' \
    | sudo tee /etc/udev/rules.d/99-aioc-no-suspend.rules >/dev/null
sudo udevadm control --reload-rules 2>/dev/null || true
sudo udevadm trigger 2>/dev/null || true

sudo -u "$RUN_USER" mkdir -p "$RUN_HOME/.config/wireplumber/wireplumber.conf.d"
sudo -u "$RUN_USER" tee "$RUN_HOME/.config/wireplumber/wireplumber.conf.d/99-ignore-aioc.conf" >/dev/null <<'WP'
monitor.alsa.rules = [
  {
    matches = [
      { device.vendor.id = "0x1209", device.product.id = "0x7388" }
    ]
    actions = {
      update-props = {
        device.disabled = true
      }
    }
  }
]
WP

echo "==> Installing systemd service"
sed -e "s|@USER@|$RUN_USER|g" -e "s|@INSTALL_DIR@|$INSTALL_DIR|g" \
    "$INSTALL_DIR/zello-gateway.service" | sudo tee /etc/systemd/system/zello-gateway.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable zello-gateway.service
amixer -c 2 sset 'AIOC Audio Out Volume' 100% unmute 2>/dev/null || true
sudo alsactl store 2>/dev/null || true

cat <<EOF

Setup complete.
  1. Put your Zello developer private key at: $INSTALL_DIR/private.pem  (chmod 600)
  2. Edit $INSTALL_DIR/config.json (issuer, username, password, channel)
  3. Start:  sudo systemctl start zello-gateway   (also starts on every boot)
  4. Logs:   journalctl -u zello-gateway -f
  5. Dashboard: http://<pi-ip>:5000
Log out/in (or reboot) so the new group membership applies to your interactive shell.
EOF
