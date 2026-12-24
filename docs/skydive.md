# How Skydive Controlled a Real iPhone (Architecture & Adapter)

[简体中文](skydive.zh-CN.md) · [Adapter README](../tools/skydive/README.md) · [Quick Start](../README.md#quick-start) · [Hardware & Serial Protocol](hardware-and-protocol.md)

> **Now open in this repository:** Both the host-side two-finger rotation endpoint (`rotate` in [`manual_control.py`](../src/iphone_hub/manual_control.py) / [`hid.py`](../src/iphone_hub/hid.py)) and the isolated experimental Skydive adapter ([`tools/skydive/`](../tools/skydive/) + [`skydive.command`](../skydive.command)) from the voice map-rotation demo are now public here, complete with offline WebRTC + mock-Hub verification tests.

---

## 1. Why it rotates Apple Maps with Developer Mode OFF and zero companion app

Most iPhone automation stacks rely on either:
- **Developer channels** (Xcode / WebDriverAgent / CoreDevice), which require Developer Mode, signing profiles, or Apple ID pairing, or
- **Desktop screen-mirror wrappers** (such as macOS iPhone Mirroring), which translate single-pointer mouse events and cannot emit true multi-finger gestures directly from a headless Linux host.

`apple-hid-agent` takes a **physical peripheral path** instead:

1. A $4 **ESP32-S3** running [`ihidcore_hub.ino`](../firmware/ihidcore_hub/ihidcore_hub.ino) pairs with an unmodified iPhone over standard Bluetooth Low Energy as a composite HID peripheral:
   - **Digitizer (`0x0D`)** — simultaneous multi-touch contacts with explicit contact IDs, absolute coordinates (`0..10000`), and contact lifecycle (touch down, move, lift all);
   - **Unicode (`0x10`)** — direct UTF-16LE text injection without switching iOS keyboards;
   - **Keyboard (`0x07`) & Consumer Control (`0x0C`)** — shortcuts (`Cmd+Space`, Enter, Backspace) and hardware Home.
2. On iOS, enabling **Accessibility → Zoom (at 1×)** lets the system accept absolute external HID digitizer reports directly—with **no jailbreak, no companion app, no Developer Mode, and no AssistiveTouch cursor**.
3. For a map rotation, the firmware literally places **two independent finger contacts** on the digitizer surface, moves both contacts symmetrically along an arc in 27 timed HID frames, and lifts them together. To Apple Maps, it is indistinguishable from two physical fingertips twisting the screen.

---

## 2. End-to-end data path: from voice to two fingers

```text
iPhone screen ──AirPlay──▶ UxPlay ──JPEG + frame ticket──▶ tools/skydive ──WebRTC H.264──▶ Skydive
Linux mic ────ALSA PCM (16 kHz mono)─────────────────────▶ tools/skydive ──WebRTC Opus───▶ Skydive
Skydive ──action + capture timestamp──▶ tools/skydive ──POST /api/kvm/input──▶ Hub
                                                                                │
                                                            USB Serial v2 ◀─────┘
                                                                 │
                                                                 ▼
                                                 ESP32-S3 ──BLE HID (0x0D/0x10/0x0C)──▶ iPhone
```

Three design details make the live pipeline stable over the public internet:

- **Isolated adapter, single HID owner:** `tools/skydive/` never opens the ESP32 serial port directly. Every action goes through the Hub's loopback `/api/kvm/input` admission controller, keeping one serial owner and one emergency-stop epoch (`X-Control-Epoch`).
- **WebRTC `BALANCED` bundle policy & overlay filtering ([`rtc_path.py`](../tools/skydive/rtc_path.py)):** When the remote SDP answer carries ICE candidates only in the first media section, `aiortc`'s `MAX_BUNDLE` policy times out before connecting; `RTCBundlePolicy.BALANCED` connects cleanly (both cases are tested offline in [`verify_bundle.py`](../tools/skydive/verify_bundle.py)). `public_path()` also filters RFC 6598 (`100.64.0.0/10`) overlay interfaces so ICE does not waste negotiation on SSH-only VPN routes.
- **Optional split signaling ([`linux_live.py`](../tools/skydive/linux_live.py)):** If your browser sign-in lives on a laptop/Mac while the ESP32-S3, AirPlay receiver, and microphone live on a Linux box, the control host keeps the OAuth token and exchanges only a single SDP offer/answer over SSH; all H.264/Opus WebRTC media and Hub calls run directly on Linux.

---

## 3. Frame-ticket binding: preventing stale taps and blind inputs on stall

Cloud models always act on a frame that was captured hundreds of milliseconds earlier. Blindly executing a late coordinate on whatever happens to be on screen right now is the #1 cause of misclicks.

```text
Hub GET /api/kvm/frame  ──▶  (JPEG + X-Frame-Id + X-Control-Epoch + W×H + age)
                                       │
                                       ▼  pts rescaled to 1/30 s time base
                       pending[pts] = Ticket(epoch, frame_id, W, H, expires)
                                       │
Skydive command + capture_ntp_ms ──────┴──▶ frames.lookup(capture_ms) ──▶ exact Ticket
                                                                               │
                                       POST /api/kvm/input (+ frame_id, epoch) ◀┘
                                                    │
                  Hub verifies: epoch valid · orientation matches · MAD < 12 · one-shot consume
```

Four layered fences protect the physical phone:

1. **Exact video-timestamp match ([`bridge.py`](../tools/skydive/bridge.py)):** Each H.264 frame sent to Skydive has its PTS aligned to the encoder's `1/30` time base and stored alongside its Hub `Ticket` in a 32-frame window. When a command returns with `input_video_capture_ntp_ms`, the adapter looks up the exact frame the model saw—not the latest frame.
2. **Double validation on the Hub ([`manual_control.py`](../src/iphone_hub/manual_control.py)):** Before writing anything to USB serial, the Hub verifies the control epoch, checks that Bluetooth HID orientation matches the frame's portrait/landscape dimensions, compares the current live screen against the ticket's thumbnail (rejecting with `409` if grayscale mean absolute difference `MAD >= 12`), and consumes the ticket one-shot so duplicate commands cannot replay.
3. **Serialized I/O (`Source.io_lock`):** While a gesture is executing on the ESP32, frame polling pauses and all prior tickets are invalidated; fresh tickets are issued only after the gesture completes.
4. **Safe mirror-stall hold frames:** If AirPlay pauses or dims mid-session, the adapter immediately invalidates all pending tickets and feeds dark `"Waiting for live screen"` frames to keep the WebRTC clock alive for up to 25 seconds. Those hold frames **never receive a ticket**, so every incoming model command is blocked until a real live frame resumes (verified offline with a >7 s outage in `verify_bundle.py`).

---

## 4. Mapping desktop actions to multi-touch zoom & aspect-corrected rotation

Skydive emits desktop computer actions (`move`, `click`, `drag`/`release`, `scroll`, `press`, `text`), which have no native mobile multi-touch primitives. [`phone_controls.py`](../tools/skydive/phone_controls.py) shares one compact contract with both the model context and the local dispatcher:

| Model action | Hub `/api/kvm/input` mapping & guard |
| --- | --- |
| `move` → left `click` | `move` records the pointer locally; `click` sends one `tap(x, y)` validated against the move frame's ticket. |
| `move` → `drag` → `move` → `release` | Accumulates endpoints and sends one `swipe(x1, y1, x2, y2, 300)`; portrait bottom-edge upward swipe maps to `home`. |
| `text` | `type(text)` via HID Unicode `0x10` (up to 128 UTF-16 code units, mixed languages in one call, no keyboard switching). |
| `press` `h / s / b / e / d` | `home` (sent with epoch only—no `frame_id` visual-stillness gate on the Hub, so it works during video playback; direct Hub wake while dimmed uses `/api/kvm/input` directly as `live.py` does before starting) · `spotlight` (`Cmd+Space`) · `back` · `enter` · `backspace`. |
| `press` `i / o` | Two-finger `pinch` spread (`100→270`) or pinch-in (`270→100`), centered at the last `move` target or `(500, 500)`, scaling radius down near edges and rejecting unsafe borders. |
| `press` `r / l` | Two-finger `rotate` clockwise (`+45°` screen) or counter-clockwise (`-45°` screen), centered at the last `move` target or `(500, 500)`, with boundary radius clamping. |

### Why two-finger rotation needs symmetric endpoints and aspect compensation

The ESP32 firmware's `gestureRotate(cx, cy, radius, deg1, deg2, ms)` works in **normalized HID space `[0, 10000] × [0, 10000]`**, moving two opposite contacts along `(cx ± r·cos θ, cy ± r·sin θ)`.

On a tall portrait iPhone screen (e.g., `498 × 1080`, aspect ratio `~1 : 2.17`), a circle in normalized coordinates is actually a tall vertical ellipse in physical pixels. Rotating from `0°` to `+45°` directly would stretch the vertical component much more than the horizontal component—increasing the final distance between the two fingers and making Apple Maps zoom while rotating.

Two layers solve this cleanly:

1. **Symmetric arc in [`SerialHID.rotate`](../src/iphone_hub/hid.py):** Given signed normalized angle `degrees`, the host sends `rotate <cx> <cy> <r> <-degrees/2> <+degrees/2> <ms>`. Because `cos(-α) = cos(+α)` and `sin(-α) = -sin(+α)`, the two fingers start and finish at the **exact same physical separation**, eliminating net start-to-end zoom.
2. **Aspect-ratio conversion in [`tools/skydive/bridge.py`](../tools/skydive/bridge.py):** To produce a target physical screen rotation $\theta_{\text{screen}}$ (default `±45°`), the adapter solves for the normalized angle using the live frame's `width / height`:

$$\theta_{\text{norm}} = 2 \cdot \arctan\!\left(\tan\!\left(\frac{\theta_{\text{screen}}}{2}\right) \cdot \frac{\text{width}}{\text{height}}\right)$$

For a `498 × 1080` portrait iPhone and $\theta_{\text{screen}} = 45°$, $\theta_{\text{norm}} = 21.63° \rightarrow 22°$, so the Hub sends `rotate 5000 5000 2100 -11 11 600` to the ESP32-S3, yielding a smooth ~45° clockwise map rotation on screen.

---

## 5. Try it yourself (offline first, then live)

### Step 1: Verify the Hub controls one tap first

Follow [Quick Start](../README.md#quick-start) so your iPhone is paired to **iHIDCore-Hub**, has **Accessibility → Zoom** enabled at `1×`, and is mirrored to **iPhoneHub**. Confirm in [http://127.0.0.1:8765/](http://127.0.0.1:8765/) that tapping **7** in Calculator works on the real screen before connecting any cloud model.

You can also sanity-check the loopback API without touching the screen:

```sh
curl -fsS http://127.0.0.1:8765/api/kvm/status
curl -fsS -D - -o /dev/null http://127.0.0.1:8765/api/kvm/frame
```

Example `POST /api/kvm/input` payload for two-finger rotation (`frame_id` and `control_epoch` must come from `/api/kvm/frame`):

```json
{"action":"rotate","cx":500,"cy":500,"radius":210,"degrees":22,"ms":600,"frame_id":"<X-Frame-Id>","control_epoch":"<X-Control-Epoch>"}
```

### Step 2: Run the offline regression suite (no login, no cloud, no phone)

Install [uv](https://docs.astral.sh/uv/) and run from the repository root (`uv sync` should already have created `.venv`, or set `HUB_PYTHON`):

```bash
./skydive.command --offline-test
```

This spawns an isolated mock Hub on an ephemeral port and runs:
- **`verify_bundle.py`** — local aiortc loopback peer verifying `MAX_BUNDLE` timeout vs `BALANCED` success, H.264 decode + click ACK, and native Opus audio + H.264 video surviving a >7 s simulated AirPlay stall without sending stale inputs;
- **`verify.py`** — `TimedH264Encoder` + SDK command projections covering `tap`, `swipe`, `scroll`, multi-language `type`, bottom-edge `home`, all 5 shortcuts, two-finger `pinch`, aspect-corrected `rotate` in both directions, out-of-bounds rejection, observation mode, and duplicate replay rejection.

### Step 3: Run a live text or voice session

```bash
# Check local Hub (or export IPHONE_HUB_SSH=my-linux-hub to tunnel over an existing SSH alias)
./skydive.command --check

# Authenticate once with the third-party openai-skydive client
./skydive.command --login

# Option A: Text task (interactive; Enter = observe-only, 1 = live input, YES to confirm)
./skydive.command

# Option B: Native real-time voice + video (Linux ALSA mic -> Opus, filmed demo setup)
SKYDIVE_MIC=default ./skydive.command --voice --seconds 30

# Option C: Split mode (keep login on Mac/laptop, run WebRTC media + mic on Linux)
IPHONE_HUB_SSH=my-linux-hub ./skydive.command --remote-voice --seconds 30
```

See [`tools/skydive/README.md`](../tools/skydive/README.md) for full CLI flags, split-host setup, and emergency-stop commands (`IPHONE_HUB_SSH="" ./skydive.command --stop` when reusing an active tunnel or local Hub, `IPHONE_HUB_SSH=my-linux-hub ./skydive.command --stop` during tunnel-free `--remote-voice`, or `Esc` in Web KVM).

---

## 6. Boundaries, safety, and where each layer lives

- **Third-party client notice:** `tools/skydive/` uses the unofficial [openai-skydive](https://github.com/kevinjosethomas/skydive) client (`0.1.2`). Account eligibility, signaling endpoints, and SDK compatibility are outside this project's control.
- **Privacy & confirmation:** Every live session transmits mirrored screen frames (and ambient microphone audio in voice mode) to Skydive. Use a test screen, hide sensitive notifications, and never expose the Hub beyond `127.0.0.1`.
- **No blind retries:** A Hub ACK confirms only that the USB serial command was received by the ESP32—not what iOS did. Emergency stop cannot undo already-dispatched gestures. Always verify sensitive actions directly on the phone.

| Layer | Implementation in this repo |
| --- | --- |
| BLE HID report map, 5-finger `0x0D`, `gesturePinch` & `gestureRotate` | [iHIDCore-Hub firmware](../firmware/ihidcore_hub/ihidcore_hub.ino) · [ios-ble-hid-multitouch](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) |
| Direct UTF-16LE text (`0x10`), Keyboard (`0x07`), Home (`0x0C`) | Firmware `sendUtf8Fast` / `tapConsumer` · [ios-ble-hid-unicode](https://github.com/chenshaorong0118/ios-ble-hid-unicode) · [ios-ble-hid-telephony](https://github.com/chenshaorong0118/ios-ble-hid-telephony) |
| Tagged Serial v2 driver & symmetric `rotate` | [`SerialHID`](../src/iphone_hub/hid.py) · [Serial v2 protocol](hardware-and-protocol.md) |
| Frame freshness, visual MAD guard, orientation check & emergency stop | [`UxPlay runner`](../scripts/uxplay-runner.sh) · [`screen.py`](../src/iphone_hub/screen.py) · [`manual_control.py`](../src/iphone_hub/manual_control.py) |
| Local HTTP KVM / MCP routes & rotation tests | [`server.py`](../src/iphone_hub/server.py) · [`mcp_tools.py`](../src/iphone_hub/mcp_tools.py) · [`test_skydive_rotate.py`](../tests/test_skydive_rotate.py) |
| Experimental Skydive adapter & offline WebRTC tests | [`tools/skydive/`](../tools/skydive/) · [`skydive.command`](../skydive.command) |

If you prefer interacting through macOS iPhone Mirroring instead of an ESP32-S3 + Linux Hub, see the separate [macOS overlay project](https://github.com/chenshaorong0118/skydive-iphone-ipad). The voice rotation demo here drives the Hub's physical BLE HID path directly.
