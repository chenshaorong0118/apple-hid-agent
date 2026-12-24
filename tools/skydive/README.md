# Skydive × iPhone Hub (`tools/skydive/`)

[Full Architecture & Walkthrough](../../docs/skydive.md) · [完整原理与实操说明](../../docs/skydive.zh-CN.md)

Experimental adapter bridging the unofficial [openai-skydive](https://github.com/kevinjosethomas/skydive) client (`0.1.2`) to `apple-hid-agent`'s loopback `/api/kvm/*` HTTP interface. Dependencies stay isolated in [`requirements.txt`](requirements.txt) and do not touch the core Hub environment.

> **Unofficial client & privacy notice:** Service availability, account access, and protocol behavior can change without notice. When a session starts, mirrored iPhone frames (and live microphone audio in `--voice` / `--remote-voice` modes) are transmitted to Skydive over WebRTC (using Cloudflare STUN). Always test on a clean screen with private notifications hidden, keep the Hub bound to `127.0.0.1`, and never paste session tokens into coding assistants.

Execution requires an updated daemon. The adapter acquires a screen writer for execution and releases it on exit. Use the original video frame ticket for each projected gesture, including a Home shortcut. Only an explicit wake can use the epoch alone. A lost writer, stale frame or uncertain reply stops the action. Never replay it. See [control and recovery](../../docs/control-api.md).

执行模式会独占屏幕写权限，退出时归还。投影手势按原视频帧取票，包含映射成 Home 的手势。只有显式唤醒能单独使用当前代次。控制权失效、画面过期或回执不明时停止操作，重新观察后再决定。

## Files

| File | Role |
| --- | --- |
| `../../skydive.command` | One-command launcher (`uv run --no-project --python 3.12`) with optional `IPHONE_HUB_SSH` loopback tunnel |
| `bridge.py` | Core Hub client, 6 fps H.264 `Source` (with 25 s mirror-stall hold frames and ticket invalidation), `Bridge` action dispatcher, and interactive/text CLI |
| `phone_controls.py` | Shared gesture/shortcut contract (`h/s/b/e/d`, `i/o` zoom, `r/l` rotate) between model context and local dispatcher |
| `rtc_path.py` | `RTCBundlePolicy.BALANCED` WebRTC config and RFC 6598 (`100.64.0.0/10`) ICE address filter |
| `native_voice.py` | Linux ALSA microphone (`arecord`, 16 kHz mono PCM) → WebRTC Opus `AudioInput` (`SKYDIVE_MIC`, default `default`) |
| `live.py` | Native real-time voice + mirrored video bridge (`--voice`, the setup filmed in the voice map-rotation demo) |
| `linux_live.py` | Split architecture: keep login tokens and single SDP exchange on the control machine, run media + mic + Hub locally on Linux (`--remote-voice`) |
| `verify.py` | Offline end-to-end test against a spawned mock Hub + `TimedH264Encoder` (tap, swipe, scroll, Unicode type, home, shortcuts, pinch, aspect-corrected rotate, bounds, replay rejection) |
| `verify_bundle.py` | Offline local aiortc loopback test (`MAX_BUNDLE` failure reproduction, `BALANCED` video + click ACK, native Opus + H.264 + >7 s mirror outage recovery) |

## Quick start

Run from the repository root with [uv](https://docs.astral.sh/uv/) installed:

```bash
# 1. Offline verification first (no login, no cloud, no real phone)
./skydive.command --offline-test

# 2. Verify local Hub readiness (or export IPHONE_HUB_SSH=<ssh-alias> for a remote Linux Hub)
./skydive.command --check

# 3. Sign in once with the third-party client
./skydive.command --login

# 4a. Text task (interactive: press 1 for live input, Enter for observe-only, then type YES)
./skydive.command

# 4b. Native real-time voice + video (Linux ALSA mic -> Opus, iPhone AirPlay -> H.264)
SKYDIVE_MIC=default ./skydive.command --voice --seconds 30
```

| Need | Command from repository root |
| --- | --- |
| Read-only readiness probe | `./skydive.command --check` |
| Observe-only single task | `./skydive.command --task "Describe the current screen"` |
| Execute a text task (5–30 s) | `./skydive.command --execute --seconds 25 --task "Open Settings and check General"` |
| Native real-time voice control (5–120 s) | `./skydive.command --voice --seconds 30` |
| Split signaling (local) + Linux media host | `IPHONE_HUB_SSH=my-hub ./skydive.command --remote-voice --seconds 30` |
| Hub emergency stop (local or active tunnel) | `IPHONE_HUB_SSH="" ./skydive.command --stop` (or press `Esc` in Web KVM) |
| Hub emergency stop (from control host during `--remote-voice`) | `IPHONE_HUB_SSH=my-hub ./skydive.command --stop` (opens a temporary SSH tunnel because `--remote-voice` creates none) |
| Check account / remove saved token | `./skydive.command --account` / `./skydive.command --logout` |
| Offline regression suite | `./skydive.command --offline-test` |

### Split signaling + Linux media host (`--remote-voice`)

When your Skydive browser login lives on a laptop/Mac while AirPlay, ESP32-S3, and the USB microphone live on a Linux box:

1. Copy `tools/skydive/*.py` and `tools/skydive/requirements.txt` to `~/skydive-phone` on the Linux host (or set `SKYDIVE_REMOTE_DIR`), and install `requirements.txt` into `~/skydive-phone/.venv` (Python 3.12).
2. Confirm the Linux Hub runs on `127.0.0.1:8765` and `arecord -D "${SKYDIVE_MIC:-default}" ...` captures audio.
3. On the control machine (already signed in with `--login`), run:

```bash
export IPHONE_HUB_SSH=my-linux-hub
# Optional: export SKYDIVE_MIC=plughw:CARD=Device,DEV=0
./skydive.command --remote-voice --seconds 30
```

Only one SDP offer/answer crosses SSH; login tokens stay on the control machine, while H.264 video, Opus audio, WebRTC media, and Hub HTTP calls stay on Linux.

---

## 中文简明用法

本目录为隔离的实验性 Skydive 适配器，依赖锁定在 `requirements.txt`，不会改动主仓环境。先用 `./skydive.command --offline-test` 在本机离线跑通模拟 Hub 和本地 WebRTC 回环测试，再按需连真机：

- **只查状态不联网**：`./skydive.command --check`（若 Hub 在远程 Linux，先设置可信免密别名 `export IPHONE_HUB_SSH=my-hub`）
- **独立登录 / 登出**：`./skydive.command --login` / `--account` / `--logout`
- **交互文本任务**：`./skydive.command`（按 `1` 允许真机执行，回车仅观察，输入 `YES` 确认；最长 30 秒，超时即停不自动重试）
- **原生实时语音控机（片中同款）**：`SKYDIVE_MIC=default ./skydive.command --voice --seconds 30`（Linux `arecord` 16 kHz 单声道直推 Opus + iPhone 镜像 H.264，看到 `LIVE` 后直接说话，默认 30 秒，最高 120 秒）
- **分机模式（控制机保令牌，Linux 跑媒体与麦）**：把本目录 `.py` 和 `requirements.txt` 放到 Linux 的 `~/skydive-phone` 并用 Python 3.12 `.venv` 装好依赖后，在控制机运行 `IPHONE_HUB_SSH=my-hub ./skydive.command --remote-voice --seconds 30`
- **全局急停**：本机或已有活跃 8765 转发隧道时在另一终端运行 `IPHONE_HUB_SSH="" ./skydive.command --stop`；若运行的是不建本地隧道的 `--remote-voice` 分机模式，保留 `IPHONE_HUB_SSH=my-hub ./skydive.command --stop`（或在 Web KVM 按 `Esc`）。急停无法撤回已发出的动作，涉及敏感或结果不明的操作请务必先核对真机屏幕。
