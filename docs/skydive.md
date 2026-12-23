# How Skydive controlled a real iPhone

[简体中文](skydive.zh-CN.md) · [Set up the Hub](../README.md#quick-start) · [Hardware and serial protocol](hardware-and-protocol.md)

**Can I try this today?** You can mirror your phone and control it with this repo's Web KVM or MCP tools. The video uses an experimental adapter we built on top of that control layer. We plan to share the adapter separately. This checkout has no Skydive launcher. Below is a build guide for anyone who wants to wire up their own.

## Get one tap working first

1. Follow [Quick Start](../README.md#quick-start). The filmed setup used Linux, a USB-connected ESP32-S3 running iHIDCore-Hub and an iPhone. Pair over Bluetooth, enable Accessibility → Zoom at 1×, and mirror to iPhoneHub on the same network. The phone needs no companion app, jailbreak or Developer Mode.
2. In the [local console](http://127.0.0.1:8765/), verify the preview updates when you swipe. Open Calculator and tap **7** through Web KVM. Check the physical screen. If that fails, fix pairing, orientation or mirroring before spending any model time.
3. Try a read-only probe on the host. With the default local configuration the following prints status and frame headers, discarding the image. Keep frame IDs private. If authentication is configured, use the [existing Web session or Bearer flow](mcp-kvm.md), never a token in a URL.

```sh
curl -fsS http://127.0.0.1:8765/api/kvm/status
curl -fsS -D - -o /dev/null http://127.0.0.1:8765/api/kvm/frame
```

## What crosses the wire

```text
iPhone → AirPlay → UxPlay → Hub JPEG + frame ticket → adapter → WebRTC video → Skydive
Linux microphone → adapter → WebRTC audio → Skydive
Skydive → action + frame timestamp → adapter → Hub → USB serial → ESP32-S3 → BLE HID → iPhone
```

The demo used [a third-party Skydive client](https://github.com/kevinjosethomas/skydive) (openai-skydive 0.1.2), H.264 video and Opus audio. Check client compatibility and your own account access first. Signaling can run separately from the Linux media host. AirPlay decoding still happens on Linux. Skydive sees the screen and hears nearby speech. Use a test screen, hide notifications and start with a muted mic. Keep the Hub on loopback. Never paste session credentials into a coding assistant.

## Give this to a coding agent

> Read this guide, server.py, manual_control.py and tests/test_web_kvm.py. Build a local adapter outside the Hub. Start with synthetic frames and mocked actions, with no network calls to a model. Match each projected action to its original video frame, including after resize and rotation. Implement observe-only mode first, then opt-in single actions. Reject duplicates, stale tickets, changed orientation, busy state and missing frame matches. Pause inputs on stream loss. Test stop and reconnect. Show me the tests before connecting an account, sending audio or touching the phone.

**Frame contract.** Read `GET /api/kvm/status` and check `ready`, `ble_connected` and `busy`. For each JPEG from `GET /api/kvm/frame`, keep `X-Frame-Id`, `X-Control-Epoch`, `X-Frame-Age-Ms`, `X-Frame-Width` and `X-Frame-Height` indexed by the video timestamp. Start near 6 fps. Remove any padding from the model's coordinates, then normalize each axis to 0–1000 against the visible image. Reject points in the padding. For a screen-dependent action, use the ticket for the exact frame the model saw.

Example JSON for `POST /api/kvm/input` with `Content-Type: application/json` (placeholders only). This is a two-finger spread centered on the screen.

```json
{"action":"pinch","cx":500,"cy":500,"r1":100,"r2":270,"ms":480,"frame_id":"<X-Frame-Id>","control_epoch":"<X-Control-Epoch>"}
```

| Model intent | Hub action and common trap |
| --- | --- |
| Point then click | Hold the pointer locally. On click, send one `tap` with `x,y`. Never turn pointer motion into taps. |
| Drag | Accumulate moves and send one `swipe` on release with `x1,y1,x2,y2,ms`. |
| Type | Use `type` with a single line of Unicode `text`. No keyboard switching. Send `enter` separately when intended. |
| Home | Use `home` and the current control epoch. No coordinates or frame ID needed. This does not unlock the device. |
| Zoom | Reverse the radii to pinch inward. Keep both contacts on-screen. |
| Rotate | The firmware has `gestureRotate`. This guide targets the [public Hub at 05fe0c8](https://github.com/chenshaorong0118/apple-hid-agent/blob/05fe0c84f090387d1fcb8bf3c82ac1b976d377c6/src/iphone_hub/manual_control.py), which exposes pinch only for two fingers. The demo added a host-side rotation path. Check your version before mapping it. |

### Teach the model the controls

The demo used a private convention between the model prompt and the adapter. Have the adapter translate `computer.press` keys `h` → Home, `i` → spread and `o` → pinch. A preceding pointer move selects the center. With no move, use screen center. Reserve `computer.text` for literal text, even a single letter. These keys have no special meaning to iOS. Only advertise actions your adapter has implemented.

**First live test.** With Calculator open and cleared, allow one tap and say “Tap seven.” Stop and check the display. If the preview is fine but remote video never starts, log only first-frame and connection events. Check the H.264 track and WebRTC negotiation before debugging HID. The demo used a balanced bundle policy.

**Recovery.** Serialize inputs. After an action, discard pending tickets and observe again. A 409 means recheck state and get a fresh observation. Never attach a new ticket to an old click. An ACK alone cannot confirm what iOS did. After a timeout, check the screen before deciding what to do. On stop or epoch change, discard the queue and require a deliberate restart. Use Esc in the focused console to stop control. If Bluetooth is connected but frame age keeps rising, fix the mirror first.

## Where our implementation lives

[**apple-hid-agent**](../README.md) integrates the device-side reports, transport and frame checks. The links below trace the implementation by [chenshaorong0118](https://github.com/chenshaorong0118) and contributors. HID usage pages, AirPlay and WebRTC are existing protocols.

| Layer | Source |
| --- | --- |
| BLE report map and contact lifetimes | [iHIDCore-Hub firmware](../firmware/ihidcore_hub/ihidcore_hub.ino) · [Multi-touch project](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) · Digitizers 0x0D, up to five contacts at the report level |
| Text, keys and Home | Firmware functions `sendUtf8Fast` and `tapConsumer` · [Unicode 0x10](https://github.com/chenshaorong0118/ios-ble-hid-unicode) · keyboard 0x07 · [Consumer Control 0x0C](https://github.com/chenshaorong0118/ios-ble-hid-telephony) |
| Tagged serial commands and scaling to 0–10000 | [SerialHID](../src/iphone_hub/hid.py) · [Serial v2](hardware-and-protocol.md) · one serial owner |
| Frame capture, validation and stop | [UxPlay runner](../scripts/uxplay-runner.sh) · [screen](../src/iphone_hub/screen.py) · [manual control](../src/iphone_hub/manual_control.py) |
| Local automation interfaces | [HTTP routes](../src/iphone_hub/server.py) · [MCP tools](../src/iphone_hub/mcp_tools.py) · [KVM tests](../tests/test_web_kvm.py) |

The separate [macOS overlay](https://github.com/chenshaorong0118/skydive-iphone-ipad) is another way to interact with a mirror. The voice demo here uses the Hub's HTTP interface directly.
