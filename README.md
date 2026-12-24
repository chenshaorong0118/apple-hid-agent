<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg"><img width="100%" src="assets/hero.svg" alt="Let AI use your iPhone or iPad"></picture>

<p align="center"><strong>Real N-finger touch, direct typing and optional voice calls on iPhone &amp; iPad — zero iOS app.</strong><br>Works with Claude Code, Codex, OpenClaw, Gemini Live or local Ollama via MCP and Web KVM.</p>
<p align="center"><img alt="Native N-finger Touch" src="https://img.shields.io/badge/Touch-Native%20N--finger-ff4e20?style=flat&amp;labelColor=17150F"> <img alt="Zero iOS App" src="https://img.shields.io/badge/iOS-Zero%20App-2A251B?style=flat&amp;labelColor=17150F"> <img alt="MCP 17 tools" src="https://img.shields.io/badge/MCP-17%20tools-2A251B?style=flat&amp;labelColor=17150F"></p>

<p align="center"><a href="#minimal-hardware">Hardware</a> · <a href="#quick-start"><b>Start</b></a> · <a href="https://chenshaorong0118.github.io/apple-hid-agent/?lang=en">Flash</a> · <a href="README.zh-CN.md">简体中文</a> · <a href="docs/mcp-kvm.md">Docs</a> · <a href="docs/skydive.md">Skydive guide</a></p>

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
| **Two-way AI voice calls** | ✅ Optional HFP | ❌ Separate audio | ❌ Separate audio | ❌ |

<a id="minimal-hardware"></a>
## Hardware &amp; platform support

**Lightweight by design — no GPU required.** Runs on an existing PC, laptop, mini PC, or low-power ARM board. Hosts with compatible onboard Bluetooth can drive iOS directly; adding an **ESP32-S3 (~$4)** is the recommended plug-and-play option to bypass host Bluetooth stack differences.

| Setup | Requirements |
| --- | --- |
| **Existing computer** | Any Linux PC or laptop + **ESP32-S3 (~$4)** and a USB data cable *(default reference setup)* |
| **Dedicated always-on box** | Compact Linux mini PC, Raspberry Pi, or compatible ARM TV box (~$20–35), with ESP32-S3 or onboard Bluetooth *(onboard-BLE box prototype verified; packaging in progress)* |
| **macOS &amp; Windows** | Remote control via browser Web KVM or MCP on the LAN; native macOS overlay available in [skydive-iphone-ipad](https://github.com/chenshaorong0118/skydive-iphone-ipad) *(cross-platform host Bluetooth tracked in [#29](https://github.com/chenshaorong0118/apple-hid-agent/issues/29))* |
| **iPhone &amp; iPad** | Enable **Settings → Accessibility → Zoom (1×)** and pair over Bluetooth. No app, jailbreak, or AssistiveTouch required. |

<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hardware-dark.svg"><img width="100%" src="assets/hardware-light.svg" alt="Existing Linux PC with a ~$4 ESP32-S3, or a ~$20–35 Linux box prototype with onboard BLE."></picture>

<details><summary>Technical specs, optional voice calls &amp; portability</summary>

- **No local model or OCR engine** · Core retains headless OpenCV for frame safety. Measure the hub and UxPlay receiver together on your target; low-power ARM capacity depends on the stream and has not been re-benchmarked for this version.
- **Optional two-way voice calls** · Requires host Classic Bluetooth audio (BlueZ + PipeWire) paired separately with the phone. Screen control with an ESP32-S3 needs no host Bluetooth.
- **Hardware portability** · Any BLE peripheral MCU or host Bluetooth stack supporting the multi-touch and Unicode HID descriptor can be adapted ([hardware &amp; protocol guide](docs/hardware-and-protocol.md)). Alternative AirPlay receivers or capture cards work via a frame adapter.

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

The installer sets up **Core + MCP**. In a checkout, choose the features you need:

| Use | Install in the checkout |
| --- | --- |
| Bare Web KVM: AirPlay, USB/BLE HID, no model SDK or API key | `uv sync --locked` |
| External agent via MCP | `bash install.sh` |
| MCP + screenshot models or Gemini Live | `uv sync --locked --extra mcp --extra vision` |
| MCP + manual HFP call audio | `uv sync --locked --extra mcp --extra voice` |
| All three supported extensions | `bash install.sh --all` |

**Upgrading an old OCR environment?** `bash install.sh` detects the old `opencv-python` distribution (or headless metadata with no loadable `cv2` module) and reinstalls the retained headless wheel in the same sync: the two previously shared `cv2/` files. For a direct `uv sync` upgrade, or if a previous sync left `import cv2` broken, add `--reinstall-package opencv-python-headless` once, e.g. `uv sync --locked --extra all --reinstall-package opencv-python-headless`. A new venv needs no repair.

These commands select the environment; include all desired extras in a single sync. Core needs neither the old RapidOCR stack nor a voice provider. For the separate external adapter, see [Skydive](tools/skydive/README.md).

### 2 · Flash and pair

Connect the ESP32-S3 to your computer via its primary USB data port (≥4 MB flash). Open the [Web Flasher](https://chenshaorong0118.github.io/apple-hid-agent/?lang=en) in desktop Chrome or Edge. Leave **Erase device** unchecked when upgrading so the 4-part layout skips the NVS partition.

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

**Emergency stop** · Press `Esc` in the focused console outside IME composition. The hub blocks new input and stops automation and AI voice. An ongoing gesture may finish and the phone call stays connected. To resume, check the phone and click **恢复控制** in the host's loopback console. Its page holds the operator token; never give that token to an agent. Rearming revokes old tickets and does not resume the previous task. [Access and recovery](docs/mcp-kvm.md).

<details><summary>Connect Gemini Live, Claude Code, Codex, OpenClaw, Ollama or HFP calls</summary>

- **Gemini Live (requires `[vision]`)** — Select `live` + enter `GEMINI_API_KEY` in Quick Setup, then run `uv run --no-sync hub run "Open Settings"`. Optional `LIVE_GRID_RECOVERY=1` adds warmup and single-step Flash Grid fallback. [Live guide](docs/gemini-live.md).
- **Claude Code / Codex / OpenClaw via MCP** — Point your MCP client to `uv run --no-sync hub mcp --transport stdio`. [MCP & KVM guide](docs/mcp-kvm.md).
- **OpenAI / Local Ollama & vLLM (`openai_grid`)** — Point `OPENAI_GRID_BASE_URL` to a loopback Ollama/vLLM server (no key needed) or any OpenAI-compatible multimodal endpoint with `tool_choice`.
- **Screenshot-only control** — Select `flash_grid` (default) with a Gemini API key or explicitly select `openai_grid` for an image-capable OpenAI-compatible endpoint. Both operate on the current JPEG without a Live video connection, local OCR tree or cached action replay.
- **Classic BT HFP calls** — Install `[voice]`, set `AUDIO_MODE=bluetooth`, pair the Linux host separately and place the call yourself. There is no built-in auto-dialer. Optional USB audio requires a source and sink with a matching device ID. [Audio & hardware guide](docs/hardware-and-protocol.md).

</details>

<details><summary>CLI and MCP client configuration</summary>

**Script migration**  Start `hub serve` first. Save the JPEG with `hub observe --output view.jpg`, choose the action from those pixels and pass its `--frame-id` and `--control-epoch` once. Unticketed writes to `/api/hid` now fail. The CLI never falls back to serial after a daemon failure. See the [migration examples and direct mode](docs/control-api.md).

**Who can act**  One task holds device control at a time. Other clients can still watch or use emergency stop. Before physical hangup, check that AirPlay, the BLE keyboard and HFP all belong to the same phone. Confirm the device in the local console using the loopback-only confirmation control. Repeat after a connection or route change. For detached calls keep the private file printed by the CLI and pass it with `--writer-file` on later commands. See [call ownership](docs/control-api.md#call-ownership).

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
