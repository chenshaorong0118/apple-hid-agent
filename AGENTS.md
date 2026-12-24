# AGENTS.md — `iphone-hub`

- **Purpose**: Zero-App unjailbroken iPhone/iPad hardware AI agent & Classic Bluetooth HFP voice-call hub running on Linux with a single ESP32-S3 (`iHIDCore-Hub`) over USB CDC + BLE HID, UxPlay AirPlay screen capture, optional screenshot/Live visual agents and optional manual HFP voice.
- **Core directories**:
  - `firmware/ihidcore_hub/ihidcore_hub.ino`: 4-in-1 ESP32-S3 BLE HID firmware (`0x0D` 5-finger touch + `0x0C` Home + `0x07` Keyboard + `0x10` Unicode, 429 B report map).
  - `src/iphone_hub/`: screen and frame tickets, single serial owner, local HTTP KVM, optional MCP proxy, screenshot/Live vision, and optional HFP. See [architecture](docs/architecture.md) for the module map. No local OCR tree, Decisions client, action cache or built-in dialer.
  - CLI: `cli.py` (parser, lazy dispatch), `daemon_client.py` (HTTP client), `cmd_diagnostics.py`, `cmd_device.py`, `cmd_call.py`, `cmd_agent.py`.
  - Offline device and transport tests in `tests/` use synthetic inputs; install `uv sync --locked --extra dev --extra all` before the full suite.
- **Common checks**:
  - `uv run pytest -v`
  - `uv run hub doctor`
  - `uv run hub status`
  - `systemctl --user status iphone-hub-uxplay`
- **Red lines**:
  - Never commit `.env`, API keys, `runs/`, or screenshots containing private chats, serial numbers, or Wi-Fi SSIDs.
  - Keep `LICENSE` as `GPL-3.0-or-later` (aligned with `iHIDCore`).
