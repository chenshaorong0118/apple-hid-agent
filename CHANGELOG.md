# Changelog

## [Unreleased]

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
