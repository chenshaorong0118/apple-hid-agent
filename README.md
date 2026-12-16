# apple-hid-agent

<p align="center">
  <strong>Zero-App Hardware AI Screen &amp; Voice-Call Agent for iPhone, iPad &amp; Mac</strong><br/>
  AirPlay + BLE HID (<code>0x0D</code> + <code>0x10</code>) + Optional Classic BT HFP + OpenAI (<code>gpt-6-luna</code> Decisions API + <code>gpt-6.2-sol</code> + <code>gpt-realtime-2.1</code> with live <code>web_search</code>)<br/>
  <sub>Turnkey reference stack: Linux + single ESP32-S3 — protocol &amp; core are modular and not locked to Linux or ESP32-S3</sub>
</p>

[Run Gemini Live on iPhone](docs/gemini-live.md) · One prompt, real device control, no local OCR. Gemini is opt-in.

**[Choose your setup](docs/host-hid.md)** · Start with the manual Web Console or MCP without a model key. Keep your serial board or try experimental on-computer Bluetooth HID. Linux HFP calling is an optional install.

<p align="center">
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml/badge.svg" alt="CI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL%20v3-blue.svg" alt="License: AGPL v3"/></a>
  <a href="https://doi.org/10.5281/zenodo.25009719"><img src="https://img.shields.io/badge/Zenodo-10.5281%2Fzenodo.25009719-0f6ab4.svg" alt="HID 0x10 Paper DOI"/></a>
  <a href="README.zh-CN.md"><img src="https://img.shields.io/badge/文档-简体中文-green.svg" alt="简体中文"/></a>
</p>

---

## Why `apple-hid-agent`?

Most Apple device automation stacks require jailbreaking, Xcode / WebDriverAgent sideloading, a companion app, clipboard hijacking for CJK text, or a separate USB sound card for calls. **`apple-hid-agent` removes every single one of those requirements** across unjailbroken **iPhone**, **iPad**, and **Mac** (via standard BLE HID + AirPlay mirroring):

- **Zero Companion App / Zero Developer Mode / Zero Sideloading / Zero Clipboard Mutation** — your iPhone, iPad, or Mac stays 100% stock.
- **Single Low-Cost BLE HID Actuator (`429 B <= 512 B` GATT Report Map; Reference: ~\$4 ESP32-S3)**:
  - `0x0D` 5-finger absolute Multi-Touch Digitizer (with automatic portrait/landscape orientation sync)
  - `0x10` native **UTF-16LE Unicode & Emoji** typing (bypasses active CJK IMEs directly — see paper [DOI `10.5281/zenodo.25009719`](https://doi.org/10.5281/zenodo.25009719))
  - `0x07` Hardware Keyboard & Shortcuts (`Cmd+Space`, `Enter`, `Backspace`)
  - `0x0C` Consumer Control (`Home`)
- **Zero-Hardware Classic Bluetooth HFP Full-Duplex AI Calling (`v0.3.2`)**:
  - Any Linux host with standard Bluetooth pairs to the iPhone as a Classic Bluetooth **HFP-HF (`0000111e`)** headset — no USB sound card or audio cable needed.
  - Isolated PipeWire virtual sinks (`iphone_hub_from_phone` & `iphone_hub_to_phone`) + dynamic `pw-link` host speaker/mic isolation deliver **zero-echo full-duplex call audio**.
  - **OpenAI Realtime (`gpt-realtime-2.1`)** voice loop with **live mid-call `web_search`** (backed by OpenAI Responses API `gpt-6-luna`), **0-second visual pickup** (`ui_timer:00:00`), **Smart Answer Gate** (filters 450 Hz ringback tones), **two-stage complete farewell barrier**, **3-stage verified red-button auto-hangup**, **DTMF tone generator (`press_dtmf`)**, and **Whisper Nudge**.
- **Sub-Second Cloud Jev (`POST /v1/decisions`, `gpt-6-luna`)**:
  - Warm latency **315–429 ms** (**0 output tokens**, calibrated probability gating with automatic escalation to `gpt-6.2-sol`) — **~7× faster** than flagship chat completions with zero local GPU or custom model fine-tuning.
- **Turnkey Linux Appliance**:
  - Persistent `systemd --user` services (`iphone-hub-uxplay` with disconnect auto-reset + `iphone-hub-web`), zero-CDN browser Web Console, REST API, and daemon-aware global `iphone-hub` CLI. Runs comfortably on **≥ 1 GB RAM** Linux SBCs (~420 MB peak RSS).

---

## Real-Device Demo (iPad mini A17 Pro · iPadOS 27.3 Landscape · 100% Hands-Free)

![iPad Notes Multilingual + Emoji Demo](assets/ipad-notes-demo.jpg)

<sub>5 rounds · 22.5 s · 0 errors · 0 dropped HID packets (`fail=0`). Native UTF-16LE Chinese, Japanese, Korean, English, and Emoji (`✅🥹🎉`) typed directly while the Chinese Pinyin keyboard remained visible with zero IME candidate interference.</sub>

---

## Verified Real-Device Benchmarks

Full engineering logs and anonymized JSON traces are included in **[WORKLOG_2026-12-09.md](WORKLOG_2026-12-09.md)**, **[WORKLOG_2026-12-10.md](WORKLOG_2026-12-10.md)**, and **[`benchmarks/2026-12-10/`](benchmarks/2026-12-10/)**.

| Benchmark / Trace | Device | Key Metrics | Outcome |
| :--- | :--- | :--- | :--- |
| [Notes Multilingual + Emoji](benchmarks/2026-12-10/run-20261210-001443-ipad-notes.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **22.5 s** · Peak RSS 428.5 MB | `done` · 0 errors |
| [Settings → About (Cloud Jev)](benchmarks/2026-12-10/run-20261210-002525-ipad-jev-about.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **23.6 s** · Jev P50 **`428.8 ms`** (min `315.6 ms`, `0` out tokens) | `done` · 0 errors |
| [WeChat Auto-Dial (from WeChat)](benchmarks/2026-12-10/run-20261210-231148-wechat-dial-23s.json) | iPhone (Portrait) | 7 rounds · **23.7 s** · Jev P50 **`390.4 ms`** | `done` · 0 errors |
| [Full Hands-Free AI Sales Call + 3× Live `web_search`](benchmarks/2026-12-10/call-20261211-001156-excavator-sales-3x-search.json) | iPhone (Portrait · Classic BT HFP) | **`ui_timer:00:00` 0s pickup** · **3 consecutive live `web_search`** lookups spoken aloud · complete unclipped farewell · automatic OpenCV `[502, 837]` hang-up (`HFP: False`) | **100% hands-free pass** |

---

## Architecture

```mermaid
flowchart LR
    P["Unjailbroken iPhone / iPad<br/>(Zoom 1x + BLE HID + AirPlay + Classic BT HFP)"] -->|"AirPlay Mirroring (5 GHz)"| U["Linux systemd: UxPlay<br/>(uxplay-runner.sh -> /dev/shm)"]
    U -->|"Rolling JPEGs (<35 ms)"| W["iphone-hub-web Daemon<br/>Web Console + REST API + Warm OCR"]
    W -->|"Auto-Orient + UITree LRU"| J{"Fast Jev Layer<br/>POST /v1/decisions (gpt-6-luna)<br/>315-428 ms, 0 output tokens"}
    J -->|"conf >= 0.72 or goal_prob >= 0.90"| E["Action Executor<br/>(open APP / RepeatGuard / LoopGuard)"]
    J -->|"escalate / low conf"| M["Planner Brain<br/>gpt-6.2-sol (~2.5-3.0 s)"]
    M --> E
    E -->|"USB CDC 115200 (2 ms RTT)"| S["ESP32-S3 iHIDCore-Hub<br/>429 B Report Map (0x0D + 0x10 + 0x07 + 0x0C)"]
    S -->|"Touch / Unicode / Dial"| P

    P <-->|"Classic BT HFP-HF (SCO Full-Duplex)"| PW["PipeWire Isolated Virtual Sinks<br/>(iphone_hub_from_phone / to_phone)"]
    PW <-->|"24 kHz PCM16 + Smart Answer Gate + DTMF"| RT["OpenAI Realtime API<br/>gpt-realtime-2.1"]
    RT <-->|"web_search function tool"| WS["OpenAI Responses API<br/>web_search (gpt-6-luna)"]
```

---

## Minimal Hardware & Platform Support (Not Locked to Linux + ESP32-S3)

`apple-hid-agent` is built on **4 decoupled, open standards** (AirPlay, standard BLE HID, Classic BT HFP, and HTTP/WebSocket AI APIs). While **Linux + ESP32-S3** is the ready-to-run turnkey reference stack shipped in `scripts/install-linux.sh`, **neither Linux nor ESP32-S3 is a hard requirement**:

| Layer | Minimal Requirement | Reference Turnkey Stack | Portable Alternatives (Not Locked In) |
| :--- | :--- | :--- | :--- |
| **Host / Compute** | **≥ 1 GB RAM**, 2–4 CPU cores, **no GPU**, Python 3.11+ (measured peak RSS ~420 MB, idle ~14 MB) | Any x86_64 or ARM64 **Linux** host (Ubuntu/Debian, Raspberry Pi / Orange Pi / recycled laptop) | **macOS** or **Windows** (Python core + `UxPlay` + serial HID are cross-platform; only `systemd` & PipeWire HFP scripts are Linux-specific) |
| **HID Actuator** | Any **BLE 4.2/5.0+ peripheral** able to serve a **429 B GATT HID Report Map** (`0x0D`+`0x10`+`0x07`+`0x0C`) with a serial/UART control link (`0` PSRAM, `≤ 4 MB` Flash) | Single **ESP32-S3** (~\$4–\$8, native USB CDC, `FlashSize=4M, PSRAM=disabled`) | **ESP32-C3 / ESP32-C6 / classic ESP32** (~\$2–\$5, same `NimBLE-Arduino` stack), **nRF52840 / nRF52832** dongles, or **0 external MCU** using host BlueZ HoG BLE HID / USB HID Gadget *(a dedicated ~\$3 MCU is recommended mainly to keep BLE HID independent from Classic BT HFP)* |
| **Screen Input ("Eye")** | Any local AirPlay receiver or capture source outputting JPEG/RGB frames (no hardware video decoder required) | `UxPlay -avdec -vsync no` CPU software decode (`354 FPS`, zero GPU/VA-API dependency) | macOS/Windows `UxPlay` build, other AirPlay receivers, or a USB-C / HDMI capture card for offline/zero-Wi-Fi setups |
| **Voice Audio (Optional)** | **\$0 extra hardware** for screen-only mode; Classic BT **HFP-HF** or any duplex audio device for AI calling | Host built-in Bluetooth + PipeWire isolated virtual sinks (**\$0** extra hardware) | This release ships HFP routing for Linux only |

- **Ultra-Low-Cost BOM**: Reuse any existing PC/Mac/old laptop + a **\$3–\$5 BLE MCU** (ESP32-C3/S3), or deploy a standalone **~\$20–\$35** appliance (any ≥ 1 GB RAM Linux SBC + ESP32).
- **Target Apple Device**: Unjailbroken **iPhone** (iOS 18–27+, end-to-end verified), **iPad** (iPadOS 18–27+ portrait & landscape, end-to-end verified), or **Mac** (macOS AirPlay mirroring + BLE HID keyboard/Unicode/digitizer compatible; macOS end-to-end benchmarks welcome via PR).

---

## Quickstart (Turnkey Linux Setup)

1. **Configure `.env`**:
   ```bash
   cp .env.example .env
   # Optional for OpenAI automation only: OPENAI_API_KEY=...
   # Set SERIAL_PORT=/dev/serial/by-id/usb-Espressif_Systems_ESP32S3_DEV_...-if00
   # Set WEB_HOST=127.0.0.1 (or your private Tailscale IP) and WEB_PORT=8765
   ```
2. **Flash the 4-in-1 BLE HID firmware** (`firmware/ihidcore_hub/ihidcore_hub.ino`) to your ESP32-S3 using `esp32:esp32 3.3.12` + `NimBLE-Arduino 2.5.1` (`USBMode=hwcdc`, `FlashSize=4M`, `PSRAM=disabled`, `PartitionScheme=huge_app`).
   - **Upgrading to serial v2:** stop the daemon and close serial monitors first. Flash the new firmware and cold-restart the board **before** starting the new host. Old firmware cannot discard a partially buffered line safely. The new firmware still accepts legacy console commands (including `s`); the new host requires a tagged status reply before sending any HID action and never falls back to untagged replies. Use a single serial owner.
   - The host sends `CAN (0x18) + @<32 lowercase hex digits> + space + command + LF`. A fresh random ID on every request is echoed before its response. The 1,024-byte UTF-8 command budget includes `w:` but not framing. On an unknown outcome, check the phone before deciding what to do; an ACK is not proof that iOS acted.
3. **Install Python dependencies and persistent `systemd --user` services**:
   ```bash
   uv sync --extra dev
   bash scripts/install-linux.sh
   # Optional Linux HFP calling: bash scripts/install-linux.sh --with-hfp
   # Optional: grant immediate non-root access to ESP32-S3 USB CDC without rebooting
   sudo cp deploy/udev/99-ihidcore-esp32.rules /etc/udev/rules.d/
   sudo udevadm control --reload-rules && sudo udevadm trigger
   ```
4. **Pair your iPhone / iPad (zero apps installed)**:
   - **Settings › Accessibility › Zoom = ON** (`1x`, AssistiveTouch can remain OFF)
   - **Settings › Bluetooth** → pair **`iHIDCore-Hub`** (touch + native `0x10` Unicode input)
   - **Optional HFP only** · **Settings › Bluetooth** → pair your Linux host after running `iphone-hub bt pair` or clicking **"开启蓝牙配对"** in the Web Console (Classic BT HFP voice passthrough)
   - **Control Center › Screen Mirroring** → select **`iPhoneHub`**
5. **Control via Web Console, Global CLI, or REST API**:
   ```bash
   # Open Web Console in browser: http://<WEB_HOST>:8765/

   # Global CLI:
   iphone-hub doctor
   iphone-hub status
   iphone-hub bt pair
   iphone-hub search "Shanghai weather today"
   iphone-hub run "Open Notes, create a new note, and type Hello World"
   iphone-hub call --target 10086 --brief "Check my plan balance; press 0 for a human agent if prompted"
   iphone-hub nudge "Also ask how much mobile data is left"
   iphone-hub dtmf "0"
   iphone-hub call-stop
   ```

### REST API Endpoints
- `GET /` — Built-in zero-CDN Web Console (Live Screen + Direct HID + AI Agent + AI Phone Call)
- `GET /api/status` & `GET /api/audio/status` — Live AirPlay, ESP32 BLE, Classic BT HFP, PipeWire sinks, and active call state
- `GET /api/frame.jpg` & `GET /api/stream.mjpg` — Instant snapshot & live MJPEG stream
- `POST /api/hid` — Direct hardware control (`tap`, `hold`, `swipe`, `pinch`, `type`, `key`, `clear`, `home`, `back`, `orient`, `auto_orient`, `status`)
- `POST /api/run` & `POST /api/stop` — Launch / cancel AI screen Agent task
- `POST /api/audio/bt-pair`, `POST /api/audio/bt-route`, `POST /api/audio/search-test` — Classic BT HFP pairing, zero-echo routing, live web search test
- `POST /api/call/start`, `POST /api/call/stop`, `POST /api/call/hangup`, `POST /api/call/open-gate`, `POST /api/call/nudge`, `POST /api/call/dtmf` — End-to-end AI phone call orchestration

---

## Related Open-Source Protocol Research (`iHIDCore`)

- [`ios-ble-hid-unicode`](https://github.com/chenshaorong0118/ios-ble-hid-unicode) — Native `Usage Page 0x10` UTF-16LE Unicode input on unjailbroken iOS ([Zenodo Paper DOI `10.5281/zenodo.25009719`](https://doi.org/10.5281/zenodo.25009719))
- [`ios-ble-hid-multitouch`](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) — `0x0D` 5-finger Multi-Touch Digitizer with 4-orientation support
- [`ios-ble-hid-telephony`](https://github.com/chenshaorong0118/ios-ble-hid-telephony) — `0x0B` Telephony & `0x0C` Consumer compatibility matrix
- [`ios-ble-hid-bci`](https://github.com/chenshaorong0118/ios-ble-hid-bci) — Apple BCI HID `Usage Page 0x60` prototype
- [`ios-ble-ancs`](https://github.com/chenshaorong0118/ios-ble-ancs) — Zero-dependency NimBLE 2.x ANCS notification/OTP/call reader

---

## Security & Responsible Use

See **[SECURITY.md](SECURITY.md)** for privacy defaults, network binding guidelines, and responsible-use boundaries.

## License & Commercial Use

This project is dual-licensed under **[GNU AGPL-3.0-or-later](LICENSE)**, with **commercial licensing available separately**:

- **Open Source (`AGPL-3.0-or-later`)**: Free for personal study, local private modification, and AGPL-3.0-compatible open-source projects. Distributing modified firmware/software or operating a modified version over a network for users (AGPL Section 13) triggers corresponding source-code disclosure obligations under AGPL-3.0.
- **Commercial Licensing**: If you wish to incorporate this hub software or firmware into closed-source hardware, proprietary firmware, or commercial products without AGPL-3.0 obligations, please contact the author (`@chenshaorong0118`) for a separate commercial license.
