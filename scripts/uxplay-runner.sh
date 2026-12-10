#!/usr/bin/env bash
# Auto-resetting UxPlay runner: cleans stale RAM frames on start and exits cleanly on
# AirPlay disconnect so systemd restarts a fresh GStreamer multifilesink pipeline.
set -euo pipefail

SHM_DIR="/dev/shm/iphone-hub"
AIRPLAY_NAME="${AIRPLAY_NAME:-iPhoneHub}"
mkdir -p "${SHM_DIR}"
rm -f "${SHM_DIR}"/frame_*.jpg

/usr/bin/stdbuf -oL -eL /usr/bin/uxplay \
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
