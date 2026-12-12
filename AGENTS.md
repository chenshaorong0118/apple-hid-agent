# AGENTS.md — `iphone-hub`

- **Purpose**: Zero-App unjailbroken iPhone/iPad hardware AI agent & Classic Bluetooth HFP voice-call hub running on Linux with a single ESP32-S3 (`iHIDCore-Hub`) over USB CDC + BLE HID, UxPlay AirPlay screen capture, RapidOCR UITree, OpenAI Decisions API (`gpt-6-luna` Cloud Jev), `gpt-6.2-sol` planner, and `gpt-realtime-2.1` live voice + `web_search`.
- **Core directories**:
  - `firmware/ihidcore_hub/ihidcore_hub.ino`: 4-in-1 ESP32-S3 BLE HID firmware (`0x0D` 5-finger touch + `0x0C` Home + `0x07` Keyboard + `0x10` Unicode, 429 B report map).
  - `src/iphone_hub/`: `screen.py` (UxPlay rolling `/dev/shm` frames), `uitree.py` (RapidOCR + OpenCV + 8-frame LRU), `decisions.py` (`LunaDecisionJev` via `POST /v1/decisions`), `brain.py` (`OpenAIBrain`), `loop.py` (`open APP`, `find`, `RepeatGuard`, `LoopGuard`, `ActionCache`), `hid.py`, `bt_audio.py` (BlueZ HFP-HF + PipeWire zero-echo isolator), `voice.py` (`gpt-realtime-2.1` session + farewell barrier), `voice_dsp.py` (PCM, DTMF, answer gate), `voice_prompts.py` (instructions, `web_search`, call config), `audio_pipewire.py` (`pw-cat` stream), `ports.py` (screen, HID and audio protocols), `controller.py` (HubController), `call_detection.py` (call timer, hangup button and dial goal), `web_ui.py` (Web Console), `server.py` (HTTP + REST API), `telemetry.py`.
  - CLI: `cli.py` (parser, dispatch, re-exports), `daemon_client.py` (HTTP client), `cmd_diagnostics.py`, `cmd_device.py`, `cmd_call.py`, `cmd_agent.py`.
  - `tests/test_core.py`: 33 offline unit tests (`uv run pytest -v`).
- **Common checks**:
  - `uv run pytest -v`
  - `uv run hub doctor`
  - `uv run hub status`
  - `systemctl --user status iphone-hub-uxplay`
- **Red lines**:
  - Never commit `.env`, API keys, `runs/`, or screenshots containing private chats, serial numbers, or Wi-Fi SSIDs.
  - Keep `LICENSE` as `AGPL-3.0-or-later` (aligned with `iHIDCore` and `audio-use-esp32`).
