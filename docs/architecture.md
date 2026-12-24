# Architecture map

Python filenames are relative to `src/iphone_hub/`. Firmware and test paths start at the repository root.

## Install only the layers you use

| Layer | Responsibility | When needed |
| --- | --- | --- |
| Core | AirPlay receiver JPEGs, checked frame tickets, one USB serial owner, BLE HID, local HTTP/Web KVM and latched stop | Always. Headless OpenCV, NumPy and Pillow stay for pixel checks; no OpenAI SDK, WebSocket SDK, RapidOCR or ONNX Runtime. |
| `[mcp]` | stdio or authenticated Streamable HTTP proxy to the local daemon | An external agent uses the device contract. No second serial owner. |
| `[vision]` | JPEG per turn with Flash Grid or OpenAI-compatible Grid; optional Gemini Live | Only for built-in vision tasks. A screenshot backend does not need a Live session. |
| `[voice]` | Manually placed calls over host HFP and PipeWire with an external Realtime voice model | Opt in and select the audio mode. Core status does not probe HFP by default. |
| [Skydive](../tools/skydive/README.md) | Standalone client of Web KVM with its own environment | Only when launched separately; not a daemon dependency. |

`[all]` selects MCP, vision and voice. It does not install an OCR engine. A model error or absent credential is not a reason to switch providers silently. Installing Python voice dependencies does not configure Linux audio services: `scripts/install-linux.sh --with-hfp` is a separate opt-in.

## One action from proposal to observation

[CLI](../src/iphone_hub/cli.py) and [daemon](../src/iphone_hub/server.py) runs enter the [agent loop](../src/iphone_hub/loop.py). [MCP](../src/iphone_hub/mcp_tools.py) and Web KVM use the [controller](../src/iphone_hub/controller.py) with an external agent or person choosing the action.

**Read frame → Model propose → Verify ticket → Dispatch → ACK → Observe**

| Step | Implementation | Offline coverage |
| --- | --- | --- |
| Read frame | [Screen](../src/iphone_hub/screen.py) checks freshness before use. | [Freshness](../tests/test_screen_freshness.py) |
| Model propose | [Vision backends](../src/iphone_hub/backends.py) select the configured visual model; manual KVM does not ask a model. | [Providers](../tests/test_multi_provider.py) |
| Verify ticket | The [action gate](../src/iphone_hub/manual_control.py) checks the epoch, owner and pixels for tasks, CLI, KVM and MCP. [Live](../src/iphone_hub/live_device.py) retains the ticket of the proposed frame through later checks. | [MCP observations](../tests/test_mcp_observation.py) · [Writer ownership](../tests/test_writer_lease.py) |
| Dispatch | [Actions](../src/iphone_hub/loop_actions.py) check the screen before sending absolute coordinates (no cursor travel), including post-static new-frame pixel re-verification. | [Conditional actions](../tests/test_conditional_batch.py) · [Static re-verify](../tests/test_static_reverify.py) |
| ACK | [Serial transport](../src/iphone_hub/hid.py) matches the v2 reply tag. An ACK alone cannot confirm a UI change. | [Serial](../tests/test_hid_serial.py) |
| Observe | [Loop](../src/iphone_hub/loop.py) checks settling locally as variable frame rate (VFR) frames arrive. | [Settling](../tests/test_fast_settle.py) |

`openai_grid` needs image input and function calling with `tool_choice`. Calls are dialed by the operator, not by an OCR planner.

## Hardware & Screen

- `ports.py` defines the screen, HID and audio interfaces. `screen.py` reads UxPlay frames, checks freshness and runs `verify_static_frame()` after VFR pauses. `live_device.py` pairs Live observations with daemon input tickets.
- `hid.py` sends USB serial commands to `firmware/ihidcore_hub/ihidcore_hub.ino`, which emits BLE HID reports. Keep one serial owner per device. A v2 command needs an ACK with its matching tag. Browser 4-part flashing lives in [web-flasher/](../web-flasher/index.html) and prompts before erase so upgrades can skip the NVS partition.
- Changes to either of those two files or `tests/test_hid_serial.py` require real-device validation.

## Vision & Agent Loop

- `loop.py` coordinates observation, decisions and execution. `loop_actions.py` checks the screen, requests input and waits for settling.
- `task_device.py` binds the JPEG used to plan an action to its single-use ticket. A check frame cannot replace it. The daemon client in `live_device.py` uses the same observation boundary. After a partial batch, plan the remaining actions on a fresh observation and withhold repeated acknowledged inputs.
- `backends.py` selects the built-in visual provider explicitly. `provider_http.py` handles Gemini REST; `live_brain.py` handles screenshot-based grid proposals and Gemini Live proposals; `text_live.py` sends text and JPEGs via the Live socket. `live_recovery.py` supports opt-in warmup and bounded Flash Grid recovery. No local OCR tree, Decisions/Jev planner, action cache or Spotlight/find macro participates.

## Web Console, KVM & MCP

- `server.py` serves HTTP. `request_schema.py` validates requests. `controller.py` owns runs. `controller_call.py` manages call ownership, manual voice sessions and verified hangup.
- `device_session.py` reserves the serial device across disconnects and creates the sole physical HID driver. `action_result.py` separates the write outcome, subsequent observation and verification of the goal. See [ticketed CLI and HTTP input](control-api.md).
- `manual_control.py` latches emergency stop for the lifetime of the current daemon or until an explicit operator rearm. Stop and rearm each revoke tickets and rotate the epoch. The local console requires a separate host credential. A shared inhibit event blocks new serial mutations, including the second key of a compound action. Firmware cannot interrupt a gesture already running. Closing a handle permanently disables reconnect, while transport failure allows a later status probe.
- `manual_control.py` provides the shared ActionGate. A mean absolute pixel difference (MAD) ≥ 12 invalidates the visual match. `task_lease.py` blocks mutations during a read-only task, allowing only explicitly authorized bounded list scrolling.
- `writer_lease.py` grants exclusive run, call or screen control. Claim and release invalidate earlier tickets. The manual call worker owns its writer; each audio block checks cancellation and ownership independently of serial I/O. A stop revokes both channels.
- `device_links.py` tracks the observed AirPlay generation, BLE handle and serial instance, and HFP selection. The local operator attests to their association before physical hangup. Observed disconnects and changes invalidate that assertion. See [ownership and limitations](control-api.md#call-ownership).
- `web_ui.py` inlines `static/index.html`, `static/style.css` and `static/app.js`. `settings_store.py` validates and saves settings. The loopback-only `/api/settings` endpoint keeps credentials write-only.
- `mcp_server.py` exposes tools defined in `mcp_tools.py`. `daemon_client.py` connects clients to the hub. `device_memory.py` handles device-specific records.

## Voice & Bluetooth HFP

- `voice.py` owns session state, worker lifetime, the Realtime connection and stream selection. Connection setup and the session handshake share a 15-second deadline. History retains the last 80 transcript entries and 20 searches with cumulative counts. The tool handler enforces the search setting before emitting events or calling a provider. `voice_audio.py` gates and queues duplex audio. `voice_turns.py` handles events, retries, tools and farewell confirmation.
- `voice_dsp.py` provides PCM analysis, answer detection and DTMF. `voice_prompts.py` holds call configuration, instructions and web search. `call_detection.py` locates the red hangup button from HSV pixels. After a confirmed tap, require fresh visual evidence that the button disappeared **and** released HFP audio. Audio release alone, a stale frame or an ambiguous result is not confirmed hangup.
- `bt_audio.py` inspects Bluetooth HFP and configures PipeWire routes. `audio_pipewire.py` runs PCM capture and playback through pw-cat.

## CLI, Config & Telemetry

- `cli.py` parses arguments before loading `cmd_diagnostics.py`, `cmd_device.py`, `cmd_agent.py` and `cmd_call.py`.
- `config.py` loads environment defaults. `telemetry.py` records run events, artifacts and summaries.
