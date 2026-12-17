# STATUS.md — `iphone-hub`

Last verified: 2026-12-11 (`v0.3.2`)

## Current State (v0.3.2 — Live-Verified Zero-App Screen + Classic BT HFP AI Phone Calling)
- **Linux Host (`~/iphone-hub`)**:
  - `16/16` pytest passing (`uv run pytest -v`).
  - Persistent `systemd --user` units (`Linger=yes`):
    - `iphone-hub-uxplay.service` (`scripts/uxplay-runner.sh` — auto-resets GStreamer `multifilesink` on AirPlay disconnect, rolling `/dev/shm/iphone-hub/frame_%06d.jpg`, ~13 MB RAM; `screen.py` sorts by `mtime` and rejects stale frames `>90s`).
    - `iphone-hub-web.service` (Web Console + REST API on `http://<WEB_HOST>:8765`, warm OCR, single serial owner).
  - **Classic Bluetooth HFP Full-Duplex Audio (`PipeWire 1.6.2 + WirePlumber`)**:
    - Isolated zero-echo virtual sinks (`iphone_hub_from_phone`, `iphone_hub_to_phone`) + WirePlumber routing + `bt_audio.py` auto-`trust` & `audio-gateway` activation + dynamic `pw-link` isolation.
  - **OpenAI Realtime Voice + Live Web Search (`voice.py`)**:
    - `gpt-realtime-2.1` (`24 kHz` PCM16, `semantic_vad` `eagerness="high"`, `gpt-4o-mini-transcribe`) + async `web_search` via OpenAI Responses API (`gpt-6-luna`) + DTMF (`press_dtmf`) + Whisper Nudge.
    - **0-second visual pickup** (`detect_call_timer_on_screen` `ui_timer:00:00`, `1.3 ms` cached) + **complete spoken farewell barrier** (`response.created` → `response.done` → SCO drain) + **3-stage verified auto-hangup** (`red_button` HSV centroid `[502, 837]` → OCR label → `(500, 840)` fallback).
- **Verified Live End-to-End Milestones (Sanitized JSONs in [benchmark traces](../benchmarks/2026-12-10/))**:
  - **iPad mini A17 Pro (iPadOS 27.3 Landscape)**: Notes multilingual + Emoji (`22.5 s`, 0 errors) & Settings → About via Cloud Jev `POST /v1/decisions` (`23.6 s`, `jev_decision` P50 `428.8 ms`, 0 errors).
  - **iPhone (`498×1080` Portrait, Zero iOS App, Classic BT HFP)**:
    - **`call-20261211-001156` (Shanghai Excavator Sales Role-Play to `TestContactB`)**: Zero-misclick auto-dial → **`ui_timer:00:00` instant pickup** → **3 consecutive live `web_search` lookups** (Shanghai rain/snow, Shanghai temp, Qingdao temp) spoken aloud naturally → **complete unclipped spoken farewell** → **100% automatic `red_button` `[502, 837]` hang-up (`HFP: False`)**.
- **Hardware (`ESP32-S3-PICO-1`)**: `ihidcore_hub.ino` (`429 B` Report Map, `fail=0`), bound via `/dev/serial/by-id/usb-Espressif_Systems_ESP32S3_DEV_<SERIAL>-if00`.

## Deployment Tip
- Install `deploy/udev/99-ihidcore-esp32.rules` (`sudo cp deploy/udev/99-ihidcore-esp32.rules /etc/udev/rules.d/ && sudo udevadm control --reload-rules && sudo udevadm trigger`) so `iphone-hub-web.service` gets immediate non-root `/dev/ttyACM*` access without rebooting.
- See `WORKLOG_2026-12-09.md` and `WORKLOG_2026-12-10.md` for detailed engineering logs and benchmarks.
