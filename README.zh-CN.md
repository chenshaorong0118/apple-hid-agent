<h1 align="center">apple-hid-agent</h1>

<p align="center">
  iPhone 与 iPad 硬件 AI 智能体，免装 App、免越狱 · AirPlay + Gemini Live + MCP / Web KVM<br>
  单块 ESP32-S3 · <code>0x0D</code> 五指触控 · <code>0x10</code> 原生 UTF-16LE Unicode · 可选经典蓝牙 HFP 通话
</p>

<p align="center">
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml/badge.svg" alt="ESP32-S3 Firmware CI"></a>
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases"><img src="https://img.shields.io/github/v/release/chenshaorong0118/apple-hid-agent?label=Release" alt="Latest Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL%20v3-blue.svg" alt="AGPL-3.0-or-later"></a>
  <a href="https://doi.org/10.5281/zenodo.25009719"><img src="https://img.shields.io/badge/Zenodo-10.5281%2Fzenodo.25009719-0f6ab4.svg" alt="Zenodo DOI 10.5281/zenodo.25009719"></a>
  <a href="README.md"><img src="https://img.shields.io/badge/English-455a64.svg" alt="English"></a>
</p>

<p align="center"><a href="#comparison">架构对比</a> · <a href="#how-it-works">工作原理</a> · <a href="#minimal-hardware">最低硬件</a> · <a href="#quick-start">快速开始</a> · <a href="#benchmarks">真机实测</a> · <a href="#ecosystem">开源生态</a> · <a href="docs/hardware-and-protocol.md">硬件协议</a> · <a href="SECURITY.md">安全说明</a></p>

## 真机演示

<p align="center"><a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4"><img src="assets/demo-live-cover.jpg" width="620" alt="播放 Gemini Live 操控 iPhone 查天气的视频"></a></p>

- **[Gemini Live · 6.6 MB](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4)** · 一句话查伦敦天气和降雨时段。1× 原速未剪辑，无本地 OCR、无需开发者模式、无自动化横幅。
- **[功能实机演示 · 8.6 MB](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4)** · 包含双机原生五指触控（`0x0D`）、经典蓝牙 HFP 实时通话，以及通话中免剪贴板并发输入多语言文字与 Emoji（`0x10`）。

<p align="center"><a href="assets/ipad-notes-demo.jpg"><img src="assets/ipad-notes-demo.jpg" width="480" alt="iPad 备忘录中的多语言文字与 Emoji"></a><br><sub>iPad mini A17 Pro（横屏）：5 轮 · 22.5 s · 原生 UTF-16LE 直输多语种与 Emoji，零剪贴板改写</sub></p>

<a id="comparison"></a>

## 为什么选 `apple-hid-agent`？架构对比

下表比较三种典型控制路径，具体表现随工具和系统版本而异。

| 对比维度 | 软件通道（XCTest / WDA / CoreDevice） | 鼠标模拟硬件（单指鼠标 + 剪贴板 / 快捷指令） | **apple-hid-agent** |
| :--- | :--- | :--- | :--- |
| **设备配置** | 开发配对，常需开发者模式和签名测试程序 | 配对指针设备，配置辅助功能或快捷指令 | **免装 App、免越狱、无需开发者模式** |
| **屏幕表现** | 测试期间可能出现自动化横幅或屏幕变暗 | 可能显示指针，唤醒能力取决于配置 | **无 `Automation Running` 横幅或暗屏**；Home 可唤醒锁屏 |
| **触控底层** | 可用手势取决于驱动 | 单指针，常用相对位移 | **自研 `0x0D` 五指绝对坐标触控**（四方向同步，无需移动光标） |
| **中文 & Emoji** | 取决于驱动和焦点控件 | 粘贴改写剪贴板，或需配置快捷指令 | **自研 [`0x10` UTF-16LE](https://doi.org/10.5281/zenodo.25009719)** 绕过输入法，不碰剪贴板 |
| **语音通话** | 界面自动化需另接音频链路 | 鼠标不传输通话音频 | **可选经典蓝牙 HFP-HF** + PipeWire 隔离虚拟音频（额外声卡 ¥0） |
| **视觉闭环** | 通过驱动获取截图或界面快照 | 需另接视频源 | **对可变帧率（VFR）视频在本地逐帧判稳与探测**，MAD ≥ 12 拦截，按需接 Gemini Live / MCP |

<a id="how-it-works"></a>

## 工作原理

```mermaid
flowchart TD
  D["iPhone / iPad"]
  subgraph Eye["眼 · 本地可变帧率视频"]
    U["UxPlay · CPU 软解"] --> S["帧差 / 判稳 / 条件探测"]
    S --> G["KVM / MCP · 画面变化检查 (MAD ≥ 12)"]
  end
  subgraph Brain["脑 · 按需决策"]
    L["Gemini Live · MEDIA_RESOLUTION_MEDIUM<br/>取帧前排空旧消息 / 按序绑定最新帧"]
    F["Flash Grid / OpenAI + OCR (默认)"]
    M["MCP (Claude Code / Codex) / Web KVM"]
  end
  subgraph Hand["手 · 429 B 四合一 BLE HID"]
    A["Serial v2 · tagged ACK"] --> E["ESP32-S3"] --> H["0x0D 五指触控 / 0x10 Unicode<br/>0x07 键盘 / 0x0C Home"]
  end
  subgraph Voice["语音 · 可选"]
    B["Classic BT HFP-HF"] <--> P["PipeWire · 隔离虚拟输出"] <--> R["OpenAI Realtime + web_search"]
  end
  D -->|AirPlay| U
  S --> L
  S --> F
  G <--> M
  L --> A
  F --> A
  M --> A
  H -->|BLE| D
  D <--> B
```

- **双频视觉。** 本地逐帧判稳并探测屏幕条件。Live 取帧前先排空待处理消息，再按序将每轮决策绑定到最新 JPEG。Web KVM 和 MCP 在动作前复查画面，平均绝对差（MAD）≥ 12 时拦截动作，细微变化仍可能漏检。
- **一份 GATT 报告描述符。** 429 B 描述符直接承载绝对坐标触点和 UTF-16LE 码元，无需粘贴或模拟输入法按键。数字化仪支持五个触点，当前 MCP 多点工具仅开放双指捏合。
- **独立音频。** 主机充当手机的蓝牙免提耳机，PipeWire 将通话上下行与桌面音频隔离。主机已有兼容蓝牙即可省去额外音频硬件。

<a id="minimal-hardware"></a>

## 最低硬件与平台支持

| 层级 | 最低要求 | 已验证的参考配置 | 可移植方案（需另行验证） |
| --- | --- | --- | --- |
| 主机 / 计算 | Python 3.11+、USB，选型参考为 ≥ 1 GB 内存、2–4 核 CPU，**无需 GPU** | Linux · 备忘录任务启用 OCR 时峰值 RSS 为 428.5 MB，关闭 OCR 更轻量 | macOS 或 Windows，需替换 Linux 专用服务 |
| HID 执行器 | 支持 BLE 4.2 / 5.0+ 外设模式的 MCU、串口和 **429 B** GATT HID 报告描述符 | 约 4 美元的 ESP32-S3 · USB CDC，无需 PSRAM，4 MB 闪存足够 | ESP32-C3/C6 或 nRF52840，需移植固件 |
| 屏幕输入（眼） | 本地 JPEG/RGB 帧 | UxPlay + GStreamer · `-avdec -vsync no` · CPU 软解，无需 VA-API | 其他 AirPlay 接收器或 HDMI/USB 采集卡，需适配帧源 |
| 语音音频（可选） | 主机经典蓝牙支持 HFP-HF，额外硬件成本为零 | Linux · BlueZ + PipeWire + WirePlumber | 等效双向 HFP 路由，仅做屏控可省略 |

**低成本物料清单与验证范围**

- **预算估算** · 复用旧台式机或笔记本，加一块约 4 美元的 ESP32-S3。独立部署用 Linux 单板机加 ESP32-S3，合计约 20–35 美元。
- **验证范围** · [iPhone 与 iPad 真机实测](#benchmarks)使用 Linux + ESP32-S3。Mac 作为受控端、Windows 或 macOS 作为主机均未完成端到端验证。Windows 离线测试不覆盖 Linux 常驻服务。

<a id="quick-start"></a>

## 3 步快速开始

在装有 Python 3.11+、UxPlay 和 GStreamer 的 Linux 主机上安装轻量 MCP 环境，缺少 uv 时会自动安装。**手动 Web KVM 和 MCP 设备接口均无需模型 API Key。**

```sh
curl -fsSL https://raw.githubusercontent.com/chenshaorong0118/apple-hid-agent/main/install.sh | bash
cd ~/apple-hid-agent
```

已有仓库可在根目录运行 `bash install.sh`，需要本地 OCR 时加 `--with-ocr`。

### 第 1 步　连接开发板并投屏

刷写前，请确保主机软件和固件版本一致。

- **稳定版** — 以 `v0.3.3` 为例，在仓库中运行 `git switch --detach v0.3.3`，按该标签下的说明安装，再从 [v0.3.3 发布页](https://github.com/chenshaorong0118/apple-hid-agent/releases/tag/v0.3.3) 下载合并固件和 `SHA256SUMS.txt`。
- **跟随 `main`** — 上面的安装命令跟随 `main`，其中包含滚动减速收尾等较新的固件改动。运行 `git rev-parse HEAD` 查看提交 SHA，在 [固件工作流](https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml) 中找到相同 SHA 的 `build-esp32s3` 任务，下载并解压 `ihidcore-hub-esp32s3-firmware`，也可[从同一提交自行编译](docs/hardware-and-protocol.md)。

用 USB 数据线连接 4 MB ESP32-S3 参考板，停止服务并关闭串口监视器。使用下载的固件时，在合并固件和校验文件所在目录运行以下命令。

```sh
sha256sum -c SHA256SUMS.txt &&
esptool.py write_flash 0x0 ihidcore-hub-esp32s3-merged.bin
```

1. 在手机或平板的「设置 → 辅助功能 → 缩放」中开启缩放，保持 **1×**。进入蓝牙设置，配对 **iHIDCore-Hub**。
2. 主机和手机连入同一局域网。在主机运行 `bash scripts/uxplay-runner.sh`，保持终端开启。在手机「控制中心 → 屏幕镜像」选择 **iPhoneHub**。

### 第 2 步　打开浏览器试一次遥控

另开终端，在仓库根目录启动服务。安装脚本仅在缺少 `.env` 时复制 [.env.example](.env.example)。

```sh
uv run --no-sync hub serve
```

在主机打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。通过仅限本机回环访问的 **Quick Setup · 快速配置** 设置后端和 API Key，无需手改 `.env`，下次运行 AI 任务即生效。修改 `SERIAL_PORT` 后需重启服务。确认画面跟着手机变化，再点击预览里的「设置」，看看手机是否打开了设置页。有画面却点不动时，检查蓝牙配对和[串口权限](docs/hardware-and-protocol.md)。一块板只运行一个服务进程。

### 第 3 步　按需接入 AI 或通话

- **推荐 Gemini Live**。在快速配置中选择 `live` 并填写 `GEMINI_API_KEY`。另开终端运行 `uv run --no-sync hub run "打开设置"`。详见 [Live 配置与截图隐私](docs/gemini-live.md)。
- `openai_grid` 需要模型同时支持图片输入和通过 `tool_choice` 指定函数调用。即使选择网格或 Live 后端，通话自动拨号（`auto-dial`）目前仍使用本地 OCR。
- **OpenAI + 本地 OCR（默认不变）**。默认仍为 `VISION_BACKEND=openai_ocr`。填写 `OPENAI_API_KEY`，启动服务前运行 `uv sync --extra mcp --extra ocr`，也可用 `uv sync --extra all`。
- **Claude Code / Codex MCP**。保持服务运行，让客户端在仓库根目录启动 `uv run --no-sync hub mcp --transport stdio`。详见 [MCP 接入与权限](docs/mcp-kvm.md)。
- **经典蓝牙 HFP 通话**。将手机与 Linux 主机另行配对，按[音频指南](docs/hardware-and-protocol.md)配置经典蓝牙 HFP 和 OpenAI Realtime，取得对方同意后再通话。

<details>
<summary>CLI 与 MCP 速查</summary>

保持服务运行，在仓库根目录按需单独执行。最后两条用于 HFP 配对和接入已获同意、手动接通的电话。

```sh
uv run --no-sync hub status
uv run --no-sync hub run "打开设置"
uv run --no-sync hub mcp --transport stdio
uv run --no-sync hub bt pair
uv run --no-sync hub call --channel manual --audio bluetooth --brief "说明自己是 AI 并确认通话音质。"
```

使用 `mcpServers` 的客户端可按下例配置，替换为仓库绝对路径。客户端会自行启动 stdio。

```json
{
  "mcpServers": {
    "iphone-hub": {
      "command": "uv",
      "args": ["--directory", "/absolute/path/to/apple-hid-agent", "run", "--no-sync", "hub", "mcp", "--transport", "stdio"]
    }
  }
}
```

</details>

<a id="benchmarks"></a>

## 真机实测记录

每行对应一次历史运行，不能据此推算整体成功率。模拟测试不计入真机验收。

| 实测任务 / 时间线 | 设备 | 关键指标 | 结果 |
| :--- | :--- | :--- | :--- |
| **Settings → General → About（Gemini 4 Live MEDIUM · 5 轮连跑）** | iPhone（竖屏 · 零本地 OCR · 遮罩 KVM） | 5/5 通关 · 落地目标页 P50 **`6.71 s`**（最快 `6.10 s`）· 确认闭环 P50 **`7.94 s`**（最快 `7.00 s`） | **5/5 `done` · 0 重试** |
| [备忘录多语言 + Emoji](docs/benchmarks/2026-12-10/run-20261210-001443-ipad-notes.json) | iPad mini A17 Pro（横屏） | 5 轮 · **22.5 s** · 峰值 RSS 428.5 MB | `done` · 0 错误 |
| [设置 → 关于本机（Cloud Jev）](docs/benchmarks/2026-12-10/run-20261210-002525-ipad-jev-about.json) | iPad mini A17 Pro（横屏） | 5 轮 · **23.6 s** · Jev P50 **`428.8 ms`**（最低 `315.6 ms`，0 输出 token） | `done` · 0 错误 |
| [微信自动找人拨打语音](docs/benchmarks/2026-12-10/run-20261210-231148-wechat-dial-23s.json) | iPhone（竖屏） | 7 轮 · **23.7 s** · Jev P50 **`390.4 ms`** | `done` · 0 错误 |
| [全自动 AI 电话 + 3 次通话中实时搜索](docs/benchmarks/2026-12-10/call-20261211-001156-excavator-sales-3x-search.json) | iPhone（经典蓝牙 HFP） | 3 次 `web_search` · 自动挂断 | `ai_completed` |

[JSON 记录](docs/benchmarks/2026-12-10/) · [12 月 9 日工作日志](docs/archive/WORKLOG_2026-12-09.md) · [12 月 10 日工作日志](docs/archive/WORKLOG_2026-12-10.md) · [历史状态](docs/archive/STATUS.md)

<a id="ecosystem"></a>

## 底层技术支持与关联自研开源项目

以下自研开源项目涵盖 Apple BLE HID 协议和配套音频工具。

| 关联项目 | 技术职责 |
| :--- | :--- |
| [`ios-ble-hid-unicode`](https://github.com/chenshaorong0118/ios-ble-hid-unicode) | BLE HID `0x10` 原生 UTF-16LE Unicode / Emoji 输入（零 App / 零剪贴板 / 论文 [DOI `10.5281/zenodo.25009719`](https://doi.org/10.5281/zenodo.25009719)） |
| [`ios-ble-hid-multitouch`](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) | BLE HID `0x0D` 原生五指绝对坐标多点触控与四方向旋转映射 |
| [`ios-ble-hid-telephony`](https://github.com/chenshaorong0118/ios-ble-hid-telephony) | BLE HID `0x0B` 通话与 `0x0C` 系统控制协议探测与 iOS 兼容矩阵 |
| [`ios-ble-ancs`](https://github.com/chenshaorong0118/ios-ble-ancs) | 零依赖 NimBLE 2.x ANCS 通知/来电客户端，与 HID `0x10` 共存 |
| [`ios-ble-hid-bci`](https://github.com/chenshaorong0118/ios-ble-hid-bci) | ESP32-S3 双向 Apple BCI HID (`0x60`) 协议研究 |
| [`audio-use`](https://github.com/chenshaorong0118/audio-use) & [`audio-use-esp32`](https://github.com/audio-use/audio-use-esp32) | 跨平台 AI 实时语音通话底座、桌面原生抓音与独立 USB-C UAC 硬件固件 |
| [`voicebridge`](https://github.com/chenshaorong0118/voicebridge) | 零 API Key 48 kHz 原生 macOS 桌面语音桥 |

## 许可与引用

[Unicode 协议研究](https://doi.org/10.5281/zenodo.25009719) · [AGPL-3.0-or-later](LICENSE) · 单独商业授权请联系 @chenshaorong0118。

感谢 [LINUX DO 社区](https://linux.do/) 的开源交流与支持。
