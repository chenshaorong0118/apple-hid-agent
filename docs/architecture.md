# Architecture map

Python filenames are relative to `src/iphone_hub/`. Firmware and test paths start at the repository root.

## Hardware & Screen

- `ports.py` defines the screen, HID and audio interfaces. `screen.py` reads UxPlay frames and checks freshness. `live_device.py` pairs Live observations with daemon input tickets.
- `hid.py` sends USB serial commands to `firmware/ihidcore_hub/ihidcore_hub.ino`, which emits BLE HID reports. Keep one serial owner per device. A v2 command needs an ACK with its matching tag.
- Changes to either of those two files or `tests/test_hid_serial.py` require real-device validation.

## Vision & Agent Loop

- `loop.py` coordinates observation, decisions and execution. `loop_decisions.py` handles proposals and repetition guards. `loop_actions.py` checks the screen, dispatches input and waits for settling.
- `uitree.py` builds the OCR UI tree. `backends.py` selects the same providers for CLI and daemon runs. `brain.py` plans from OCR with OpenAI or Gemini. Only OCR runs attach `decisions.py` for OpenAI, Gemini or Jev (TypeSafe, Jagent or OpenRouter). `provider_http.py` handles Gemini and Jev REST requests. `live_brain.py` validates Gemini Live and both grid providers without OCR. `text_live.py` carries text and JPEGs over the Gemini Live socket.
- `loop_cache.py` coordinates replay and recording. `cache.py` stores action sequences and checks for risky targets.

## Web Console, KVM & MCP

- `server.py` serves HTTP. `controller.py` owns shared devices and agent runs. `controller_call.py` manages call ownership, dial readiness and verified hangup.
- `manual_control.py` binds KVM and MCP tickets to observed frames. A mean absolute pixel difference (MAD) ≥ 12 invalidates the visual match. `task_lease.py` blocks mutations during a read-only task, allowing only explicitly authorized bounded list scrolling.
- `web_ui.py` inlines `static/index.html`, `static/style.css` and `static/app.js`. `settings_store.py` validates and saves settings. The loopback-only `/api/settings` endpoint keeps credentials write-only.
- `mcp_server.py` exposes tools defined in `mcp_tools.py`. `daemon_client.py` connects clients to the hub. `device_memory.py` handles device-specific records.

## Voice & Bluetooth HFP

- `voice.py` owns session state, worker lifetime, the Realtime connection and stream selection. `voice_audio.py` gates and queues duplex audio. `voice_turns.py` handles events, retries, tools and farewell confirmation.
- `voice_dsp.py` provides PCM analysis, answer detection and DTMF. `voice_prompts.py` holds call configuration, instructions and web search. `call_detection.py` builds dial goals and locates timers and hangup controls.
- `bt_audio.py` inspects Bluetooth HFP and configures PipeWire routes. `audio_pipewire.py` runs PCM capture and playback through pw-cat.

## CLI, Config & Telemetry

- `cli.py` dispatches to `cmd_diagnostics.py`, `cmd_device.py`, `cmd_agent.py` and `cmd_call.py`.
- `config.py` loads environment defaults. `telemetry.py` records run events, artifacts and summaries.
