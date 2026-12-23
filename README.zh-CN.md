<h1 align="center">apple-hid-agent</h1>

<p align="center">
  <strong>给任意 AI 一双真实操控 iPhone / iPad 的手 —— 免装 iOS App、免越狱、免辅助触控悬浮球</strong><br>
  AirPlay 视觉 · <code>0x0D</code> 五指绝对触控 · <code>0x10</code> 原生 UTF-16LE Unicode · 实时蓝牙通话 · MCP &amp; Web KVM
</p>

<p align="center">
  <a href="https://chenshaorong0118.github.io/apple-hid-agent/"><img src="https://img.shields.io/badge/⚡_浏览器一键刷机-ESP32--S3-0ea5e9?style=for-the-badge" alt="ESP32-S3 浏览器一键刷机"></a>
  <a href="#quick-start"><img src="https://img.shields.io/badge/3_步快速开始-Quick_Start-10b981?style=for-the-badge" alt="3 步快速开始"></a>
  <a href="README.md"><img src="https://img.shields.io/badge/English-README-455a64?style=for-the-badge" alt="English"></a>
</p>

<p align="center">
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml/badge.svg" alt="ESP32-S3 Firmware CI"></a>
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases"><img src="https://img.shields.io/github/v/release/chenshaorong0118/apple-hid-agent?label=Release" alt="Latest Release"></a>
  <a href="https://doi.org/10.5281/zenodo.25009719"><img src="https://img.shields.io/badge/Zenodo-10.5281%2Fzenodo.25009719-0f6ab4.svg" alt="Zenodo DOI 10.5281/zenodo.25009719"></a>
</p>

<p align="center"><a href="#demos">直观演示</a> · <a href="#comparison">架构对比</a> · <a href="#how-it-works">工作原理</a> · <a href="#minimal-hardware">最低硬件</a> · <a href="#quick-start">快速开始</a> · <a href="#benchmarks">真机实测</a> · <a href="#ecosystem">开源生态</a> · <a href="docs/hardware-and-protocol.md">硬件协议</a> · <a href="SECURITY.md">安全说明</a></p>

<a id="demos"></a>

## 直观演示

<table>
  <tr>
    <td width="33%" align="center" valign="top">
      <a href="https://chenshaorong0118.github.io/apple-hid-agent/"><img src="assets/demo-concept-box.gif" width="100%" alt="概念动画：独立硬件桥接与零剪贴板多语种直输"></a>
      <br><strong>免 App · 免辅助触控</strong><br>
      <sub><em>概念演示动画</em> · 支持 <strong>约 ¥30 ESP32-S3</strong>（网页一键刷机）或独立 Linux 小盒子</sub>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4"><img src="assets/demo-live-weather.gif" width="100%" alt="真机 1 倍速 Gemini Live 查伦敦天气"></a>
      <br><strong>真机实录 (1×) · Gemini Live</strong><br>
      <sub>1× 原速无剪辑真机实拍 · 零本地 OCR 查伦敦降雨时段 · <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4">完整 6.6 MB 视频</a></sub>
    </td>
    <td width="33%" align="center" valign="top">
      <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4"><img src="assets/demo-multitouch-call.gif" width="100%" alt="真机双设备五指蓝牙弹琴与通话中多语言直输"></a>
      <br><strong>真机实录 (1×) · 五指 + 通话</strong><br>
      <sub>双机 <code>0x0D</code> 蓝牙五指合奏 + 实时通话中 <code>0x10</code> 并发直输 6 国文字 · <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4">完整 8.6 MB 视频</a></sub>
    </td>
  </tr>
</table>

<p align="center"><a href="assets/ipad-notes-demo.jpg"><img src="assets/ipad-notes-demo.jpg" width="480" alt="iPad 备忘录中的多语言文字与 Emoji"></a><br><sub>真实 iPad mini A17 Pro（横屏）：5 轮 · 22.5 s · 原生 UTF-16LE 直输多语种与 Emoji，零剪贴板改写</sub></p>

<a id="comparison"></a>

## 为什么选 `apple-hid-agent`？架构对比

市面上大多数 iPhone AI 操控方案，要么强依赖 **Mac + Xcode + 开发者模式**（顶栏常驻 `Automation Running` 横幅且变暗屏幕），要么靠 **AssistiveTouch 单指鼠标 + 覆写剪贴板**。`apple-hid-agent` 直接在 BLE HID 协议层实现苹果原生多指与 Unicode 直输。

| 对比维度 | 软件通道（XCTest / WDA / CoreDevice） | 鼠标模拟硬件（单指鼠标 + 剪贴板 / 快捷指令） | **apple-hid-agent** |
| :--- | :--- | :--- | :--- |
| **设备配置** | 开发配对，常需开发者模式和签名测试程序 | 配对指针设备，开启辅助触控或快捷指令 | **免装 App、免越狱、免悬浮球、无需开发者模式** |
| **屏幕表现** | 测试期间出现自动化横幅或屏幕变暗 | 屏幕常驻指针光标，唤醒受限 | **原生干净画面**；Consumer Home 可直接唤醒锁屏 |
| **触控底层** | 可用手势受限于驱动 | 单指针相对位移，需要慢速移动光标 | **自研 `0x0D` 五指绝对坐标触控**（四方向同步，指哪打哪） |
| **中文 & Emoji** | 取决于驱动与输入框 | 粘贴覆写剪贴板，或绕道快捷指令 | **自研 [`0x10` UTF-16LE](https://doi.org/10.5281/zenodo.25009719)** 绕过输入法，零剪贴板污染 |
| **语音通话** | 界面自动化无音频链路 | 鼠标不传输通话音频 | **可选经典蓝牙 HFP-HF** + PipeWire 隔离虚拟声卡（额外硬件 ¥0） |
| **AI 与控制** | 往往锁死单一 App 或厂商 | 常需配套手机 App 驻留后台 | **标准 17 工具 MCP Server**（Claude Code / Codex / OpenClaw）+ **帧绑定 Web KVM** + **Gemini Live / OpenAI / Ollama** |

<a id="how-it-works"></a>

## 工作原理

```mermaid
flowchart TD
  D["iPhone / iPad"]
  subgraph Eye["眼 · 本地可变帧率视频"]
    U["UxPlay · CPU 软解"] --> S["帧差 / 判稳 / 静止后新帧像素复核"]
    S --> G["KVM / MCP · 画面变化护栏 (MAD ≥ 12)"]
  end
  subgraph Brain["脑 · 任意接入外部 AI"]
    L["Gemini Live · MEDIA_RESOLUTION_MEDIUM<br/>取帧前排空旧消息 / 按序绑定最新帧"]
    F["Flash Grid / OpenAI Grid (Ollama/vLLM) / OCR"]
    M["MCP (Claude Code / Codex / OpenClaw) / Web KVM"]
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

- **双频视觉 + 严格护栏。** 本地逐帧判稳、识别动态背景（`ambient_motion`）并支持静止页恢复后的纯像素新帧复核。Web KVM 与 MCP 为每次输入绑定新鲜帧票据，画面突变（MAD ≥ 12）自动拦停。
- **一份 429 B GATT 报告描述符。** 绝对坐标多指触控（`0x0D`）与原生 UTF-16LE Unicode（`0x10`）合一，文字直接落入焦点输入框，不碰剪贴板也不依赖输入法。
- **可插拔的物理身体节点。** 既可用内置闭环（Gemini Live / Flash Grid / OpenAI / 本地 Ollama），也可直接通过标准 MCP 交给 Claude Code、Codex 或 OpenClaw 接管。

<a id="minimal-hardware"></a>

## 最低硬件与平台支持

| 层级 | 最低要求 | 已验证的参考配置 | 可移植方案（需另行验证） |
| --- | --- | --- | --- |
| 主机 / 计算 | Python 3.11+、USB，建议 ≥ 1 GB 内存、2–4 核 CPU，**无需 GPU** | Linux · 备忘录任务启用 OCR 峰值 RSS 428.5 MB，无 OCR 更轻 | 百元级 ARM Linux 开发板 / 约 $20 独立电视盒子（板载 BLE 单盒方案已在私有环境验证，公开主干参考仍以 Linux + ESP32-S3 为准），或 macOS/Windows 适配 |
| HID 执行器 | 支持 BLE 4.2 / 5.0+ 外设模式的 MCU、串口与 **429 B** GATT HID 描述符 | **约 $4 ESP32-S3** · TinyUSB CDCOnBoot，0 PSRAM，4 MB 闪存 | ESP32-C3/C6 或 nRF52840（需移植固件） |
| 屏幕输入（眼） | 本地 JPEG/RGB 帧 | UxPlay + GStreamer · `-avdec -vsync no` · CPU 软解，无需 VA-API | 其他 AirPlay 接收器或 HDMI/USB 采集卡 |
| 语音音频（可选） | 主机经典蓝牙支持 HFP-HF，额外硬件 ¥0 | Linux · BlueZ + PipeWire + WirePlumber | 等效双向 HFP 路由，仅做屏控可省略 |

- **预算估算** · 复用旧电脑/笔记本 + 一块 **约 ¥30（$4）ESP32-S3**，或用 **约 ¥150–250（$20–35）** 打造独立运行的 Linux 小主机。
- **Mac + OpenAI Skydive 用户？** 欢迎看配套原生 macOS 透明触控层项目 [`skydive-iphone-ipad`](https://github.com/chenshaorong0118/skydive-iphone-ipad)。

<a id="quick-start"></a>

## 3 步快速开始

在装有 Python 3.11+、UxPlay 和 GStreamer 的 Linux 主机上安装轻量 MCP 环境（缺少 `uv` 自动安装）。**手动 Web KVM 与 MCP 设备接口均无需任何模型 API Key。**

```sh
curl -fsSL https://raw.githubusercontent.com/chenshaorong0118/apple-hid-agent/main/install.sh | bash
cd ~/apple-hid-agent
```

已有仓库可在根目录运行 `bash install.sh`，需要本地 OCR 时加 `--with-ocr`。

### 第 1 步　浏览器一键刷机并开启投屏

- **⚡ 网页一键刷机（推荐）** — 用 USB 数据线连接带**原生 USB-OTG 口**的 4 MB+ ESP32-S3，在桌面版 Chrome 或 Edge 打开 **[ESP32-S3 在线刷机页](https://chenshaorong0118.github.io/apple-hid-agent/)**，点击 **连接并一键刷入** 即可完成（与 `main` 同步自动编译，已启用 `USBMode=default,CDCOnBoot=cdc,FlashSize=4M,FlashMode=dio`）。
- **命令行 / 稳定版备用** — 也可从 [Releases](https://github.com/chenshaorong0118/apple-hid-agent/releases)（或 `main` 最新 [固件工作流](https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml) Artifact）下载 `ihidcore-hub-esp32s3-merged.bin` 与 `SHA256SUMS.txt` 离线刷写：

```sh
sha256sum -c SHA256SUMS.txt &&
esptool.py write_flash 0x0 ihidcore-hub-esp32s3-merged.bin
```

1. 拔插一次 USB 重启开发板。在手机或平板的「设置 → 辅助功能 → 缩放」开启缩放并保持 **1×**（无需辅助触控），蓝牙配对 **iHIDCore-Hub**。
2. 同局域网下在主机运行 `bash scripts/uxplay-runner.sh`，手机「控制中心 → 屏幕镜像」选 **iPhoneHub**。

### 第 2 步　打开 Web KVM 试一次遥控

```sh
uv run --no-sync hub serve
```

在主机浏览器打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)。通过仅限本机回环访问的 **Quick Setup · 快速配置** 填写模型与 API Key，无需手改 `.env`。确认预览画面随手机变化，点一次屏幕图标验证触控；控制台页面聚焦且非输入法组字状态时，按 `Esc` 可触发急停（停止自动化并撤销手控票据，默认不挂断正在进行的电话）。

### 第 3 步　按需接入 AI 或实时通话

- **Gemini Live（推荐快轨）** — 在快速配置选择 `live` 并填入 `GEMINI_API_KEY`，运行 `uv run --no-sync hub run "打开设置"`；可选 `LIVE_GRID_RECOVERY=1` 开启握手预热与单步网格降级恢复。详见 [Live 指南](docs/gemini-live.md)。
- **Claude Code / Codex / OpenClaw（MCP）** — 让客户端在仓库根目录启动 `uv run --no-sync hub mcp --transport stdio`。详见 [MCP 与 KVM 指南](docs/mcp-kvm.md)。
- **OpenAI / 本地 Ollama & vLLM（`openai_grid`）** — 本机回环地址支持免 Key 直连 Ollama/vLLM，或填任意支持图片与 `tool_choice` 的兼容接口。
- **OpenAI + 本地 OCR（默认不变）** — 保持 `VISION_BACKEND=openai_ocr`，填 `OPENAI_API_KEY` 并运行 `uv sync --extra all`。
- **经典蓝牙 HFP 通话** — 手机另行配对 Linux 主机，详见 [硬件与音频指南](docs/hardware-and-protocol.md)。

<details>
<summary>CLI 与 MCP 速查</summary>

```sh
uv run --no-sync hub status
uv run --no-sync hub doctor
uv run --no-sync hub run "打开设置"
uv run --no-sync hub mcp --transport stdio
uv run --no-sync hub bt pair
uv run --no-sync hub call --channel manual --audio bluetooth --brief "说明自己是 AI 并确认通话音质。"
```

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

每行对应一次历史真机归档运行（除特别说明外均为 Linux + ESP32-S3）。模拟测试不计入真机验收。

| 实测任务 / 时间线 | 设备 | 关键指标 | 结果 |
| :--- | :--- | :--- | :--- |
| **Settings → General → About（Gemini 4 Live MEDIUM · 5 轮连跑）** | iPhone（竖屏 · 零本地 OCR · 遮罩 KVM） | 5/5 通关 · 落地目标页 P50 **`6.71 s`**（最快 `6.10 s`）· 确认闭环 P50 **`7.94 s`**（最快 `7.00 s`） | **5/5 `done` · 0 重试** |
| **天气动态雷达 + 缓出竖滑 + Live 预热（`main@17a0f62`）** | iPhone（竖屏 · `LIVE_GRID_RECOVERY=1 --precise-scroll`） | 全程 **`9.12 s`** · 动态 `settle_ms` **`103–244 ms`** · 缓出抬手漂移 MAD **`0.05`** · 0 截图落盘 | **`done` · 0 错误** |
| [备忘录多语言 + Emoji](docs/benchmarks/2026-12-10/run-20261210-001443-ipad-notes.json) | iPad mini A17 Pro（横屏） | 5 轮 · **22.5 s** · 峰值 RSS 428.5 MB | `done` · 0 错误 |
| [设置 → 关于本机（Cloud Jev）](docs/benchmarks/2026-12-10/run-20261210-002525-ipad-jev-about.json) | iPad mini A17 Pro（横屏） | 5 轮 · **23.6 s** · Jev P50 **`428.8 ms`**（最低 `315.6 ms`，0 输出 token） | `done` · 0 错误 |
| [微信自动找人拨打语音](docs/benchmarks/2026-12-10/run-20261210-231148-wechat-dial-23s.json) | iPhone（竖屏） | 7 轮 · **23.7 s** · Jev P50 **`390.4 ms`** | `done` · 0 错误 |
| [全自动 AI 电话 + 3 次通话中实时搜索](docs/benchmarks/2026-12-10/call-20261211-001156-excavator-sales-3x-search.json) | iPhone（经典蓝牙 HFP） | 3 次 `web_search` · 自动挂断 | `ai_completed` |

[JSON 记录](docs/benchmarks/2026-12-10/) · [12 月 9 日工作日志](docs/archive/WORKLOG_2026-12-09.md) · [12 月 10 日工作日志](docs/archive/WORKLOG_2026-12-10.md) · [历史状态](docs/archive/STATUS.md)

<a id="ecosystem"></a>

## 底层技术支持与关联自研开源项目

| 关联项目 | 技术职责 |
| :--- | :--- |
| [`ios-ble-hid-unicode`](https://github.com/chenshaorong0118/ios-ble-hid-unicode) | BLE HID `0x10` 原生 UTF-16LE Unicode / Emoji 输入（零 App / 零剪贴板 / 论文 [DOI `10.5281/zenodo.25009719`](https://doi.org/10.5281/zenodo.25009719)） |
| [`ios-ble-hid-multitouch`](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) | BLE HID `0x0D` 原生 5–12 指绝对坐标多点触控与四方向旋转映射 |
| [`skydive-iphone-ipad`](https://github.com/chenshaorong0118/skydive-iphone-ipad) | 原生 macOS AirPlay Receiver 透明触控层，支持 OpenAI Skydive 与触控板五指直控 |
| [`ios-ble-hid-telephony`](https://github.com/chenshaorong0118/ios-ble-hid-telephony) | BLE HID `0x0B` 通话与 `0x0C` 系统控制协议探测与 iOS 兼容矩阵 |
| [`ios-ble-ancs`](https://github.com/chenshaorong0118/ios-ble-ancs) | 零依赖 NimBLE 2.x ANCS 通知/来电客户端，与 HID `0x10` 共存 |
| [`ios-ble-hid-bci`](https://github.com/chenshaorong0118/ios-ble-hid-bci) | ESP32-S3 双向 Apple BCI HID (`0x60`) 协议研究 |
| [`audio-use`](https://github.com/chenshaorong0118/audio-use) & [`audio-use-esp32`](https://github.com/audio-use/audio-use-esp32) | 跨平台 AI 实时语音通话底座、桌面原生抓音与独立 USB-C UAC 硬件固件 |
| [`voicebridge`](https://github.com/chenshaorong0118/voicebridge) | 零 API Key 48 kHz 原生 macOS 桌面语音桥 |

---

[Unicode 协议研究](https://doi.org/10.5281/zenodo.25009719) · 采用 [GPL-3.0](LICENSE) 许可。

感谢 [LINUX DO 社区](https://linux.do/) 的开源交流与支持。
