#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
UNIT_DIR="${HOME}/.config/systemd/user"
PW_DIR="${HOME}/.config/pipewire/pipewire.conf.d"
WP_DIR="${HOME}/.config/wireplumber/wireplumber.conf.d"
BIN_DIR="${HOME}/.local/bin"

mkdir -p "${UNIT_DIR}" "${PW_DIR}" "${WP_DIR}" "${BIN_DIR}"

cp "${REPO_DIR}/deploy/systemd/iphone-hub-uxplay.service" "${UNIT_DIR}/iphone-hub-uxplay.service"
cp "${REPO_DIR}/deploy/systemd/iphone-hub-web.service" "${UNIT_DIR}/iphone-hub-web.service"
cp "${REPO_DIR}/deploy/pipewire/50-iphone-hub-audio.conf" "${PW_DIR}/50-iphone-hub-audio.conf"
cp "${REPO_DIR}/deploy/wireplumber/50-iphone-hub-bt.conf" "${WP_DIR}/50-iphone-hub-bt.conf"

# Global CLI symlink so `iphone-hub` works from any directory
ln -sf "${REPO_DIR}/.venv/bin/iphone-hub" "${BIN_DIR}/iphone-hub"

systemctl --user daemon-reload
# Reload PipeWire + WirePlumber so the two isolated BT HFP virtual sinks come online
systemctl --user restart pipewire wireplumber
sleep 1.5
systemctl --user enable --now iphone-hub-uxplay.service
systemctl --user enable --now iphone-hub-web.service
systemctl --user restart iphone-hub-web.service

echo "Installed and started:"
systemctl --user status iphone-hub-uxplay.service iphone-hub-web.service --no-pager -n 3 || true
