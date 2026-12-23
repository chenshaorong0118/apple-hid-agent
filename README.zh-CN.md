<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg"><img width="100%" src="assets/hero.svg" alt="让 AI 操作你的 iPhone 和 iPad"></picture>

<p align="center"><strong>让 AI 用原生 N 指真手指触控、直接打字甚至接打电话操作真机 iPhone / iPad，手机端零 App。</strong><br>通过 MCP 与 Web KVM 无缝接入 Claude Code、Codex、OpenClaw、Gemini Live 或本地 Ollama。</p>
<p align="center"><img alt="Native N-finger Touch" src="https://img.shields.io/badge/Touch-Native%20N--finger-ff4e20?style=flat&amp;labelColor=17150F"> <img alt="Zero iOS App" src="https://img.shields.io/badge/iOS-Zero%20App-2A251B?style=flat&amp;labelColor=17150F"> <img alt="MCP 17 tools" src="https://img.shields.io/badge/MCP-17%20tools-2A251B?style=flat&amp;labelColor=17150F"></p>

<p align="center"><a href="#minimal-hardware">最低配置</a> · <a href="#quick-start"><b>快速开始</b></a> · <a href="https://chenshaorong0118.github.io/apple-hid-agent/?lang=zh">网页刷机</a> · <a href="README.md">English</a> · <a href="docs/mcp-kvm.md">使用文档</a></p>

<a id="demos"></a>
## 真机演示

<div align="center">
<table><tr><td width="560">

https://github.com/user-attachments/assets/d3c4ff80-b8cc-4665-b7d1-610a57deb488

</td></tr></table>
</div>

iPhone 和 iPad 先合奏一首曲子，再演示通话中直接输入多种语言。 [下载 · 1:27](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4)

<details><summary>展开观看 Gemini Live 查询伦敦降雨时间 · 46 秒原速</summary>

https://github.com/user-attachments/assets/28758a57-7ee1-45b5-87b0-292c62730a67

一句语音指令，打开天气 App，查出什么时候下雨。 [下载 MP4](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4)

</details>

[合奏动图](assets/demo-multitouch-call.gif) · [天气动图](assets/demo-live-weather.gif) · [备忘录中日韩与表情输入截图](assets/ipad-notes-demo.jpg)

<a id="comparison"></a>
## 原生真手指触控，而不是虚拟鼠标

大多数硬件控屏方案只是模拟一只蓝牙鼠标——必须开着 AssistiveTouch 悬浮球，靠指针慢慢滑过去点一下。**apple-hid-agent 直接模拟原生多指触控屏与物理键盘：**

- **瞬时 N 指落指，告别悬浮球。** 任意数量触点直接同时落下——无 AssistiveTouch 小圆点、无光标滑动延迟、支持四方向横竖屏同步，且**人手与 AI 同屏操作互不打架**（能直接双机弹多指钢琴和弦）。
- **中日韩与 Emoji 直接打字，不碰剪贴板。** 无视手机当前输入法状态，文字直接落进光标，不弹快捷指令、不覆盖你复制的内容（详见[底层协议论文](https://doi.org/10.5281/zenodo.25009719)）。
- **手机彻底保持原生。** 免装任何 iOS App、免 TestFlight、免越狱、免开发者模式、免 Apple ID 签名，也不挑 iPhone / iPad 机型。
- **随时在浏览器手动接管。** Web KVM 与 17 个 MCP 工具共享实时画面，纯手动遥控无需任何模型密钥。
- **不仅会点屏幕，更会接打电话。** 可选[蓝牙通话音频](docs/hardware-and-protocol.md)直接通过 Linux 收发通话声音，支持边通电话边操作屏幕。

| 能力对比 | **apple-hid-agent** | 开发者通道（CoreDevice / WDA） | 虚拟鼠标 + 快捷指令 | 系统自带镜像 |
| --- | :---: | :---: | :---: | :---: |
| **免装 App / 免开发者模式** | ✅ | ❌ | ✅（需开辅助触控） | ✅（仅 macOS） |
| **触控体验** | ✅ 原生瞬时 N 指 | 单指 / 受限框架 | ❌ 悬浮球拖光标 | 单指指针 |
| **中文与 Emoji 输入** | ✅ 直接打字（不碰剪贴板） | 视实现而定 | ⚠️ 剪贴板粘贴 | 宿主机输入法 |
| **双向 AI 语音通话** | ✅ 原生内置 | ❌ 需另配音频 | ❌ 需另配音频 | ❌ |

<a id="minimal-hardware"></a>
## 最低硬件与平台支持

**已有 Linux 电脑？** 加一块约 **¥30（$4）的 ESP32-S3** 和一根 USB 数据线即可。只做屏幕控制，主机无需独显，也不用自带蓝牙。

| 组件 | 需要准备什么 |
| --- | --- |
| Linux 主机 | USB、Python 3.11+。投屏和控制建议 2–4 核 CPU、至少 1 GB 内存，无需 GPU。本地运行大模型另算。 |
| ESP32-S3 | 至少 4 MB 闪存，原生 USB-OTG 口，配可传数据的 USB 线。无需 PSRAM。 |
| iPhone 或 iPad | 蓝牙配对，开启「辅助功能 → 缩放」并保持 **1×**。无需开启辅助触控。 |
| 投屏 | 同一局域网内能通过 mDNS 发现设备。安装 UxPlay 和支持 H.264 解码、JPEG 编码的 GStreamer。CPU 软解即可。 |
| 仅通话需要 | Linux 主机需支持经典蓝牙 HFP-HF，安装 BlueZ、PipeWire 和 WirePlumber，手机另行配对主机。 |

<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hardware-dark.svg"><img width="100%" src="assets/hardware-light.svg" alt="现有 Linux 电脑搭配约 4 美元的 ESP32-S3，或使用约 20–35 美元的板载蓝牙单盒原型。"></picture>

**01 · 公开版**　下方架构图与安装步骤使用 ESP32-S3 和 USB 数据线。**02 · 单盒原型**　HK1 RBOX X4 通过定制 Linux 环境使用板载蓝牙，无需外接开发板。当前公开版暂未包含该方案。

Mac 和 Windows 客户端可通过安全隧道连接 Linux 上的 Web KVM 或带鉴权的 HTTP MCP。

<details><summary>选板细节、移植方案与 macOS 支持</summary>

- [备忘录实测](docs/benchmarks.md)启用 OCR 时进程峰值 RSS 为 428.5 MB，整机还需要为系统和投屏留内存。
- 参考固件使用 TinyUSB，启动时开启 CDC。移植需支持 BLE 4.2 或 5.x 外设模式、串口及 429 B HID 报告描述符。ESP32-C3/C6 和 nRF52840 需要另行移植，不能直接刷本固件。
- ARM Linux 开发板或兼容电视盒子可以作为主机，小主机预算约 ¥150–250。先确认 USB 与驱动支持。公开版仍需 ESP32-S3。
- 投屏脚本使用 `-avdec -vsync no`，无需 VA-API。其他 AirPlay 接收器或 HDMI/USB 采集卡需适配本地 JPEG/RGB 帧。
- Mac 上使用 OpenAI Skydive，可看原生触控层项目 [skydive-iphone-ipad](https://github.com/chenshaorong0118/skydive-iphone-ipad)。

</details>

## 工作原理

<a id="how-it-works"></a>
<picture><source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg"><img width="100%" src="assets/architecture-light.svg" alt="AirPlay 将画面送至 Linux，AI 或操作者通过 ESP32-S3 回传触控。可选 HFP 收发通话音频。"></picture>

Web KVM 和 MCP 把输入绑定到最近的画面。画面过期、设备旋转或屏幕突变时，系统会拦截不匹配的手势。[查看判稳和恢复机制](docs/mcp-kvm.md)。

<details><summary>触控规格与 429 B 报告描述符</summary>

协议支持 N 指并发。主干四合一固件默认分配 **5 个触控槽**，并提供 Unicode、键盘和 Home。MCP 缩放工具使用两个触点。
[独立固件](https://github.com/chenshaorong0118/ios-ble-hid-multitouch)在 iPad mini（A17 Pro）实测 12 指并发，在 iPhone 17 Pro 实测 5 指。[16 指](https://github.com/chenshaorong0118/ios-ble-hid-multitouch/issues/1)仅为研究设计。

</details>

<a id="quick-start"></a>
## 快速开始

### 1 · 在 Linux 主机上安装

需要 Python 3.11+、UxPlay 和 GStreamer。已有仓库可直接在根目录运行 `bash install.sh`。

```sh
curl -fsSL https://raw.githubusercontent.com/chenshaorong0118/apple-hid-agent/main/install.sh | bash
cd ~/apple-hid-agent
```

默认安装轻量 MCP 环境。如需本地 OCR，在仓库目录运行 `bash install.sh --with-ocr`。

### 2 · 刷写与配对

用数据线连接原生 USB-OTG 口（闪存 ≥4 MB）。在桌面 Chrome 或 Edge 打开[网页刷机](https://chenshaorong0118.github.io/apple-hid-agent/?lang=zh)，网页升级固件自动保留已保存的蓝牙配对。

刷机会替换原固件，请先关闭占用串口的工具。

<details><summary>命令行备用方案 · 会清除蓝牙配对</summary>

从 [Releases](https://github.com/chenshaorong0118/apple-hid-agent/releases) 下载 4 MB 合并固件和 `SHA256SUMS.txt`。写入会覆盖整个 4 MB 闪存，包括 NVS。

```sh
sha256sum -c SHA256SUMS.txt &&
esptool.py write_flash 0x0 ihidcore-hub-esp32s3-merged.bin
```

</details>

重新插拔 USB。打开「设置 → 辅助功能 → 缩放」并保持 **1×**，蓝牙配对 **iHIDCore-Hub**。运行 `bash scripts/uxplay-runner.sh`，在同一局域网下用「屏幕镜像」选择 **iPhoneHub**。

<details><summary>找不到串口、搜不到投屏或点不动？</summary>

- **串口**　检查原生 USB 口、数据线及权限。运行 `ls -l /dev/serial/by-id/`，自动识别失败时在 `.env` 指定 `SERIAL_PORT`。[串口权限与固件指南](docs/hardware-and-protocol.md) · [主干固件构建](https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml)。
- **投屏**　确认局域网允许 mDNS 发现，检查 `/usr/bin/uxplay` 和 GStreamer 插件。断开后重新运行 `bash scripts/uxplay-runner.sh`，再重新投屏。
- **没有触控**　确认已配对 **iHIDCore-Hub**，缩放保持 **1×**。启动服务后运行 `uv run --no-sync hub status` 查看状态。

</details>

### 3 · 先手动点击，再接入 AI

```sh
uv run --no-sync hub serve
```

另开终端启动上述服务，在主机打开 [Web KVM](http://127.0.0.1:8765/)。先确认预览跟着手机变化，再点一个图标。手动控制与 MCP 设备接口无需模型密钥。需要模型时，用仅限本机的「快速配置」填写密钥。

**急停**　控制台获得焦点且输入法未在组字时按 `Esc`，停止自动化并撤销待执行手势。默认不会挂断通话。继续操作前需手动恢复控制。[访问限制与安全说明](docs/mcp-kvm.md)

<details><summary>接入 Gemini Live、Claude Code、Codex、OpenClaw、Ollama 或蓝牙通话</summary>

- **Gemini Live（推荐快轨）** — 在快速配置选择 `live` 并填入 `GEMINI_API_KEY`，运行 `uv run --no-sync hub run "打开设置"`；可选 `LIVE_GRID_RECOVERY=1` 开启握手预热与单步网格降级恢复。详见 [Live 指南](docs/gemini-live.md)。
- **Claude Code / Codex / OpenClaw（MCP）** — 让客户端在仓库根目录启动 `uv run --no-sync hub mcp --transport stdio`。详见 [MCP 与 KVM 指南](docs/mcp-kvm.md)。
- **OpenAI / 本地 Ollama & vLLM（`openai_grid`）** — 本机回环地址支持免 Key 直连 Ollama/vLLM，或填任意支持图片与 `tool_choice` 的兼容接口。
- **OpenAI + 本地 OCR（默认不变）** — 保持 `VISION_BACKEND=openai_ocr`，填 `OPENAI_API_KEY` 并运行 `uv sync --extra all`。
- **经典蓝牙 HFP 通话** — 手机另行配对 Linux 主机，详见 [硬件与音频指南](docs/hardware-and-protocol.md)。

</details>

<details><summary>常用命令与 MCP 客户端配置</summary>

```sh
uv run --no-sync hub status
uv run --no-sync hub doctor
uv run --no-sync hub run "打开设置"
uv run --no-sync hub mcp --transport stdio
uv run --no-sync hub bt pair
uv run --no-sync hub call --channel manual --audio bluetooth --brief "说明自己是 AI 并确认通话音质。"
```

将绝对路径改为 Linux 主机上的仓库目录。

```json
{"mcpServers": {"iphone-hub": {"command": "uv",
  "args": ["--directory", "/absolute/path/to/apple-hid-agent", "run", "--no-sync", "hub", "mcp", "--transport", "stdio"]
}}}
```

</details>

<a id="benchmarks"></a>
## 真机实测

| 历史任务 | 设备 | 结果 |
| --- | --- | --- |
| 设置 → 通用 → 关于本机 | iPhone | 5/5 · 到达目标页中位数 6.71 秒 |
| 天气雷达与滚动 | iPhone | 全程 9.12 秒 |
| 备忘录多语言与表情 | iPad mini | 5 轮共 22.5 秒 |
| 全自动 AI 语音通话 + 实时搜索 | iPhone | 通话中 3 次实时搜索 · 自动挂断 |

[完整实测与追踪记录](docs/benchmarks.md) · [硬件与协议](docs/hardware-and-protocol.md) · [安全说明](SECURITY.md)

<a id="ecosystem"></a>
### 关联开源项目

| 关联项目 | 技术职责 |
| :--- | :--- |
| [`ios-ble-hid-unicode`](https://github.com/chenshaorong0118/ios-ble-hid-unicode) | Unicode 直输 · HID `0x10` |
| [`ios-ble-hid-multitouch`](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) | 绝对坐标多点触控固件 |
| [`skydive-iphone-ipad`](https://github.com/chenshaorong0118/skydive-iphone-ipad) | macOS 投屏触控层 |
| [`ios-ble-hid-telephony`](https://github.com/chenshaorong0118/ios-ble-hid-telephony) | 通话与 Home 控制 |
| [`ios-ble-ancs`](https://github.com/chenshaorong0118/ios-ble-ancs) | BLE 通知接收 |
| [`ios-ble-hid-bci`](https://github.com/chenshaorong0118/ios-ble-hid-bci) | Apple BCI 协议研究 |
| [`audio-use`](https://github.com/chenshaorong0118/audio-use) & [`audio-use-esp32`](https://github.com/audio-use/audio-use-esp32) | 语音运行时与 USB 音频 |
| [`voicebridge`](https://github.com/chenshaorong0118/voicebridge) | macOS 语音桥接 |

感谢 [LINUX DO](https://linux.do/) 社区的交流与支持。 · [GPL-3.0](LICENSE)

<p align="center"><a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml/badge.svg" alt="CI"></a> <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/firmware.yml/badge.svg" alt="ESP32-S3 Firmware CI"></a> <a href="https://github.com/chenshaorong0118/apple-hid-agent/releases"><img src="https://img.shields.io/github/v/release/chenshaorong0118/apple-hid-agent?label=Release&amp;style=flat&amp;labelColor=17150F&amp;color=2A251B" alt="Latest Release"></a> <a href="https://doi.org/10.5281/zenodo.25009719"><img src="https://img.shields.io/badge/Zenodo-10.5281%2Fzenodo.25009719-ff4e20.svg?style=flat&amp;labelColor=17150F" alt="Zenodo DOI 10.5281/zenodo.25009719"></a></p>
