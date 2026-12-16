# 单电脑安装 / One-computer setup

**手动控制先跑通，再决定要不要加 AI 或通话。** 本机蓝牙 HID 目前是实验功能。三套驱动尚未完成 iPhone 真机配对验证。电脑能连接蓝牙耳机，并不代表它也能作为 HID 外设。系统可能禁止发布 HID 服务，遇到这种情况请使用串口板。

| 需求 | 配置 | 需要的 Key |
| --- | --- | --- |
| 网页手控、CLI 点按、MCP 工具 | 保持模型配置为空，MCP 需安装 mcp extra | Hub 不要求模型 Key，MCP 客户端自行选模型 |
| 原有 OpenAI + OCR 自动操作 | `VISION_BACKEND=openai_ocr`（默认） | `OPENAI_API_KEY` |
| Gemini Live 自动操作 | `VISION_BACKEND=live` | 有 Live 权限的 `GEMINI_API_KEY` |
| Linux 蓝牙通话 | 加装 HFP，实时 AI 通话另需 OpenAI | HFP 配对无需 Key |

## 只用电脑蓝牙试跑

1. 安装 Python 3.12、uv、UxPlay 和相应的 GStreamer 插件。在仓库根目录运行 `uv sync --locked --extra host-hid --extra mcp`。新用户复制一份 `.env.example` 为 `.env`，保留已有用户配置。后续使用 `uv run --no-sync` 避免移除可选依赖。
2. 在 `.env` 设置 `HID_BACKEND=host`、`WEB_HOST=127.0.0.1`，首次留空 `HID_PEER`。只在自己信任的环境启动蓝牙广播。禁止使用 `--direct`。
3. 按下表启动服务。手机开启「辅助功能 → 缩放」并保持 1×，选择屏幕镜像，在蓝牙设置配对 Hub HID 或系统显示的主机名。确认两端的配对提示。
4. 另开终端执行 `uv run --no-sync hub status --json`。首次未就绪会返回非零退出码。仅在确认只有目标手机连接时，复制 `hid.candidates` 中的指纹到 `HID_PEER`，重启服务并重新连接。没有指纹或来源不明就停下。指纹用于选择设备，无法代替系统的配对认证。
5. 查看 `hid.reports`。1 是触控，2 是 Home，3 是键盘，4 是 Unicode。确认 `ready` 后打开 http://127.0.0.1:8765/ 手动测试。不要在敏感输入框里试。系统接收了蓝牙通知也不保证手机执行成功。

| 系统 | 启动方式 | 限制 |
| --- | --- | --- |
| Linux | 安装 BlueZ，用 `bash scripts/install-linux.sh` 启动。修改配置后运行 `systemctl --user restart iphone-hub-web` | 需要一个已开启且支持 GATT 和广播的适配器，系统需有配对代理。BlueZ 广播通知无法逐设备寻址，仅允许一个已配对设备连接，请在独占适配器上测试 |
| macOS | `uv run --no-sync hub serve` 负责启动 UxPlay | 允许蓝牙访问，避免同名 AirPlay 接收器 |
| Windows | 先单独启动 UxPlay，再运行 `uv run --no-sync hub serve` | 只采集 UxPlay 的 AirPlay Video Stream 窗口，不能最小化。系统或驱动可能保留 HID 服务 |

串口板用户保持 `HID_BACKEND=serial` 并填写 `SERIAL_PORT`。本机模式失败不会自动切到串口板。桌面端需要在启动服务前填好模型配置，再执行 `hub run`。Linux 的 [Live 命令](gemini-live.md) 支持额外的 `--precise-scroll`。

## 选装 HFP

只有 Linux 需要蓝牙通话时才执行 `bash scripts/install-linux.sh --with-hfp`。这会安装项目的两份音频配置并重启 PipeWire 和 WirePlumber，当前音频会短暂中断。默认 `HFP_ENABLED=auto` 识别已有配置。设为 `0` 后重启 Hub 即可关闭集成，系统音频配置会保留。仅在自行完成音频配置后才设为 `1`。同时使用 HFP 和 HID 的能力取决于适配器，冲突时可以让串口板负责 HID。

## English quick start

Manual Web, CLI and MCP control need no model key. Choose OpenAI OCR or Gemini Live explicitly for automation. The existing serial board remains the default. Host BLE HID is experimental on all three platforms, pending physical iPhone pairing tests. Some operating systems reserve the HID service.

1. Install UxPlay and GStreamer. Run `uv sync --locked --extra host-hid --extra mcp`. Set `HID_BACKEND=host` in a local .env with a loopback listener and an empty `HID_PEER`.
2. On Linux use `bash scripts/install-linux.sh` with a dedicated BlueZ adapter and pairing agent. On macOS run `uv run --no-sync hub serve`. On Windows launch UxPlay first, keep its video window visible and run the same command.
3. Enable Zoom at 1× on the iPhone, mirror its screen and pair with Hub HID or the host name. Verify the only connected device is yours. Copy the sole fingerprint in `hid.candidates` from `uv run --no-sync hub status --json` into `HID_PEER`, restart the hub and reconnect. Test manual input on a non-sensitive screen. BlueZ notifications are shared, so keep other devices disconnected.
4. For optional Linux calls, `bash scripts/install-linux.sh --with-hfp` installs audio configuration and restarts PipeWire and WirePlumber. Existing installations are detected automatically. Set `HFP_ENABLED=0` and restart the hub to disable its integration without removing system files.
