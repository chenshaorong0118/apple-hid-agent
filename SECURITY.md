# Security & Responsible Use Policy

## Intended Scope
`apple-hid-agent` is designed strictly for automating **your own** iPhone, iPad, or Mac hardware over local AirPlay, local USB/BLE HID (`iHIDCore-Hub`), and local Classic Bluetooth HFP.

## Privacy-by-Default Architecture
- **No Cloud Telemetry**: This software never phones home to any author-operated server. Screenshots, OCR results, and call audio are sent only to the API endpoint you explicitly configure in `.env` (`OPENAI_API_KEY` / `OPENAI_BASE_URL`).
- **Ephemeral Screen Buffer**: AirPlay frames are written as 3 rolling JPEGs under `/dev/shm/iphone-hub/` (RAM-backed tmpfs) and are only archived by explicit diagnostics or debug capture. Agent runs and calls save metadata by default. `SAVE_DEBUG_FRAMES=1` can store screenshots, OCR text and sensitive agent logs under `runs/` (git-ignored).
- **Network Binding**: Default `WEB_HOST=127.0.0.1` restricts the Web Console and REST API to localhost. When exposing remotely, bind only to a private overlay network (such as Tailscale or WireGuard) and never expose port `8765` directly to the public internet without authentication/TLS.
- **High-Risk Action Guard**: `SAFETY_CONFIRM=1` (enabled by default) blocks automated execution of payment, transfer, purchase, delete, and authorization prompts.
- **Zero-Echo Audio Isolation**: Classic Bluetooth HFP routing isolates phone audio into dedicated PipeWire virtual sinks (`iphone_hub_from_phone` / `iphone_hub_to_phone`) and unlinks host speakers/microphones to prevent unintended room capture or acoustic feedback.

## Responsible Use
- Obtain consent where required by local law before recording or using automated voice agents on phone calls.
- Never use this software to bypass third-party access controls, conduct unsolicited robocalling, or automate devices you do not own or have explicit authorization to control.

## Reporting Security Issues
Please open a GitHub Security Advisory (or private report) on this repository rather than posting sensitive exploit details or credentials in public issues.
