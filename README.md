<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg"><img width="100%" src="assets/hero.svg" alt="Let AI use your iPhone or iPad"></picture>

<p align="center"><strong>Real N-finger touch, direct typing and optional voice calls on iPhone &amp; iPad — zero iOS app.</strong><br>Works with Claude Code, Codex, OpenClaw, Gemini Live or local Ollama via MCP and Web KVM.</p>
<p align="center"><img alt="Native N-finger Touch" src="https://img.shields.io/badge/Touch-Native%20N--finger-ff4e20?style=flat&amp;labelColor=17150F"> <img alt="Zero iOS App" src="https://img.shields.io/badge/iOS-Zero%20App-2A251B?style=flat&amp;labelColor=17150F"> <img alt="MCP 17 tools" src="https://img.shields.io/badge/MCP-17%20tools-2A251B?style=flat&amp;labelColor=17150F"></p>

<p align="center"><a href="#minimal-hardware">Hardware</a> · <a href="#quick-start"><b>Start</b></a> · <a href="https://chenshaorong0118.github.io/apple-hid-agent/?lang=en">Flash</a> · <a href="README.zh-CN.md">简体中文</a> · <a href="docs/mcp-kvm.md">Docs</a></p>

<a id="demos"></a>
## On real devices

<div align="center">
<table><tr><td width="560">

https://github.com/user-attachments/assets/d3c4ff80-b8cc-4665-b7d1-610a57deb488

</td></tr></table>
</div>

An iPhone and iPad play a duet, followed by multilingual typing during a call. [Download · 1:27](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4)

<details><summary>Watch Gemini Live check the London forecast · 0:46 at 1×</summary>

https://github.com/user-attachments/assets/28758a57-7ee1-45b5-87b0-292c62730a67

One spoken request opens Weather and finds when it will rain. [Download MP4](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4)

</details>

[Piano GIF](assets/demo-multitouch-call.gif) · [Weather GIF](assets/demo-live-weather.gif) · [CJK and emoji in Notes](assets/ipad-notes-demo.jpg)

<a id="comparison"></a>
## Native touch, not a virtual mouse

Most hardware iPhone controllers fake a Bluetooth mouse—dragging a floating AssistiveTouch dot across the screen one tap at a time. **apple-hid-agent emulates a real multi-touch screen and keyboard:**

- **Instant N-finger touch, zero cursor.** Fingers land directly on any point at once—no AssistiveTouch dot, no cursor travel, full four-orientation sync, and human touch coexists with AI gestures on the same screen.
- **Direct multilingual typing, zero clipboard hacks.** Type Chinese, Japanese, Korean and emoji straight into the cursor regardless of the active keyboard layout—no Shortcuts, no clipboard overwrite ([protocol paper](https://doi.org/10.5281/zenodo.25009719)).
- **Completely stock iOS.** No iOS app, no TestFlight, no jailbreak, no Developer Mode, no Apple ID signing—and no model-locked phone case.
- **Take over anytime in a browser.** Web KVM and 17 MCP tools share the live view; manual control needs no model API key.
- **Two-way AI voice calls.** Optional [Bluetooth call audio](docs/hardware-and-protocol.md) lets the AI talk on real phone calls while operating the screen.

| Capability | **apple-hid-agent** | Dev channel (CoreDevice / WDA) | Virtual mouse + Shortcuts | System mirroring |
| --- | :---: | :---: | :---: | :---: |
| **Zero iOS app & no Dev Mode** | ✅ | ❌ | ✅ (AssistiveTouch) | ✅ (macOS) |
| **Touch fidelity** | ✅ Instant N-finger | Single / framework | ❌ Floating cursor | Single pointer |
| **CJK & emoji typing** | ✅ Direct (no clipboard) | Varies | ⚠️ Clipboard paste | Host keyboard |
| **Two-way AI voice calls** | ✅ Built-in | ❌ Separate audio | ❌ Separate audio | ❌ |

<a id="minimal-hardware"></a>
## Minimum hardware and platform support

**Already have a Linux PC?** Add a **~$4 ESP32-S3** and a USB data cable. Screen control needs neither a GPU nor host Bluetooth.

| Component | What you need |
| --- | --- |
| Linux host | USB, Python 3.11+. Recommended for control and mirroring: 2–4 CPU cores and at least 1 GB RAM. Running a model locally needs additional resources. |
| ESP32-S3 | At least 4 MB flash, native USB-OTG with a data cable. No PSRAM required. |
| iPhone or iPad | Pair over Bluetooth. Enable Accessibility → Zoom at **1×**. Leave AssistiveTouch off. |
| Mirroring | Same LAN with mDNS, UxPlay and GStreamer with H.264 and JPEG support. CPU decoding works without VA-API. |
| Calls only | The Linux host needs Classic Bluetooth with HFP-HF, BlueZ, PipeWire and WirePlumber. Pair the phone with the host separately. |

<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hardware-dark.svg"><img width="100%" src="assets/hardware-light.svg" alt="Existing Linux PC with a ~$4 ESP32-S3, or a ~$20–35 Linux box prototype with onboard BLE."></picture>

**01 · Public build.** The diagram and Quick Start below use an ESP32-S3 and USB data cable.

**02 · Standalone prototype.** The HK1 RBOX X4 uses onboard BLE with a custom Linux setup. This build is not included in this release.

Mac and Windows clients can reach Web KVM or authenticated HTTP MCP through a secure tunnel to Linux.

<details><summary>Hardware notes, alternatives and macOS</summary>

- The [Notes run](docs/benchmarks.md) peaked at 428.5 MB RSS with OCR. This measures one process, not the entire host.
- The reference firmware uses TinyUSB CDC on boot. A port needs BLE peripheral mode (4.2 or 5.x), a serial interface and room for the 429 B HID report map. ESP32-C3/C6 and nRF52840 require new firmware.
- A Linux ARM board or compatible TV box can serve as the host. Budget ~$20–35 for a small host. Check USB and driver support first. The public build still needs the ESP32-S3.
- The runner uses `-avdec -vsync no`. Other AirPlay receivers or HDMI/USB capture need an adapter producing local JPEG/RGB frames.
- For a native Mac overlay with OpenAI Skydive, see [skydive-iphone-ipad](https://github.com/chenshaorong0118/skydive-iphone-ipad).

</details>

## How it works

<a id="how-it-works"></a>
<picture><source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg"><img width="100%" src="assets/architecture-light.svg" alt="AirPlay sends frames to Linux. The agent or operator sends touches back via ESP32-S3. Optional HFP carries call audio."></picture>

Web KVM and MCP bind input to a recent frame. A stale frame, a changed orientation or a sudden screen change can block a gesture. [Frame checks and recovery](docs/mcp-kvm.md).

<details><summary>Touch limits and the 429 B report map</summary>

The protocol carries N simultaneous contacts. The default four-in-one firmware allocates **5 slots** alongside Unicode, keyboard and Home. The MCP pinch tool uses two.
[Standalone firmware](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) verified 12 simultaneous contacts on iPad mini (A17 Pro) and 5 on iPhone 17 Pro. [16 contacts](https://github.com/chenshaorong0118/ios-ble-hid-multitouch/issues/1) is a research proposal.

</details>

<a id="quick-start"></a>
## Quick Start

### 1 · Install on Linux

Requires Python 3.11+, UxPlay and GStreamer. Already cloned? Run `bash install.sh` in the repo.

```sh
curl -fsSL https://raw.githubusercontent.com/chenshaorong0118/apple-hid-agent/main/install.sh | bash
cd ~/apple-hid-agent
```

The installer sets up MCP by default. For local OCR, run `bash install.sh --with-ocr` in the checkout.

### 2 · Flash and pair

Connect the native USB-OTG port (≥4 MB flash). Open the [Web Flasher](https://chenshaorong0118.github.io/apple-hid-agent/?lang=en) in desktop Chrome or Edge. Browser upgrades preserve saved Bluetooth pairings.

Flashing replaces the installed firmware. Close serial monitors first.

<details><summary>CLI fallback · erases Bluetooth pairings</summary>

Download the 4 MB merged binary and `SHA256SUMS.txt` from [Releases](https://github.com/chenshaorong0118/apple-hid-agent/releases). This overwrites the entire 4 MB flash, including NVS.

```sh
sha256sum -c SHA256SUMS.txt &&
esptool.py write_flash 0x0 ihidcore-hub-esp32s3-merged.bin
```

</details>

Reconnect USB. Enable **Settings → Accessibility → Zoom** at **1×** and pair **iHIDCore-Hub** via Bluetooth. Run `bash scripts/uxplay-runner.sh`, then select **iPhoneHub** in Screen Mirroring on the same network.

<details><summary>No serial port, no iPhoneHub or no touch response?</summary>

- **USB** · Check the native port, data cable and serial permissions. Use `ls -l /dev/serial/by-id/` and set `SERIAL_PORT` in `.env` if discovery fails. [udev and firmware](docs/hardware-and-protocol.md) · [Latest firmware builds](https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml).
- **AirPlay** · Allow mDNS on the LAN and check `/usr/bin/uxplay` and GStreamer plugins. Restart `bash scripts/uxplay-runner.sh` after disconnecting, then mirror again.
- **No input** · Verify **iHIDCore-Hub** pairing and Zoom at **1×**. Check `uv run --no-sync hub status` after starting the service.

</details>

### 3 · Try a tap, then connect an agent

```sh
uv run --no-sync hub serve
```

Run the command above in another terminal. Open [Web KVM](http://127.0.0.1:8765/) on the host. Check that the preview updates, then tap an icon. Manual KVM and the MCP device interface need no model API key. Use local-only **Quick Setup** for model credentials.

**Emergency stop** · Press `Esc` with the console focused and no IME composition active. This stops automation and invalidates pending gestures. It does not hang up a call by default. Re-enable manual control to resume. [Access and safety](docs/mcp-kvm.md).

<details><summary>Connect Gemini Live, Claude Code, Codex, OpenClaw, Ollama or HFP calls</summary>

- **Gemini Live (recommended fast path)** — Select `live` + enter `GEMINI_API_KEY` in Quick Setup, then run `uv run --no-sync hub run "Open Settings"`. Optional `LIVE_GRID_RECOVERY=1` adds warmup and single-step Flash Grid fallback. [Live guide](docs/gemini-live.md).
- **Claude Code / Codex / OpenClaw via MCP** — Point your MCP client to `uv run --no-sync hub mcp --transport stdio`. [MCP & KVM guide](docs/mcp-kvm.md).
- **OpenAI / Local Ollama & vLLM (`openai_grid`)** — Point `OPENAI_GRID_BASE_URL` to a loopback Ollama/vLLM server (no key needed) or any OpenAI-compatible multimodal endpoint with `tool_choice`.
- **OpenAI + local OCR (unchanged default)** — Keep `VISION_BACKEND=openai_ocr`, set `OPENAI_API_KEY`, and run `uv sync --extra all`.
- **Classic BT HFP calls** — Pair the Linux host separately for HFP. [Audio & hardware guide](docs/hardware-and-protocol.md).

</details>

<details><summary>CLI and MCP client configuration</summary>

```sh
uv run --no-sync hub status
uv run --no-sync hub doctor
uv run --no-sync hub run "Open Settings"
uv run --no-sync hub mcp --transport stdio
uv run --no-sync hub bt pair
uv run --no-sync hub call --channel manual --audio bluetooth --brief "Introduce yourself as an AI and check audio quality."
```

Replace the absolute path with your Linux checkout.

```json
{"mcpServers": {"iphone-hub": {"command": "uv",
  "args": ["--directory", "/absolute/path/to/apple-hid-agent", "run", "--no-sync", "hub", "mcp", "--transport", "stdio"]
}}}
```

</details>

<a id="benchmarks"></a>
## Real-device results

| Archived task | Device | Result |
| --- | --- | --- |
| Settings → General → About | iPhone | 5/5 · median 6.71 s to target |
| Weather radar + scroll | iPhone | 9.12 s total |
| Multilingual Notes + emoji | iPad mini | 5 rounds in 22.5 s |
| Hands-free AI call + live search | iPhone | 3 live web searches · auto hang-up |

[Full benchmarks and traces](docs/benchmarks.md) · [Hardware and protocol](docs/hardware-and-protocol.md) · [Security](SECURITY.md)

<a id="ecosystem"></a>
### Related projects

| Project | Role |
| :--- | :--- |
| [`ios-ble-hid-unicode`](https://github.com/chenshaorong0118/ios-ble-hid-unicode) | Unicode input · HID `0x10` |
| [`ios-ble-hid-multitouch`](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) | Absolute multi-touch firmware |
| [`skydive-iphone-ipad`](https://github.com/chenshaorong0118/skydive-iphone-ipad) | macOS AirPlay overlay |
| [`ios-ble-hid-telephony`](https://github.com/chenshaorong0118/ios-ble-hid-telephony) | Call and Home controls |
| [`ios-ble-ancs`](https://github.com/chenshaorong0118/ios-ble-ancs) | iOS notifications over BLE |
| [`ios-ble-hid-bci`](https://github.com/chenshaorong0118/ios-ble-hid-bci) | Apple BCI research |
| [`audio-use`](https://github.com/chenshaorong0118/audio-use) & [`audio-use-esp32`](https://github.com/audio-use/audio-use-esp32) | Voice runtime and USB audio |
| [`voicebridge`](https://github.com/chenshaorong0118/voicebridge) | macOS voice bridge |

Thanks to the [LINUX DO](https://linux.do/) community. · [GPL-3.0](LICENSE)

<p align="center"><a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a> <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml/badge.svg" alt="ESP32-S3 Firmware CI"></a> <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases"><img src="https://img.shields.io/github/v/release/chenshaorong0118/apple-hid-agent?label=Release&amp;style=flat&amp;labelColor=17150F&amp;color=2A251B" alt="Latest Release"></a> <a href="https://doi.org/10.5281/zenodo.25009719"><img src="https://img.shields.io/badge/Zenodo-10.5281%2Fzenodo.25009719-ff4e20.svg?style=flat&amp;labelColor=17150F" alt="Zenodo DOI 10.5281/zenodo.25009719"></a></p>
