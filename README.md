<h1 align="center">apple-hid-agent</h1>

<p align="center">
  Zero-app hardware AI agent for unjailbroken iPhone &amp; iPad · AirPlay + Gemini Live + MCP / Web KVM<br>
  One ESP32-S3 · <code>0x0D</code> 5-finger touch · <code>0x10</code> native UTF-16LE Unicode · optional Classic BT HFP calls
</p>

<p align="center">
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml/badge.svg" alt="ESP32-S3 Firmware CI"></a>
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases"><img src="https://img.shields.io/github/v/release/chenshaorong0118/apple-hid-agent?label=Release" alt="Latest Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL%20v3-blue.svg" alt="AGPL-3.0-or-later"></a>
  <a href="https://doi.org/10.5281/zenodo.25009719"><img src="https://img.shields.io/badge/Zenodo-10.5281%2Fzenodo.25009719-0f6ab4.svg" alt="Zenodo DOI 10.5281/zenodo.25009719"></a>
  <a href="README.zh-CN.md"><img src="https://img.shields.io/badge/%E7%AE%80%E4%BD%93%E4%B8%AD%E6%96%87-455a64.svg" alt="简体中文"></a>
</p>

<p align="center"><a href="#comparison">Comparison</a> · <a href="#how-it-works">How It Works</a> · <a href="#minimal-hardware">Minimal Hardware</a> · <a href="#quick-start">Quick Start</a> · <a href="#benchmarks">Benchmarks</a> · <a href="#ecosystem">Ecosystem</a> · <a href="docs/hardware-and-protocol.md">Protocol</a> · <a href="SECURITY.md">Security</a></p>

## Real-Device Demos

<p align="center"><a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4"><img src="assets/demo-live-cover.jpg" width="620" alt="Play the Gemini Live iPhone weather demo"></a></p>

- **[Gemini Live · 6.6 MB](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4)** · One prompt checks London weather and finds the rain window. Uncut at 1× speed, with no local OCR, Developer Mode or automation banner.
- **[Feature Hardware Demo · 8.6 MB](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4)** · Dual-device native 5-finger touch (`0x0D`), Classic BT HFP live calling, and concurrent multilingual / Emoji Unicode (`0x10`) input without clipboard mutation.

<p align="center"><a href="assets/ipad-notes-demo.jpg"><img src="assets/ipad-notes-demo.jpg" width="480" alt="Multilingual text and emoji in iPad Notes"></a><br><sub>iPad mini A17 Pro (landscape): 5 rounds · 22.5 s · native UTF-16LE CJK + Emoji with zero clipboard mutation</sub></p>

<a id="comparison"></a>

## Why `apple-hid-agent`? Architecture Comparison

Typical setups vary by tool and OS version. Each column describes what the control path provides.

| Dimension | Software channels (XCTest / WDA / CoreDevice) | Mouse hardware (single pointer + clipboard / Shortcuts) | **apple-hid-agent** |
| :--- | :--- | :--- | :--- |
| **Device setup** | Developer pairing, often Developer Mode and a signed test runner | Pair a pointer and configure accessibility or shortcuts | **No app, jailbreak or Developer Mode** |
| **Screen** | Test sessions may show an automation banner or dim the screen | Pointer may be visible; wake depends on the setup | **No `Automation Running` banner or dimming**; Home can wake a locked device |
| **Touch** | Framework gestures depend on the driver | One pointer, often with relative movement | **In-house `0x0D` 5-finger digitizer** with four-orientation sync and absolute coordinates (no cursor travel) |
| **CJK & emoji** | Text injection depends on the driver and focused field | Paste mutates the clipboard or requires a shortcut | **In-house [`0x10` UTF-16LE](https://doi.org/10.5281/zenodo.25009719)** bypasses active IME, zero clipboard mutation |
| **Calls** | UI automation needs a separate audio path | Pointer control carries no call audio | **Optional Classic BT HFP-HF** + isolated PipeWire sinks ($0 extra sound card) |
| **Vision** | Screenshots or UI snapshots via the driver | Requires a separate capture source | **Local frame-settle checks and probes on variable frame rate (VFR) input**, MAD ≥ 12 guard, Gemini Live or MCP on demand |

<a id="how-it-works"></a>

## How It Works

```mermaid
flowchart TD
  D["iPhone / iPad"]
  subgraph Eye["Eye · local VFR video"]
    U["UxPlay · CPU decode"] --> S["Frame diff / settle / condition probes"]
    S --> G["KVM / MCP · mutation guard (MAD ≥ 12)"]
  end
  subgraph Brain["Brain · on demand"]
    L["Gemini Live · MEDIA_RESOLUTION_MEDIUM<br/>Drain before capture / ordered latest frame"]
    F["Flash Grid / OpenAI + OCR (default)"]
    M["MCP (Claude Code / Codex) / Web KVM"]
  end
  subgraph Hand["Hand · 429 B 4-in-1 BLE HID"]
    A["Serial v2 · tagged ACK"] --> E["ESP32-S3"] --> H["0x0D 5-finger touch / 0x10 Unicode<br/>0x07 Keyboard / 0x0C Home"]
  end
  subgraph Voice["Voice · optional"]
    B["Classic BT HFP-HF"] <--> P["PipeWire · isolated sinks"] <--> R["OpenAI Realtime + web_search"]
  end
  D -->|AirPlay| U
  S --> L
  S --> F
  G <--> M
  L --> A
  F --> A
  M --> A
  H -->|BLE| D
  D <--> B
```

- **Two rates.** Local frames detect settling and screen conditions. Live drains pending messages before capture and binds each turn to the latest JPEG in order. Web KVM and MCP recheck the frame before acting. A mean absolute difference (MAD) ≥ 12 blocks the action. Small changes can slip through.
- **One GATT report map.** The 429 B descriptor carries absolute contacts and UTF-16LE code units directly, so text needs neither paste nor IME keystrokes. The digitizer supports five contacts. MCP currently exposes two-finger pinch only for multitouch.
- **Separate audio.** The host acts as the phone’s hands-free headset. PipeWire isolates uplink and downlink from desktop audio. A compatible Bluetooth host needs no extra audio hardware.

<a id="minimal-hardware"></a>

## Minimal Hardware & Platform Support

| Layer | Minimal requirement | Verified reference stack | Portable alternatives (require validation) |
| --- | --- | --- | --- |
| Host / compute | Python 3.11+, USB, ≥ 1 GB RAM and 2–4 CPU cores as a sizing guide, **no GPU** | Linux · 428.5 MB peak RSS with OCR in the Notes run, lighter without OCR | macOS or Windows with replacements for Linux services |
| HID actuator | BLE 4.2 / 5.0+ peripheral MCU, serial link and **429 B** GATT HID report map | ~$4 ESP32-S3 · USB CDC, 0 PSRAM, fits in 4 MB flash | ESP32-C3/C6 or nRF52840 with a firmware port |
| Screen input (eye) | Local JPEG/RGB frames | UxPlay + GStreamer · `-avdec -vsync no` · CPU only, no VA-API | Other AirPlay receivers or HDMI/USB capture cards with a frame adapter |
| Voice audio (optional) | Host Classic Bluetooth with HFP-HF, $0 extra hardware | Linux · BlueZ + PipeWire + WirePlumber | Equivalent duplex HFP routing, or omit for screen control |

**Low-cost BOM & verification scope**

- **Estimated BOM** · Reuse a PC or laptop and add a ~$4 ESP32-S3, or budget ~$20–35 total for a Linux SBC and ESP32-S3.
- **Verified** · [iPhone and iPad runs](#benchmarks) used Linux + ESP32-S3. A Mac target and Windows or macOS hosts remain unverified end to end. Windows offline tests do not establish support for Linux services.

<a id="quick-start"></a>

## Quick Start in 3 Steps

On Linux with Python 3.11+, UxPlay and GStreamer, install the lightweight MCP environment (includes uv setup if needed). **Manual Web KVM and the MCP device interface need no model API keys.**

```sh
curl -fsSL https://raw.githubusercontent.com/chenshaorong0118/apple-hid-agent/main/install.sh | bash
cd ~/apple-hid-agent
```

From an existing checkout, run `bash install.sh`. Add `--with-ocr` for local OCR.

### 1. Connect the board and mirror the screen

Match the host software and firmware before flashing.

- **Stable release** — For example, check out `v0.3.3` with `git switch --detach v0.3.3`, follow that tag’s installation instructions, and download the merged binary and `SHA256SUMS.txt` from the [v0.3.3 release](https://github.com/chenshaorong0118/apple-hid-agent/releases/tag/v0.3.3).
- **Tracking `main`** — The installer above follows `main`, which includes newer firmware changes such as ease-out scrolling. Run `git rev-parse HEAD` and download the `ihidcore-hub-esp32s3-firmware` artifact from the [Firmware workflow](https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml) job `build-esp32s3` for that SHA, or [compile from that same commit](docs/hardware-and-protocol.md).

Connect the reference 4 MB ESP32-S3 over USB. Stop the hub and close serial monitors. For a downloaded build, run these commands in the directory containing the binary and checksum file.

```sh
sha256sum -c SHA256SUMS.txt &&
esptool.py write_flash 0x0 ihidcore-hub-esp32s3-merged.bin
```

1. On the phone or tablet, enable **Settings → Accessibility → Zoom** at **1×**. Pair **iHIDCore-Hub** in Bluetooth settings.
2. On the same network, run `bash scripts/uxplay-runner.sh` on the host. Leave it running and select **iPhoneHub** under **Control Center → Screen Mirroring**.

### 2. Try the remote control

In a second terminal at the repository root, start the server. The installer copies [.env.example](.env.example) only if `.env` is missing.

```sh
uv run --no-sync hub serve
```

Open [the console](http://127.0.0.1:8765/) on the host. Use loopback-only **Quick Setup** to set API keys and the backend without editing `.env`. Changes apply to the next agent run. Restart the hub after changing `SERIAL_PORT`. Check that the picture follows the phone, then tap Settings in the preview and verify it opens on the device. If only the picture works, check the board pairing and [serial permissions](docs/hardware-and-protocol.md). Run just one server per board.

### 3. Choose an optional integration

- **Gemini Live (recommended)**. Set `VISION_BACKEND=live` and `GEMINI_API_KEY` in Quick Setup. Try `uv run --no-sync hub run "Open Settings"` in another terminal. [Live setup and screen privacy](docs/gemini-live.md).
- `openai_grid` requires a model that accepts images and supports function calling with `tool_choice`. Call `auto-dial` currently uses local OCR even with a grid or Live backend.
- **OpenAI + local OCR (unchanged default)**. Keep `VISION_BACKEND=openai_ocr`, set `OPENAI_API_KEY` and run `uv sync --extra mcp --extra ocr` (or `uv sync --extra all`) before starting the server.
- **Claude Code / Codex MCP**. Configure the client to launch `uv run --no-sync hub mcp --transport stdio` from this checkout alongside the server. [MCP setup and access controls](docs/mcp-kvm.md).
- **Classic BT HFP calls**. Pair the Linux host separately for Classic Bluetooth HFP. [Set up audio and OpenAI Realtime](docs/hardware-and-protocol.md) before calling with consent.

<details>
<summary>CLI &amp; MCP Quick Reference</summary>

Run separately from the checkout with the server running. The last two commands are for HFP setup and a consented, manually connected call.

```sh
uv run --no-sync hub status
uv run --no-sync hub run "Open Settings"
uv run --no-sync hub mcp --transport stdio
uv run --no-sync hub bt pair
uv run --no-sync hub call --channel manual --audio bluetooth --brief "Introduce yourself as an AI and check audio quality."
```

For clients using `mcpServers`, replace the absolute checkout path below. The client launches stdio itself.

```json
{
  "mcpServers": {
    "iphone-hub": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/apple-hid-agent", "run", "--no-sync", "hub", "mcp", "--transport", "stdio"]
    }
  }
}
```

</details>

<a id="benchmarks"></a>

## Recorded Real-Device Benchmarks

Each row describes one archived run. Synthetic tests do not establish real-device performance or a success rate.

| Benchmark / Trace | Device | Key Metrics | Outcome |
| :--- | :--- | :--- | :--- |
| **Settings → General → About (Gemini 4 Live MEDIUM, 5× consecutive)** | iPhone (Portrait, no local OCR, masked KVM) | 5/5 passed · target page P50 **`6.71 s`** (min `6.10 s`) · verified P50 **`7.94 s`** (min `7.00 s`) | **5/5 `done` · 0 retries** |
| [Notes Multilingual + Emoji](docs/benchmarks/2026-12-10/run-20261210-001443-ipad-notes.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **22.5 s** · Peak RSS 428.5 MB | `done` · 0 errors |
| [Settings → About (Cloud Jev)](docs/benchmarks/2026-12-10/run-20261210-002525-ipad-jev-about.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **23.6 s** · Jev P50 **`428.8 ms`** (min `315.6 ms`, `0` out tokens) | `done` · 0 errors |
| [WeChat Auto-Dial (from WeChat)](docs/benchmarks/2026-12-10/run-20261210-231148-wechat-dial-23s.json) | iPhone (Portrait) | 7 rounds · **23.7 s** · Jev P50 **`390.4 ms`** | `done` · 0 errors |
| [Full Hands-Free AI Sales Call + 3× Live `web_search`](docs/benchmarks/2026-12-10/call-20261211-001156-excavator-sales-3x-search.json) | iPhone (Classic Bluetooth HFP) | 3 `web_search` calls · automatic hang-up | `ai_completed` |

[JSON traces](docs/benchmarks/2026-12-10/) · [Dec 9 log](docs/archive/WORKLOG_2026-12-09.md) · [Dec 10 log](docs/archive/WORKLOG_2026-12-10.md) · [Archived status](docs/archive/STATUS.md)

<a id="ecosystem"></a>

## Underlying Open-Source Protocol Stack & Ecosystem

The hub uses these open-source Apple BLE HID implementations and companion audio projects.

| Project | Role |
| :--- | :--- |
| [`ios-ble-hid-unicode`](https://github.com/chenshaorong0118/ios-ble-hid-unicode) | Native iOS UTF-16LE Unicode & Emoji input over BLE HID `0x10` (no App / no clipboard / [DOI `10.5281/zenodo.25009719`](https://doi.org/10.5281/zenodo.25009719)) |
| [`ios-ble-hid-multitouch`](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) | Native 5-finger BLE HID `0x0D` absolute multi-touch digitizer & 4-orientation mapping |
| [`ios-ble-hid-telephony`](https://github.com/chenshaorong0118/ios-ble-hid-telephony) | BLE HID Telephony (`0x0B`) & Consumer (`0x0C`) system-control probe & iOS compatibility matrix |
| [`ios-ble-ancs`](https://github.com/chenshaorong0118/ios-ble-ancs) | Zero-dependency NimBLE 2.x ANCS notification/call client coexisting with HID `0x10` |
| [`ios-ble-hid-bci`](https://github.com/chenshaorong0118/ios-ble-hid-bci) | Bidirectional Apple BCI HID Usage Page `0x60` research on ESP32-S3 |
| [`audio-use`](https://github.com/chenshaorong0118/audio-use) & [`audio-use-esp32`](https://github.com/audio-use/audio-use-esp32) | Cross-platform AI voice runtime, native desktop audio capture & standalone USB-C UAC headset firmware |
| [`voicebridge`](https://github.com/chenshaorong0118/voicebridge) | Zero-API-key 48 kHz native macOS desktop voice bridge |

## License & Citation

[Unicode research](https://doi.org/10.5281/zenodo.25009719) · [AGPL-3.0-or-later](LICENSE) · Contact @chenshaorong0118 for separate commercial licensing.

Thanks to the [LINUX DO](https://linux.do/) community for open-source discussion and support.
