<h1 align="center">apple-hid-agent</h1>

<p align="center">
  <strong>Give any AI real hands on a stock iPhone &amp; iPad — zero iOS app, zero jailbreak, zero AssistiveTouch.</strong><br>
  AirPlay Eyes · <code>0x0D</code> 5-Finger Absolute Touch · <code>0x10</code> Native UTF-16LE Unicode · Live HFP Calls · MCP &amp; Web KVM
</p>

<p align="center">
  <a href="https://chenshaorong0118.github.io/apple-hid-agent/"><img src="https://img.shields.io/badge/⚡_1--Click_Web_Flasher-ESP32--S3-0ea5e9?style=for-the-badge" alt="1-Click ESP32-S3 Web Flasher"></a>
  <a href="#quick-start"><img src="https://img.shields.io/badge/Quick_Start-3_Steps-10b981?style=for-the-badge" alt="Quick Start"></a>
  <a href="README.zh-CN.md"><img src="https://img.shields.io/badge/简体中文-README-455a64?style=for-the-badge" alt="简体中文"></a>
</p>

<p align="center">
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml/badge.svg" alt="ESP32-S3 Firmware CI"></a>
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases"><img src="https://img.shields.io/github/v/release/chenshaorong0118/apple-hid-agent?label=Release" alt="Latest Release"></a>
  <a href="https://doi.org/10.5281/zenodo.25009719"><img src="https://img.shields.io/badge/Zenodo-10.5281%2Fzenodo.25009719-0f6ab4.svg" alt="Zenodo DOI 10.5281/zenodo.25009719"></a>
</p>

<p align="center"><a href="#demos">Demos</a> · <a href="#comparison">Comparison</a> · <a href="#how-it-works">How It Works</a> · <a href="#minimal-hardware">Minimal Hardware</a> · <a href="#quick-start">Quick Start</a> · <a href="#benchmarks">Benchmarks</a> · <a href="#ecosystem">Ecosystem</a> · <a href="docs/hardware-and-protocol.md">Protocol</a> · <a href="SECURITY.md">Security</a></p>

<a id="demos"></a>

## Watch It Work

<table>
  <tr>
    <td width="33%" align="center" valign="top">
      <a href="https://chenshaorong0118.github.io/apple-hid-agent/"><img src="assets/demo-concept-box.gif" width="100%" alt="Concept animation: standalone hardware bridge + zero-clipboard Unicode"></a>
      <br><strong>Zero App · Zero AssistiveTouch</strong><br>
      <sub><em>Concept animation</em> · Works with a <strong>$4 ESP32-S3</strong> (1-click browser flash) or a standalone Linux SBC/TV box</sub>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4"><img src="assets/demo-live-weather.gif" width="100%" alt="Real iPhone 1x speed Gemini Live weather task"></a>
      <br><strong>Real iPhone (1×) · Gemini Live</strong><br>
      <sub>Uncut real hardware footage · Checks London rain window with zero local OCR · <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4">Full 6.6 MB MP4</a></sub>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4"><img src="assets/demo-multitouch-call.gif" width="100%" alt="Real iPhone and iPad 5-finger piano duet and live phone call Unicode typing"></a>
      <br><strong>Real Hardware (1×) · 5-Finger + Call</strong><br>
      <sub>Dual-device <code>0x0D</code> piano duet + HFP live call typing 6 languages via <code>0x10</code> · <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4">Full 8.6 MB MP4</a></sub>
    </td>
  </tr>
</table>

<p align="center"><a href="assets/ipad-notes-demo.jpg"><img src="assets/ipad-notes-demo.jpg" width="480" alt="Multilingual text and emoji in iPad Notes"></a><br><sub>Real iPad mini A17 Pro (landscape): 5 rounds · 22.5 s · native UTF-16LE CJK + Emoji with zero clipboard mutation</sub></p>

<a id="comparison"></a>

## Why `apple-hid-agent`? Architecture Comparison

Most iPhone AI agents either require **Mac + Xcode + Developer Mode** (with an intrusive `Automation Running` banner) or emulate a **single relative mouse cursor** through AssistiveTouch and clipboard hacks. `apple-hid-agent` implements native Apple BLE HID protocols directly.

| Dimension | Software channels (XCTest / WDA / CoreDevice) | Mouse hardware (single pointer + clipboard / Shortcuts) | **apple-hid-agent** |
| :--- | :--- | :--- | :--- |
| **Device setup** | Developer pairing, often Developer Mode and a signed test runner | Pair a pointer and configure AssistiveTouch or shortcuts | **No iOS app, jailbreak, AssistiveTouch dot, or Developer Mode** |
| **Screen** | Test sessions may show an automation banner or dim the screen | Floating cursor stays visible; wake depends on the setup | **Clean native screen**; Consumer Home wakes a locked device |
| **Touch** | Framework gestures depend on the driver | Single pointer with relative cursor travel | **In-house `0x0D` 5-finger absolute digitizer** with 4-orientation sync (zero cursor travel) |
| **CJK & emoji** | Text injection depends on the driver and focused field | Paste mutates the clipboard or needs a Shortcut | **In-house [`0x10` UTF-16LE](https://doi.org/10.5281/zenodo.25009719)** bypasses active IME, zero clipboard mutation |
| **Calls** | UI automation needs a separate audio path | Pointer control carries no call audio | **Optional Classic BT HFP-HF** + isolated PipeWire sinks ($0 extra sound card) |
| **AI & Control** | Tightly coupled to one app or vendor | Often requires a companion mobile app | **Standard 17-tool MCP Server** (Claude Code / Codex / OpenClaw) + **Frame-bound Web KVM** + **Gemini Live / OpenAI / Ollama** |

<a id="how-it-works"></a>

## How It Works

```mermaid
flowchart TD
  D["iPhone / iPad"]
  subgraph Eye["Eye · local VFR video"]
    U["UxPlay · CPU decode"] --> S["Frame diff / settle / static re-verify"]
    S --> G["KVM / MCP · mutation guard (MAD ≥ 12)"]
  end
  subgraph Brain["Brain · plug any AI"]
    L["Gemini Live · MEDIA_RESOLUTION_MEDIUM<br/>Drain before capture / ordered latest frame"]
    F["Flash Grid / OpenAI Grid (Ollama/vLLM) / OCR"]
    M["MCP (Claude Code / Codex / OpenClaw) / Web KVM"]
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

- **Two rates + strict guards.** Local frames detect settling, dynamic backgrounds (`ambient_motion`), and post-static pixel re-verification. Web KVM and MCP bind every input to a fresh frame ticket and block actions when the screen mutates (MAD ≥ 12).
- **One 429 B GATT report map.** Absolute multi-touch contacts (`0x0D`) and direct UTF-16LE code units (`0x10`) live in a single BLE HID descriptor — text enters any focused field without touching the clipboard or IME.
- **Pluggable body for external agents.** Use the built-in loop (Gemini Live / Flash Grid / OpenAI / local Ollama) or plug the standard MCP server straight into Claude Code, Codex, or OpenClaw.

<a id="minimal-hardware"></a>

## Minimal Hardware & Platform Support

| Layer | Minimal requirement | Verified reference stack | Portable alternatives (require validation) |
| --- | --- | --- | --- |
| Host / compute | Python 3.11+, USB, ≥ 1 GB RAM and 2–4 CPU cores, **no GPU** | Linux · 428.5 MB peak RSS with OCR, lighter without OCR | Low-cost ARM Linux SBC / ~$20 TV box (standalone onboard-BLE setups validated privately; mainline reference uses Linux + ESP32-S3), or macOS/Windows with service adapters |
| HID actuator | BLE 4.2 / 5.0+ peripheral MCU, serial link and **429 B** GATT HID report map | **~$4 ESP32-S3** · TinyUSB CDCOnBoot, 0 PSRAM, fits in 4 MB flash | ESP32-C3/C6 or nRF52840 with a firmware port |
| Screen input (eye) | Local JPEG/RGB frames | UxPlay + GStreamer · `-avdec -vsync no` · CPU only, no VA-API | Other AirPlay receivers or HDMI/USB capture cards with a frame adapter |
| Voice audio (optional) | Host Classic Bluetooth with HFP-HF, $0 extra hardware | Linux · BlueZ + PipeWire + WirePlumber | Equivalent duplex HFP routing, or omit for screen control |

- **Estimated BOM** · Reuse any existing Linux PC/laptop + a **~$4 ESP32-S3**, or budget **~$20–35** total for a dedicated mini Linux box.
- **Mac + OpenAI Skydive?** See our companion native macOS overlay repo [`skydive-iphone-ipad`](https://github.com/chenshaorong0118/skydive-iphone-ipad).

<a id="quick-start"></a>

## Quick Start in 3 Steps

On Linux with Python 3.11+, UxPlay and GStreamer, install the lightweight MCP environment (installs `uv` if needed). **Manual Web KVM and the MCP device interface need zero model API keys.**

```sh
curl -fsSL https://raw.githubusercontent.com/chenshaorong0118/apple-hid-agent/main/install.sh | bash
cd ~/apple-hid-agent
```

From an existing checkout, run `bash install.sh`. Add `--with-ocr` for local OCR.

### 1. Flash the ESP32-S3 in 1 Click & Mirror Your Screen

- **⚡ Browser 1-Click Flasher (recommended)** — Plug a 4 MB+ ESP32-S3 board with a **native USB-OTG port** into USB, open the **[ESP32-S3 Web Flasher](https://chenshaorong0118.github.io/apple-hid-agent/)** in desktop Chrome or Edge, and click **Connect & Flash** (auto-built from `main` with `USBMode=default,CDCOnBoot=cdc,FlashSize=4M,FlashMode=dio`).
- **CLI / Stable Release backup** — Download `ihidcore-hub-esp32s3-merged.bin` and `SHA256SUMS.txt` from [GitHub Releases](https://github.com/chenshaorong0118/apple-hid-agent/releases) (or the latest [Firmware workflow](https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml) artifact for `main`), verify checksum, and flash:

```sh
sha256sum -c SHA256SUMS.txt &&
esptool.py write_flash 0x0 ihidcore-hub-esp32s3-merged.bin
```

1. Unplug and replug USB power. On iPhone or iPad, enable **Settings → Accessibility → Zoom** at **1×** (AssistiveTouch stays OFF) and pair **iHIDCore-Hub** in Bluetooth settings.
2. On the same network, run `bash scripts/uxplay-runner.sh` on the host, then select **iPhoneHub** under **Control Center → Screen Mirroring**.

### 2. Open the Live Web KVM Console

```sh
uv run --no-sync hub serve
```

Open [http://127.0.0.1:8765/](http://127.0.0.1:8765/) on the host. Use loopback-only **Quick Setup** to configure API keys and vision backends without editing `.env`. Verify the preview follows your iPhone, tap an icon in the browser to confirm HID works, and press `Esc` while the console has focus (outside IME composition) to trigger emergency stop (cancels active automation and manual tickets without hanging up an ongoing call by default).

### 3. Connect Your Favorite AI

- **Gemini Live (recommended fast path)** — Select `live` + enter `GEMINI_API_KEY` in Quick Setup, then run `uv run --no-sync hub run "Open Settings"`. Optional `LIVE_GRID_RECOVERY=1` adds warmup and single-step Flash Grid fallback. [Live guide](docs/gemini-live.md).
- **Claude Code / Codex / OpenClaw via MCP** — Point your MCP client to `uv run --no-sync hub mcp --transport stdio`. [MCP & KVM guide](docs/mcp-kvm.md).
- **OpenAI / Local Ollama & vLLM (`openai_grid`)** — Point `OPENAI_GRID_BASE_URL` to a loopback Ollama/vLLM server (no key needed) or any OpenAI-compatible multimodal endpoint with `tool_choice`.
- **OpenAI + local OCR (unchanged default)** — Keep `VISION_BACKEND=openai_ocr`, set `OPENAI_API_KEY`, and run `uv sync --extra all`.
- **Classic BT HFP calls** — Pair the Linux host separately for HFP. [Audio & hardware guide](docs/hardware-and-protocol.md).

<details>
<summary>CLI &amp; MCP Quick Reference</summary>

```sh
uv run --no-sync hub status
uv run --no-sync hub doctor
uv run --no-sync hub run "Open Settings"
uv run --no-sync hub mcp --transport stdio
uv run --no-sync hub bt pair
uv run --no-sync hub call --channel manual --audio bluetooth --brief "Introduce yourself as an AI and check audio quality."
```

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

Each row describes an archived real-device run (Linux + ESP32-S3 unless noted). Synthetic tests do not establish real-device success rates.

| Benchmark / Trace | Device | Key Metrics | Outcome |
| :--- | :--- | :--- | :--- |
| **Settings → General → About (Gemini 4 Live MEDIUM, 5× consecutive)** | iPhone (Portrait, no local OCR, masked KVM) | 5/5 passed · target page P50 **`6.71 s`** (min `6.10 s`) · verified P50 **`7.94 s`** (min `7.00 s`) | **5/5 `done` · 0 retries** |
| **Dynamic Weather Radar + Ease-Out Scroll + Live Warmup (`main@17a0f62`)** | iPhone (Portrait, `LIVE_GRID_RECOVERY=1 --precise-scroll`) | Total **`9.12 s`** · dynamic `settle_ms` **`103–244 ms`** · ease-out lift drift MAD **`0.05`** · 0 screenshots on disk | **`done` · 0 errors** |
| [Notes Multilingual + Emoji](docs/benchmarks/2026-12-10/run-20261210-001443-ipad-notes.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **22.5 s** · Peak RSS 428.5 MB | `done` · 0 errors |
| [Settings → About (Cloud Jev)](docs/benchmarks/2026-12-10/run-20261210-002525-ipad-jev-about.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **23.6 s** · Jev P50 **`428.8 ms`** (min `315.6 ms`, `0` out tokens) | `done` · 0 errors |
| [WeChat Auto-Dial (from WeChat)](docs/benchmarks/2026-12-10/run-20261210-231148-wechat-dial-23s.json) | iPhone (Portrait) | 7 rounds · **23.7 s** · Jev P50 **`390.4 ms`** | `done` · 0 errors |
| [Full Hands-Free AI Sales Call + 3× Live `web_search`](docs/benchmarks/2026-12-10/call-20261211-001156-excavator-sales-3x-search.json) | iPhone (Classic Bluetooth HFP) | 3 `web_search` calls · automatic hang-up | `ai_completed` |

[JSON traces](docs/benchmarks/2026-12-10/) · [Dec 9 log](docs/archive/WORKLOG_2026-12-09.md) · [Dec 10 log](docs/archive/WORKLOG_2026-12-10.md) · [Archived status](docs/archive/STATUS.md)

<a id="ecosystem"></a>

## Underlying Open-Source Protocol Stack & Ecosystem

| Project | Role |
| :--- | :--- |
| [`ios-ble-hid-unicode`](https://github.com/chenshaorong0118/ios-ble-hid-unicode) | Native iOS UTF-16LE Unicode & Emoji input over BLE HID `0x10` (no App / no clipboard / [DOI `10.5281/zenodo.25009719`](https://doi.org/10.5281/zenodo.25009719)) |
| [`ios-ble-hid-multitouch`](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) | Native 5–12 finger BLE HID `0x0D` absolute multi-touch digitizer & 4-orientation mapping |
| [`skydive-iphone-ipad`](https://github.com/chenshaorong0118/skydive-iphone-ipad) | Native macOS AirPlay Receiver transparent touch overlay for OpenAI Skydive / trackpad 5-finger control |
| [`ios-ble-hid-telephony`](https://github.com/chenshaorong0118/ios-ble-hid-telephony) | BLE HID Telephony (`0x0B`) & Consumer (`0x0C`) system-control probe & iOS compatibility matrix |
| [`ios-ble-ancs`](https://github.com/chenshaorong0118/ios-ble-ancs) | Zero-dependency NimBLE 2.x ANCS notification/call client coexisting with HID `0x10` |
| [`ios-ble-hid-bci`](https://github.com/chenshaorong0118/ios-ble-hid-bci) | Bidirectional Apple BCI HID Usage Page `0x60` research on ESP32-S3 |
| [`audio-use`](https://github.com/chenshaorong0118/audio-use) & [`audio-use-esp32`](https://github.com/audio-use/audio-use-esp32) | Cross-platform AI voice runtime, native desktop audio capture & standalone USB-C UAC headset firmware |
| [`voicebridge`](https://github.com/chenshaorong0118/voicebridge) | Zero-API-key 48 kHz native macOS desktop voice bridge |

---

[Unicode research](https://doi.org/10.5281/zenodo.25009719) · Licensed under [GPL-3.0](LICENSE).

Thanks to the [LINUX DO](https://linux.do/) community for open-source discussion and support.
