# Gemini Live on a real iPhone

Use the Linux host, the paired BLE HID board and the existing UxPlay receiver. No companion app, jailbreak or Developer Mode is needed on the phone. The host sends the current screen as a JPEG on each decision turn over a task-scoped WebSocket. This is a sequence of observations, not a continuous 30 fps upload. The Live route does not run local OCR.

## Run a task

1. Follow the [hardware setup](hardware-and-protocol.md) and start the AirPlay mirror. Install vision in this checkout with `uv sync --locked --extra vision` (also add `--extra mcp` if you run the optional MCP server).
2. Keep a single `uv run --no-sync hub serve` process running on the same Linux host. An existing service owning the serial port can stay running. Check `uv run --no-sync hub status` for the mirror and BLE connection.
3. Provide `GEMINI_API_KEY` in the CLI environment or the local ignored `.env`. The account needs access to the configured Live model. Run from the project root in another terminal.

```sh
VISION_BACKEND=live uv run --no-sync hub run \
  "Open Weather and check whether I need an umbrella in London this Saturday from 3 to 6 pm. Do not add the city." \
  --precise-scroll --max-steps 32
```

This command controls a real device. Use a non-sensitive task and keep the screen free of private data. Google receives screenshots, the goal and recent results. Local run logs may contain typed text or screen content. Keep keys and runs out of Git. Stop the CLI with Ctrl+C.

## Behavior

- The CLI acquires a screen writer from the running hub and releases it when the task ends. Get a fresh frame after acquisition. The ticket belongs to that exact proposal even if a newer image is used for a safety check. A lost writer or uncertain acknowledgment stops input. Observe again before starting another task.
- After a tap, wait for the keyboard or plan from a fresh observation before typing. Enter after typing requires a separate checked observation. Replaying the acknowledged part of an interrupted batch stops the run. See [device control](control-api.md).
- `--precise-scroll` limits mostly vertical list swipes to 245 of 1000 normalized units and slows longer gestures. Horizontal swipes are unchanged. Omit it for normal scrolling.
- A validated single action can start before the turn ends. The next image waits for the previous turn boundary. Invalidated or conflicting calls and uncertain HID results stop the run. No automatic switch to Flash occurs.
- The proposal deadline is four seconds. When audio arrives before a tool call, the client allows up to another 1.5 seconds within that deadline. A timeout discards that session and requests a new observation from the same model, subject to retry limits. It never treats speech as input.
- Search field taps are tracked separately from keyboard buttons and results. The model must verify the visible outcome. Review the actual screen for high-stakes tasks.
- `LIVE_MODEL` defaults to `gemini-4-live`. The default screenshot backend is `flash_grid`. Select `live` explicitly; use `openai_grid` for a configured OpenAI-compatible screenshot endpoint. Phone calls keep their existing path.

## Offline checks

```sh
uv sync --locked --extra dev --extra mcp --extra vision
uv run --no-sync pytest -q tests/test_live_brain.py tests/test_live_recovery.py tests/test_fast_settle.py tests/test_conditional_batch.py tests/test_screen_freshness.py
```
