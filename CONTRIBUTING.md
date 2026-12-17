# Contributing

See the [English README](README.md) or [中文说明](README.zh-CN.md) for hardware setup. Use only devices you own or have permission to control.

See the [architecture map](docs/architecture.md) for module responsibilities and safety checks.

## Development

Use Python 3.11 or newer, uv and Node.js. For MCP development without local OCR, run `uv sync --extra dev --extra mcp`. For the full test suite, include both MCP and OCR.

```sh
uv sync --extra dev --extra all
uv run --no-sync ruff check src tests
uv run --no-sync pytest
node --test tests/*.cjs
```

## Pull requests

- Keep each change focused. Describe the problem, what changed and how you verified it. Link the issue if there is one.
- Add a regression test for a bug fix. Update both READMEs when setup or user-facing behavior changes.
- Report skipped checks and distinguish simulated results from real-device observations.

## Hardware validation

Changes to any of these files require real-device validation.

- `firmware/ihidcore_hub/ihidcore_hub.ino`
- `src/iphone_hub/hid.py`
- `tests/test_hid_serial.py`

Include the board, firmware revision, host OS, device model and iOS or iPadOS version. Describe the USB serial and BLE pairing checks, the inputs you exercised and what appeared on the device.

Keep credentials, `.env`, `runs/`, private screenshots, serial numbers and Wi-Fi names out of issues and pull requests. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).
