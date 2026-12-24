# Changelog

## [Unreleased]

### Added

- Same-origin browser 1-click ESP32-S3 Web Flasher on GitHub Pages (`web-flasher/`, `.github/workflows/pages.yml`) with a 4-part ESP Web Tools manifest (`new_install_prompt_erase: true`) so upgrades can skip full-chip erase and avoid the NVS (`0x9000–0xE000`) partition.
- Post-static pixel re-verification (`verify_static_frame` in `screen.py` and `_reverify_after_static` in `loop_actions.py`) so OCR runs recover cleanly after AirPlay VFR pauses without blindly executing on stale frames.
- Five selectable vision backends (`openai_ocr`, `gemini_ocr`, `flash_grid`, `openai_grid` including local Ollama/vLLM, `live`), multi-provider Decisions routing (`auto`, `openai`, `gemini`, `jev`, `none`), and opt-in `LIVE_GRID_RECOVERY=1` warmup/single-step fallback (`live_recovery.py`).
- Static MCP directory metadata (`glama.json`, draft `server.json`), dedicated real-device benchmark archive (`docs/benchmarks.md`), de-identified cross-experiment JSONL evidence dataset with integrity verifier (`docs/benchmarks/v1/`), host-side two-finger `rotate` support in `/api/kvm/input` (`SerialHID.rotate` / `ManualControl`), isolated experimental Skydive WebRTC adapter (`tools/skydive/`, `skydive.command`), and rewritten bilingual Skydive technical guides (`docs/skydive.md`, `docs/skydive.zh-CN.md`).
- Adaptive light/dark engineering SVGs (`hero`, `hardware`, `architecture`), embedded real-device demo videos, and streamlined bilingual READMEs.

### Changed

- Unified project license to `GPL-3.0-or-later`.
- Split `voice.py` and `controller.py` into focused modules (`voice_audio.py`, `voice_turns.py`, `controller_call.py`), added `docs/architecture.md`, and enforced `ruff` in CI.
- Routed default Web Console input through frame-bound `/api/kvm/input` with separate Web/MCP ticket pools, live connection state badges, and `Esc` emergency stop.
- Added quadratic ease-out with end hold to firmware `gestureSwipe` (`ms >= 350`) to eliminate vertical list inertial overshoot.
- Restricted default run telemetry to allowlisted metadata on disk (raw screenshots, OCR text, and call transcripts stay in memory unless `SAVE_DEBUG_FRAMES=1`).

### Fixed

- Firmware CI/Pages FQBN now matches validated `USBMode=default,CDCOnBoot=cdc,FlashSize=4M,PSRAM=disabled,PartitionScheme=huge_app,FlashMode=dio`.
- Credential isolation for custom `OPENAI_GRID_BASE_URL` / Jev endpoints, config snapshots across live edits, non-blocking `stop()` ownership, strict `Host`/`Origin` loopback validation, and private per-user `/dev/shm/iphone-hub-<uid>` frame directory.
- Aligned host landscape orientation enums `(1, 2)` with firmware, enforced UTF-16 unit validation in Live typing, allowed repeated text across different tap fields, and prevented `ENOSPC` / shutdown hangs.

## [0.3.3] - 2026-12-17

### Added

- Opt-in Gemini Live vision with local video settling at 30 fps, conditional action batches and a drain of the previous turn before screen capture.
- Prebuilt ESP32-S3 firmware from CI, an `install.sh` installer and Web Quick Setup on loopback.

### Changed

- Moved local OCR dependencies into the optional `[ocr]` extra. The default vision backend remains `openai_ocr`.
- Extracted the Web Console's static assets and split `AgentLoop` into smaller modules.
- Reworked the English and Chinese READMEs with architecture, hardware support and demos.

## [0.3.2] - 2026-12-11

### Added

- Initial public release.
