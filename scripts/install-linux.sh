#!/usr/bin/env bash
set -euo pipefail
shopt -u patsub_replacement 2>/dev/null || true

WITH_HFP=0
case "$#:${1:-}" in
  0:) ;;
  1:--with-hfp) WITH_HFP=1 ;;
  *) echo 'Usage: bash scripts/install-linux.sh [--with-hfp]' >&2; exit 2 ;;
esac

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd -P)"
UNIT_DIR="${HOME}/.config/systemd/user"
PW_DIR="${HOME}/.config/pipewire/pipewire.conf.d"
WP_DIR="${HOME}/.config/wireplumber/wireplumber.conf.d"
BIN_DIR="${HOME}/.local/bin"

if [[ ! -x "${REPO_DIR}/.venv/bin/iphone-hub" ]]; then
  echo "Error: ${REPO_DIR}/.venv/bin/iphone-hub not found. Run 'bash install.sh' or 'uv sync --locked' first." >&2
  exit 1
fi

chmod +x "${REPO_DIR}/scripts/uxplay-runner.sh"
mkdir -p "${UNIT_DIR}" "${BIN_DIR}"

REPO_DIR_SYSTEMD="${REPO_DIR//%/%%}"
render_unit() {
  local src="$1"
  local dst="$2"
  local content
  content="$(cat "$src")"
  printf '%s\n' "${content//@REPO_DIR@/${REPO_DIR_SYSTEMD}}" > "$dst"
}

render_unit "${REPO_DIR}/deploy/systemd/iphone-hub-uxplay.service" "${UNIT_DIR}/iphone-hub-uxplay.service"
render_unit "${REPO_DIR}/deploy/systemd/iphone-hub-web.service" "${UNIT_DIR}/iphone-hub-web.service"

# Global CLI symlink so `iphone-hub` works from any directory
ln -sf "${REPO_DIR}/.venv/bin/iphone-hub" "${BIN_DIR}/iphone-hub"

systemctl --user daemon-reload
if ((WITH_HFP)); then
  mkdir -p "${PW_DIR}" "${WP_DIR}"
  cp "${REPO_DIR}/deploy/pipewire/50-iphone-hub-audio.conf" "${PW_DIR}/50-iphone-hub-audio.conf"
  cp "${REPO_DIR}/deploy/wireplumber/50-iphone-hub-bt.conf" "${WP_DIR}/50-iphone-hub-bt.conf"
  systemctl --user restart pipewire wireplumber
  echo 'HFP services configured. Install the voice extra and set AUDIO_MODE=bluetooth in .env for manual calls.'
fi
systemctl --user enable iphone-hub-uxplay.service iphone-hub-web.service
systemctl --user restart iphone-hub-uxplay.service iphone-hub-web.service

if command -v loginctl >/dev/null 2>&1; then
  loginctl enable-linger "${USER:-$(id -un)}" 2>/dev/null || \
    echo "Note: run 'sudo loginctl enable-linger ${USER:-$(id -un)}' once so services start on boot without login."
fi

echo "Installed and started from ${REPO_DIR}:"
systemctl --user status iphone-hub-uxplay.service iphone-hub-web.service --no-pager -n 3 || true
