<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg"><img width="100%" src="assets/hero.svg" alt="Let AI use your iPhone or iPad"></picture>

<p align="center"><strong>Give AI native N-finger touch, typing and optional voice calls on iPhone and iPad. No iOS app required.</strong></p>
<p align="center"><img alt="HID Multi-touch" src="https://img.shields.io/badge/HID-Multi--touch-ff4e20?style=flat&amp;labelColor=17150F"> <img alt="Linux ESP32-S3" src="https://img.shields.io/badge/Linux-ESP32--S3-2A251B?style=flat&amp;labelColor=17150F"> <img alt="MCP 17 tools" src="https://img.shields.io/badge/MCP-17%20tools-2A251B?style=flat&amp;labelColor=17150F"></p>

<p align="center"><a href="#quick-start"><b>Quick Start</b></a> · <a href="https://chenshaorong0118.github.io/apple-hid-agent/?lang=en">Web Flasher</a> · <a href="README.zh-CN.md">简体中文</a> · <a href="docs/mcp-kvm.md">Docs</a></p>

<a id="demos"></a>
## On real devices

<!-- VIDEO 1 · Replace this entire line with the bare GitHub user-attachments URL for give-ai-hands-v2.1-web.mp4 -->

[▶ Piano duet and live call](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4) · Watch an iPhone and iPad play together, then see text appear in multiple languages during a call.

<!-- VIDEO 2 · Replace this entire line with the bare GitHub user-attachments URL for iphone-hub-live-v5.mp4 -->

[▶ Gemini Live at normal speed](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4) · One spoken request sends Gemini into Weather to find when it will rain in London.

<table><tr>
    <td width="33%" align="center" valign="middle"><a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4"><img width="100%" src="assets/demo-multitouch-call.gif" alt="🎹 Duet + live call"></a></td>
    <td width="33%" align="center" valign="middle"><a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4"><img width="100%" src="assets/demo-live-weather.gif" alt="⚡ Live at 1×"></a></td>
    <td width="33%" align="center" valign="middle"><a href="assets/ipad-notes-demo.jpg"><img width="100%" src="assets/ipad-notes-demo.jpg" alt="🌏 Unicode + emoji"></a></td>
</tr><tr><th>🎹 Duet + call</th><th>⚡ Live at 1×</th><th>🌏 CJK + emoji</th></tr></table>

<a id="comparison"></a>
## Why a Bluetooth board?

- **Keep iOS stock.** No app, jailbreak, AssistiveTouch, Developer Mode or Apple ID signing.
- **Touch multiple points at once.** BLE HID `0x0D` sends native N-finger gestures at absolute coordinates.
- **Type directly.** [HID `0x10`](https://doi.org/10.5281/zenodo.25009719) sends UTF-16LE for Chinese, Japanese, Korean and emoji without touching the clipboard.
- **Take over in a browser.** Web KVM and 17 MCP tools share the live view. Manual control needs no model key.
- **Talk both ways.** Optional [Classic Bluetooth HFP](docs/hardware-and-protocol.md) routes call audio through Linux.

| BLE HID | Dev | Mouse | Mirror |
| --- | --- | --- | --- |
| ✓ No Dev Mode | Varies | ✓ | ✓ |
| ✓ N-point | HID / WDA | Cursor | OS |
| ✓ `0x10` | Varies | Paste¹ | OS |
| ✓ HFP | Extra | Extra | Varies |

**BLE HID** = apple-hid-agent · **Dev** = [CoreDevice / WDA](https://github.com/Derrors/iphone-control) · **Mouse** = pointer + Shortcuts · **Mirror** = system mirroring. ¹ Typical text path. Extra = separate call audio setup.

On iOS 27+, iphone-control supports native control without WDA or an Apple ID. Choose it for USB or Wi-Fi without an extra board.

<a id="minimal-hardware"></a>
## From a spare PC to an always-on box

<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hardware-dark.svg"><img width="100%" src="assets/hardware-light.svg" alt="Existing Linux PC with a ~$4 ESP32-S3, or a ~$20–35 Linux box prototype with onboard BLE."></picture>

**01 · Public build.** The diagram and Quick Start below use an ESP32-S3 and USB data cable. **02 · Standalone prototype.** The HK1 RBOX X4 uses onboard BLE with a custom Linux setup. This build is not included in this release.

Mac and Windows clients can reach Web KVM or authenticated HTTP MCP through a secure tunnel to Linux.

<a id="how-it-works"></a>
<picture><source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg"><img width="100%" src="assets/architecture-light.svg" alt="AirPlay sends frames to Linux. The agent or operator sends touches back via ESP32-S3. Optional HFP carries call audio."></picture>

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

### 2 · Flash and pair

Connect the native USB-OTG port (≥4 MB flash). Open the [Web Flasher](https://chenshaorong0118.github.io/apple-hid-agent/?lang=en) in desktop Chrome or Edge. The four-part upgrade preserves Bluetooth pairings by skipping NVS (`0x9000–0xE000`, end exclusive).

<details><summary>CLI fallback · erases Bluetooth pairings</summary>

Download the 4 MB merged binary and `SHA256SUMS.txt` from [Releases](https://github.com/chenshaorong0118/apple-hid-agent/releases). This overwrites the entire 4 MB flash, including NVS.

```sh
sha256sum -c SHA256SUMS.txt &&
esptool.py write_flash 0x0 ihidcore-hub-esp32s3-merged.bin
```

</details>

Reconnect USB. Enable **Settings → Accessibility → Zoom** at **1×** and pair **iHIDCore-Hub** via Bluetooth. Run `bash scripts/uxplay-runner.sh`, then select **iPhoneHub** in Screen Mirroring on the same network.

### 3 · Try a tap, then connect an agent

```sh
uv run --no-sync hub serve
```

In another terminal, start the service above. Open [Web KVM](http://127.0.0.1:8765/) on Linux and click an icon. Connect [MCP](docs/mcp-kvm.md) or use Quick Setup for [Gemini Live](docs/gemini-live.md) or Ollama (`openai_grid`).

<details><summary>CLI and MCP client configuration</summary>

```sh
uv run --no-sync hub status
uv run --no-sync hub doctor
uv run --no-sync hub run "Open Settings"
uv run --no-sync hub mcp --transport stdio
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
