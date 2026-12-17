# apple-hid-agent

[English](README.md) · [硬件与串口协议](docs/hardware-and-protocol.md) · [安全说明](SECURITY.md)

用浏览器或 AI 客户端控制 iPhone 和 iPad，**手机零 App，免越狱**。AirPlay 负责投屏，一块 ESP32-S3 通过蓝牙发送原生五指触控（`0x0D`）和 Unicode 文字（`0x10`），无需改写剪贴板。需要通话时，再单独连接主机的蓝牙 HFP。

## 3 步快速开始

在装有 Python 3.11+、UxPlay 和 GStreamer 的 Linux 主机上安装轻量 MCP 环境，缺少 uv 时会自动安装。**先试手动遥控，全程无需 API Key。**

~~~sh
curl -fsSL https://raw.githubusercontent.com/chenshaorong0118/apple-hid-agent/main/install.sh | bash
cd ~/apple-hid-agent
~~~

已有仓库可在根目录运行 `bash install.sh`，需要本地 OCR 时加 `--with-ocr`。

### 第 1 步　连接开发板并投屏

1. 用 USB 数据线连接 ESP32-S3。参考板可从 [GitHub Releases](https://github.com/chenshaorong0118/apple-hid-agent/releases) 下载合并固件，运行 `esptool.py write_flash 0x0 ihidcore-hub-esp32s3-merged.bin`。板型参数及 Arduino IDE 编译方法见[刷机指南](docs/hardware-and-protocol.md)。
2. 在手机或平板的「设置 → 辅助功能 → 缩放」中开启缩放，保持 **1×**。进入蓝牙设置，配对 **iHIDCore-Hub**。
3. 主机和手机连入同一局域网。在主机运行 `bash scripts/uxplay-runner.sh`，保持终端开启。在手机「控制中心 → 屏幕镜像」选择 **iPhoneHub**。

### 第 2 步　打开浏览器试一次遥控

另开终端，在仓库根目录启动服务。安装脚本仅在缺少 `.env` 时复制 [.env.example](.env.example)。

```sh
uv run --no-sync hub serve
```

在主机打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。通过 **Quick Setup · 快速配置** 设置后端和 API Key，无需手改 `.env`，下次运行 AI 任务即生效。修改 `SERIAL_PORT` 后需重启服务。确认画面跟着手机变化，再点击预览里的「设置」，看看手机是否打开了设置页。有画面却点不动时，检查蓝牙配对和[串口权限](docs/hardware-and-protocol.md)。一块板只运行一个服务进程。

### 第 3 步　按需接入 AI 或通话

- **推荐 Gemini Live**。在快速配置中选择 `live` 并填写 `GEMINI_API_KEY`。另开终端运行 `uv run --no-sync hub run "打开设置"`。详见 [Live 配置与截图隐私](docs/gemini-live.md)。
- **原有 OpenAI + 本地 OCR**。默认仍为 `VISION_BACKEND=openai_ocr`。填写 `OPENAI_API_KEY`，启动服务前运行 `uv sync --extra mcp --extra ocr`，也可用 `uv sync --extra all`。
- **Claude Code 或 Codex**。保持服务运行，让客户端在仓库根目录启动 `uv run --no-sync hub mcp --transport stdio`。详见 [MCP 接入与权限](docs/mcp-kvm.md)。
- **蓝牙通话**。将手机与 Linux 主机另行配对，按[音频指南](docs/hardware-and-protocol.md)配置经典蓝牙 HFP 和 OpenAI Realtime，取得对方同意后再通话。

## 硬件兼容概览

| 组件 | 参考配置 | 适用范围 |
| --- | --- | --- |
| 目标设备 | iPhone 或 iPad | 真机记录见下表，Mac 尚无同等端到端验收记录 |
| 主机 | Linux、Python 3.11+、USB | Windows 离线测试不覆盖 Linux 常驻服务 |
| 输入 | 支持 USB CDC 和 BLE HID 的 ESP32-S3 | 换用其他芯片需移植和验证 |
| 投屏 | UxPlay 和 GStreamer | 支持 CPU 软解，无需独立显卡 |
| 通话 | 经典蓝牙、BlueZ、PipeWire 和 WirePlumber | 只做屏控可省略 |

## 真机实测记录

每行对应一次历史运行，不能据此推算整体成功率。模拟测试不计入真机验收。

| 实测任务 / 时间线 | 设备 | 关键指标 | 结果 |
| :--- | :--- | :--- | :--- |
| **Settings → General → About（Gemini 4 Live MEDIUM · 5 轮连跑）** | iPhone（竖屏 · 零本地 OCR · 遮罩 KVM） | 5/5 通关 · 落地目标页 P50 **`6.71 s`**（最快 `6.10 s`）· 确认闭环 P50 **`7.94 s`**（最快 `7.00 s`） | **5/5 `done` · 0 重试** |
| [备忘录多语言 + Emoji](docs/benchmarks/2026-12-10/run-20261210-001443-ipad-notes.json) | iPad mini A17 Pro（横屏） | 5 轮 · **22.5 s** · 峰值 RSS 428.5 MB | `done` · 0 错误 |
| [设置 → 关于本机（Cloud Jev）](docs/benchmarks/2026-12-10/run-20261210-002525-ipad-jev-about.json) | iPad mini A17 Pro（横屏） | 5 轮 · **23.6 s** · Jev P50 **`428.8 ms`**（最低 `315.6 ms`，0 输出 token） | `done` · 0 错误 |
| [微信自动找人拨打语音](docs/benchmarks/2026-12-10/run-20261210-231148-wechat-dial-23s.json) | iPhone（竖屏） | 7 轮 · **23.7 s** · Jev P50 **`390.4 ms`** | `done` · 0 错误 |
| [全自动 AI 电话 + 3 次通话中实时搜索](docs/benchmarks/2026-12-10/call-20261211-001156-excavator-sales-3x-search.json) | iPhone（经典蓝牙 HFP） | 3 次 `web_search` · 自动挂断 | `ai_completed` |

**真机演示视频：**
- **Gemini Live 视频流实时操控真机（1× 原速无加速 · 一句话查伦敦天气并定位降水时段）：** [观看 / 下载（6.6 MB）](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4)
- **Give AI Hands v2.1（双机五指合奏 + 通话中并发多语言 Unicode 输入）：** [720p 高清版（9.7 MB）](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-720p.mp4) · [网页极速版（8.6 MB）](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4)

[演示截图](assets/ipad-notes-demo.jpg) · [JSON 记录](docs/benchmarks/2026-12-10/) · [12 月 9 日工作日志](docs/archive/WORKLOG_2026-12-09.md) · [12 月 10 日工作日志](docs/archive/WORKLOG_2026-12-10.md) · [历史状态](docs/archive/STATUS.md)

## 底层技术支持与关联自研开源项目

本项目底层协议与控制底座均为自研开源实现（非套壳 WDA / XCTest），由以下协议研究与生态项目共同支撑：

| 关联项目 | 技术职责 |
| :--- | :--- |
| [`ios-ble-hid-unicode`](https://github.com/chenshaorong0118/ios-ble-hid-unicode) | BLE HID `0x10` 原生 UTF-16LE Unicode / Emoji 输入（零 App / 零剪贴板 / 论文 [DOI `10.5281/zenodo.25009719`](https://doi.org/10.5281/zenodo.25009719)） |
| [`ios-ble-hid-multitouch`](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) | BLE HID `0x0D` 原生五指绝对坐标多点触控与四方向旋转映射 |
| [`ios-ble-hid-telephony`](https://github.com/chenshaorong0118/ios-ble-hid-telephony) | BLE HID `0x0B` 通话与 `0x0C` 系统控制协议探测与 iOS 兼容矩阵 |
| [`ios-ble-ancs`](https://github.com/chenshaorong0118/ios-ble-ancs) | 零依赖 NimBLE 2.x ANCS 通知/来电客户端，与 HID `0x10` 共存 |
| [`ios-ble-hid-bci`](https://github.com/chenshaorong0118/ios-ble-hid-bci) | ESP32-S3 双向 Apple BCI HID (`0x60`) 协议研究 |
| [`audio-use`](https://github.com/chenshaorong0118/audio-use) & [`audio-use-esp32`](https://github.com/audio-use/audio-use-esp32) | 跨平台 AI 实时语音通话底座、桌面原生抓音与独立 USB-C UAC 硬件固件 |
| [`voicebridge`](https://github.com/chenshaorong0118/voicebridge) | 零 API Key 48 kHz 原生 macOS 桌面语音桥 |

[Unicode 协议研究](https://doi.org/10.5281/zenodo.25009719) · [AGPL-3.0-or-later](LICENSE) · 单独商业授权请联系 @chenshaorong0118。

社区认可与致谢：感谢 [LINUX DO 社区](https://linux.do/) 的开源交流与支持。
