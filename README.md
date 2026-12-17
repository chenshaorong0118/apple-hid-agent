# apple-hid-agent

[简体中文](README.zh-CN.md) · [Hardware and serial protocol](docs/hardware-and-protocol.md) · [Security](SECURITY.md)

Control an iPhone or iPad from a browser or an AI client **without installing an app or jailbreaking the device**. AirPlay shows the screen. One ESP32-S3 sends native five-finger touch (`0x0D`) and Unicode text (`0x10`) over Bluetooth, leaving the clipboard alone. Calls use a separate, optional HFP connection to the host.

## Quick start in three steps

On Linux with Python 3.11+, UxPlay and GStreamer, install the lightweight MCP environment (includes uv setup if needed). **You can try manual control without an API key.**

~~~sh
curl -fsSL https://raw.githubusercontent.com/chenshaorong0118/apple-hid-agent/main/install.sh | bash
cd ~/apple-hid-agent
~~~

From an existing checkout, run `bash install.sh`. Add `--with-ocr` for local OCR.

### 1. Connect the board and mirror the screen

1. Connect the ESP32-S3 over USB. For the reference board, download the merged image from [GitHub Releases](https://github.com/chenshaorong0118/apple-hid-agent/releases) and run `esptool.py write_flash 0x0 ihidcore-hub-esp32s3-merged.bin`. See [board settings and Arduino IDE instructions](docs/hardware-and-protocol.md).
2. On the phone or tablet, enable **Settings → Accessibility → Zoom** at **1×**. Pair **iHIDCore-Hub** in Bluetooth settings.
3. On the same network, run `bash scripts/uxplay-runner.sh` on the host. Leave it running and select **iPhoneHub** under **Control Center → Screen Mirroring**.

### 2. Try the remote control

In a second terminal at the repository root, start the server. The installer copies [.env.example](.env.example) only if `.env` is missing.

```sh
uv run --no-sync hub serve
```

Open [the console](http://127.0.0.1:8765/) on the host. Use **Quick Setup** to set API keys and the backend without editing `.env`. Changes apply to the next agent run. Restart the hub after changing `SERIAL_PORT`. Check that the picture follows the phone, then tap Settings in the preview and verify it opens on the device. If only the picture works, check the board pairing and [serial permissions](docs/hardware-and-protocol.md). Run just one server per board.

### 3. Choose an optional integration

- **Gemini Live (recommended)**. Set `VISION_BACKEND=live` and `GEMINI_API_KEY` in Quick Setup. Try `uv run --no-sync hub run "Open Settings"` in another terminal. [Live setup and screen privacy](docs/gemini-live.md).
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
| **Settings → General → About (Gemini 4 Live MEDIUM, 5× consecutive)** | iPhone (Portrait, no local OCR, masked KVM) | 5/5 passed · target page P50 **`6.71 s`** (min `6.10 s`) · verified P50 **`7.94 s`** (min `7.00 s`) | **5/5 `done` · 0 retries** |
| [Notes Multilingual + Emoji](docs/benchmarks/2026-12-10/run-20261210-001443-ipad-notes.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **22.5 s** · Peak RSS 428.5 MB | `done` · 0 errors |
| [Settings → About (Cloud Jev)](docs/benchmarks/2026-12-10/run-20261210-002525-ipad-jev-about.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **23.6 s** · Jev P50 **`428.8 ms`** (min `315.6 ms`, `0` out tokens) | `done` · 0 errors |
| [WeChat Auto-Dial (from WeChat)](docs/benchmarks/2026-12-10/run-20261210-231148-wechat-dial-23s.json) | iPhone (Portrait) | 7 rounds · **23.7 s** · Jev P50 **`390.4 ms`** | `done` · 0 errors |
| [Full Hands-Free AI Sales Call + 3× Live `web_search`](docs/benchmarks/2026-12-10/call-20261211-001156-excavator-sales-3x-search.json) | iPhone (Classic Bluetooth HFP) | 3 `web_search` calls · automatic hang-up | `ai_completed` |

**Demo videos:**
- **Gemini Live real-time iPhone control (1× real speed — one-prompt London weather & rain-window check):** [Watch / Download (6.6 MB)](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4)
- **Give AI Hands v2.1 (dual-device 5-finger touch + live call multilingual Unicode):** [720p HD (9.7 MB)](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-720p.mp4) · [Web edition (8.6 MB)](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4)

[Demo image](assets/ipad-notes-demo.jpg) · [JSON traces](docs/benchmarks/2026-12-10/) · [Dec 9 log](docs/archive/WORKLOG_2026-12-09.md) · [Dec 10 log](docs/archive/WORKLOG_2026-12-10.md) · [Archived status](docs/archive/STATUS.md)

## Underlying Open-Source Protocol Stack & Ecosystem

Built on self-developed, open-source Apple BLE HID protocol research and companion audio runtimes (zero WDA/XCTest wrapping):

| Project | Role |
| :--- | :--- |
| [`ios-ble-hid-unicode`](https://github.com/chenshaorong0118/ios-ble-hid-unicode) | Native iOS UTF-16LE Unicode & Emoji input over BLE HID `0x10` (no App / no clipboard / [DOI `10.5281/zenodo.25009719`](https://doi.org/10.5281/zenodo.25009719)) |
| [`ios-ble-hid-multitouch`](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) | Native 5-finger BLE HID `0x0D` absolute multi-touch digitizer & 4-orientation mapping |
| [`ios-ble-hid-telephony`](https://github.com/chenshaorong0118/ios-ble-hid-telephony) | BLE HID Telephony (`0x0B`) & Consumer (`0x0C`) system-control probe & iOS compatibility matrix |
| [`ios-ble-ancs`](https://github.com/chenshaorong0118/ios-ble-ancs) | Zero-dependency NimBLE 2.x ANCS notification/call client coexisting with HID `0x10` |
| [`ios-ble-hid-bci`](https://github.com/chenshaorong0118/ios-ble-hid-bci) | Bidirectional Apple BCI HID Usage Page `0x60` research on ESP32-S3 |
| [`audio-use`](https://github.com/chenshaorong0118/audio-use) & [`audio-use-esp32`](https://github.com/audio-use/audio-use-esp32) | Cross-platform AI voice runtime, native desktop audio capture & standalone USB-C UAC headset firmware |
| [`voicebridge`](https://github.com/chenshaorong0118/voicebridge) | Zero-API-key 48 kHz native macOS desktop voice bridge |

[Unicode research](https://doi.org/10.5281/zenodo.25009719) · [AGPL-3.0-or-later](LICENSE) · Contact @chenshaorong0118 for separate commercial licensing.

Community: Thanks to the [LINUX DO](https://linux.do/) community for open-source discussion and support.
