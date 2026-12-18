#!/usr/bin/env bash
# Auto-resetting UxPlay runner: cleans stale RAM frames on start and exits cleanly on
# AirPlay disconnect so systemd restarts a fresh GStreamer multifilesink pipeline.
set -euo pipefail

umask 077
SHM_DIR="${IPHONE_HUB_SHM_DIR:-/dev/shm/iphone-hub-$(id -u)}"
AIRPLAY_NAME="${AIRPLAY_NAME:-iPhoneHub}"
UXPLAY_BIN="${UXPLAY_BIN:-$(command -v uxplay || true)}"
if ! command -v "$UXPLAY_BIN" >/dev/null 2>&1; then
  echo "UxPlay not found. Install uxplay or set UXPLAY_BIN to its executable path." >&2
  exit 127
fi
runner=()
if stdbuf_bin=$(command -v stdbuf); then
  runner=("$stdbuf_bin" -oL -eL)
fi

mkdir -p "${SHM_DIR}"
[[ -O "$SHM_DIR" && ! -L "$SHM_DIR" ]] || exit 1
chmod 700 "$SHM_DIR"
exec 9<"$SHM_DIR"
flock -n 9 || exit 1
rm -f "${SHM_DIR}"/frame_*.jpg

"${runner[@]}" "$UXPLAY_BIN" \
  -n "${AIRPLAY_NAME}" -nh -nohold -avdec -vsync no \
  -vs "videoconvert ! jpegenc quality=85 ! multifilesink location=${SHM_DIR}/frame_%06d.jpg max-files=3" \
  -as 0 2>&1 | while IFS= read -r line; do
    echo "$line"
    if [[ "$line" == *"raop_rtp_mirror->running is no longer true"* ]] || [[ "$line" == *"Connection closed on socket"* ]]; then
      sleep 0.4
      pkill -P $$ -x uxplay 2>/dev/null || true
      rm -f "${SHM_DIR}"/frame_*.jpg
      exit 0
    fi
  done
