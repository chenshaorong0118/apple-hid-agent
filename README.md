# apple-hid-agent

[简体中文](README.zh-CN.md) · [Hardware and serial protocol](docs/hardware-and-protocol.md) · [Security](SECURITY.md)

Control an iPhone or iPad from a browser or an AI client **without installing an app or jailbreaking the device**. AirPlay shows the screen. One ESP32-S3 sends native five-finger touch (`0x0D`) and Unicode text (`0x10`) over Bluetooth, leaving the clipboard alone. Calls use a separate, optional HFP connection to the host.

## Quick start in three steps

Use a Linux host with Python 3.11+, uv, UxPlay and GStreamer. Run the commands from the repository root. **You can try manual control without an API key.**

### 1. Connect the board and mirror the screen

1. [Flash the ESP32-S3](docs/hardware-and-protocol.md) and connect its USB data port to the host.
2. On the phone or tablet, enable **Settings → Accessibility → Zoom** at **1×**. Pair **iHIDCore-Hub** in Bluetooth settings.
3. On the same network, run `bash scripts/uxplay-runner.sh` on the host. Leave it running and select **iPhoneHub** under **Control Center → Screen Mirroring**.

### 2. Try the remote control

In a second terminal, copy [.env.example](.env.example) to `.env` if you need to set `SERIAL_PORT`. Keep existing settings if you already have a file.

```sh
uv sync --extra mcp
uv run --no-sync hub serve
```

Open [the console](http://127.0.0.1:8765/) on the host. Check that the picture follows the phone, then tap Settings in the preview and verify it opens on the device. If only the picture works, check the board pairing and [serial permissions](docs/hardware-and-protocol.md). Run just one server per board.

### 3. Choose an optional integration

- **Gemini Live (recommended)**. Set `VISION_BACKEND=live` and `GEMINI_API_KEY` in `.env`. Restart the server after configuration changes. Try `uv run --no-sync hub run "Open Settings"` in another terminal. [Live setup and screen privacy](docs/gemini-live.md).
- **OpenAI + local OCR (unchanged default)**. Keep `VISION_BACKEND=openai_ocr`, set `OPENAI_API_KEY` and run `uv sync --extra mcp --extra ocr` (or `uv sync --extra all`) before starting the server.
- **Claude Code or Codex**. Configure the client to launch `uv run --no-sync hub mcp --transport stdio` from this checkout alongside the server. [MCP setup and access controls](docs/mcp-kvm.md).
- **Voice calls**. Pair the Linux host separately for Classic Bluetooth HFP. [Set up audio and OpenAI Realtime](docs/hardware-and-protocol.md) before calling with consent.

## Hardware compatibility

| Component | Reference setup | Scope |
| --- | --- | --- |
| Target | iPhone or iPad | See the recorded runs below. Mac end-to-end operation remains unverified here. |
| Host | Linux, Python 3.11+, USB | Windows offline tests do not establish support for the Linux services. |
| Input | ESP32-S3 with USB CDC and BLE HID | Other boards require porting and validation. |
| Video | UxPlay and GStreamer | CPU decoding works without a dedicated GPU. |
| Calls | Classic Bluetooth, BlueZ, PipeWire and WirePlumber | Optional for screen control. |

## Recorded device runs

Each row describes one archived run. Synthetic tests do not establish real-device performance or a success rate.

| Benchmark / Trace | Device | Key Metrics | Outcome |
| :--- | :--- | :--- | :--- |
| [Notes Multilingual + Emoji](docs/benchmarks/2026-12-10/run-20261210-001443-ipad-notes.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **22.5 s** · Peak RSS 428.5 MB | `done` · 0 errors |
| [Settings → About (Cloud Jev)](docs/benchmarks/2026-12-10/run-20261210-002525-ipad-jev-about.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **23.6 s** · Jev P50 **`428.8 ms`** (min `315.6 ms`, `0` out tokens) | `done` · 0 errors |
| [WeChat Auto-Dial (from WeChat)](docs/benchmarks/2026-12-10/run-20261210-231148-wechat-dial-23s.json) | iPhone (Portrait) | 7 rounds · **23.7 s** · Jev P50 **`390.4 ms`** | `done` · 0 errors |
| [Full Hands-Free AI Sales Call + 3× Live `web_search`](docs/benchmarks/2026-12-10/call-20261211-001156-excavator-sales-3x-search.json) | iPhone (Classic Bluetooth HFP) | 3 `web_search` calls · automatic hang-up | `ai_completed` |

[Demo image](assets/ipad-notes-demo.jpg) · [JSON traces](docs/benchmarks/2026-12-10/) · [Dec 9 log](docs/archive/WORKLOG_2026-12-09.md) · [Dec 10 log](docs/archive/WORKLOG_2026-12-10.md) · [Archived status](docs/archive/STATUS.md)

[Unicode research](https://doi.org/10.5281/zenodo.25009719) · [AGPL-3.0-or-later](LICENSE) · Contact @chenshaorong0118 for separate commercial licensing.

Community: Thanks to the [LINUX DO](https://linux.do/) community for open-source discussion and support.
