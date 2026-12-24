<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg"><img width="100%" src="assets/hero.svg" alt="让 AI 操作你的 iPhone 和 iPad"></picture>

<p align="center"><strong>让 AI 用原生 N 指真手指触控、直接打字甚至接打电话操作真机 iPhone / iPad，手机端零 App。</strong><br>通过 MCP 与 Web KVM 无缝接入 Claude Code、Codex、OpenClaw、Gemini Live 或本地 Ollama。</p>
<p align="center"><img alt="Native N-finger Touch" src="https://img.shields.io/badge/Touch-Native%20N--finger-ff4e20?style=flat&amp;labelColor=17150F"> <img alt="Zero iOS App" src="https://img.shields.io/badge/iOS-Zero%20App-2A251B?style=flat&amp;labelColor=17150F"> <img alt="MCP 17 tools" src="https://img.shields.io/badge/MCP-17%20tools-2A251B?style=flat&amp;labelColor=17150F"></p>

<p align="center"><a href="#minimal-hardware">最低配置</a> · <a href="#quick-start"><b>快速开始</b></a> · <a href="https://chenshaorong0118.github.io/apple-hid-agent/?lang=zh">网页刷机</a> · <a href="README.md">English</a> · <a href="docs/mcp-kvm.md">使用文档</a> · <a href="docs/skydive.zh-CN.md">Skydive 接入指南</a></p>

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
| **双向 AI 语音通话** | ✅ 可选 HFP | ❌ 需另配音频 | ❌ 需另配音频 | ❌ |

<a id="minimal-hardware"></a>
## 硬件与平台支持

**轻量运行，无需独立显卡。** 可直接部署在现有电脑、笔记本、迷你主机或低功耗 ARM 设备上。具备兼容蓝牙外设能力的主机可直接驱动 iOS；搭配一块 **ESP32-S3（约 ¥30 / $4）** 是当前最稳定、免折腾系统蓝牙驱动的默认方案。

| 部署形态 | 所需条件 |
| --- | --- |
| **复用现有电脑** | 任意 Linux 电脑或笔记本 + **ESP32-S3（约 ¥30 / $4）** 与 USB 数据线 *(当前公开版默认开箱路径)* |
| **独立常开小主机** | 迷你 Linux 主机、树莓派或兼容 ARM 电视盒子（约 ¥150–250 / $20–35），可外接 ESP32-S3 或使用主机板载蓝牙 *(单盒板载蓝牙原型已实机验证，整理发布中)* |
| **macOS / Windows** | 通过局域网浏览器 Web KVM 或 MCP 远程操控；macOS 原生触控层见 [skydive-iphone-ipad](https://github.com/chenshaorong0118/skydive-iphone-ipad) *(跨平台主机蓝牙支持见 [#29](https://github.com/chenshaorong0118/apple-hid-agent/issues/29))* |
| **iPhone / iPad 端** | 仅需开启「设置 → 辅助功能 → 缩放（1×）」并完成蓝牙配对，免装 App、免越狱、无需开启辅助触控。 |

<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hardware-dark.svg"><img width="100%" src="assets/hardware-light.svg" alt="现有 Linux 电脑搭配约 4 美元的 ESP32-S3，或使用约 20–35 美元的板载蓝牙单盒原型。"></picture>

<details><summary>进阶规格、可选语音通话与硬件可移植性</summary>

- **无本地模型或 OCR 引擎** · Core 仍用无界面 OpenCV 校验帧。低功耗 ARM 上要把守护进程和 UxPlay 解码器一起计量；本版尚未在 S905X3 上重测性能。
- **可选双向语音通话** · 仅在需要 AI 接打电话时，要求主机支持经典蓝牙通话音频（BlueZ + PipeWire）并与手机另行配对；日常屏幕控制使用 ESP32-S3 时主机无需自带蓝牙。
- **硬件可移植性** · 任何支持同套多指与 Unicode HID 描述符的 BLE 芯片或主机蓝牙栈均可适配（详见[硬件与协议文档](docs/hardware-and-protocol.md)）；其他投屏接收端或采集卡可通过取帧适配接入。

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

安装脚本默认提供 **Core + MCP**。在仓库目录按需选择：

| 用途 | 安装命令 |
| --- | --- |
| 裸 Web KVM：AirPlay + USB/BLE HID，不需要模型 SDK 或 API Key | `uv sync --locked` |
| 让外部智能体通过 MCP 控制 | `bash install.sh` |
| MCP + 纯截图视觉或 Gemini Live | `uv sync --locked --extra mcp --extra vision` |
| MCP + 手动拨通后的 HFP 双向语音 | `uv sync --locked --extra mcp --extra voice` |
| 三项扩展全装 | `bash install.sh --all` |

**从旧 OCR 环境升级？** 两个 OpenCV 发行包原先共用 `cv2/` 文件。若检测到旧的 `opencv-python`，或 headless 安装记录仍在但找不到 `cv2` 模块，`bash install.sh` 会在同次同步中重装保留的 headless 包。直接升级或上次同步后已无法 `import cv2`，请一次性加 `--reinstall-package opencv-python-headless`，如 `uv sync --locked --extra all --reinstall-package opencv-python-headless`。全新 venv 无需修复。

同一次同步请列出希望保留的所有 extra。Core 不需要旧 RapidOCR 或语音模型；外部适配单独见 [Skydive](tools/skydive/README.md)。

### 2 · 刷写与配对

用 USB 数据线将 ESP32-S3 的主 USB 口连接至电脑（≥4 MB 闪存）。在桌面 Chrome 或 Edge 打开[网页刷机](https://chenshaorong0118.github.io/apple-hid-agent/?lang=zh)，升级固件时勿勾选 **Erase device**，以跳过整片擦除并避开 NVS 分区。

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

**急停**　控制台获得焦点且输入法未在组字时按 `Esc`，锁定新输入，停止自动化和 AI 语音。已开始的手势可能执行完，手机通话默认保持。核对手机后，在宿主机回环控制台点击「恢复控制」。操作令牌仅供本地页面使用，不交给模型。恢复会使旧票作废，不会自动续跑。[访问与恢复说明](docs/mcp-kvm.md)

<details><summary>接入 Gemini Live、Claude Code、Codex、OpenClaw、Ollama 或蓝牙通话</summary>

- **Gemini Live（需要 `[vision]`）** — 在快速配置选择 `live` 并填入 `GEMINI_API_KEY`，运行 `uv run --no-sync hub run "打开设置"`；可选 `LIVE_GRID_RECOVERY=1` 开启握手预热与单步网格降级恢复。详见 [Live 指南](docs/gemini-live.md)。
- **Claude Code / Codex / OpenClaw（MCP）** — 让客户端在仓库根目录启动 `uv run --no-sync hub mcp --transport stdio`。详见 [MCP 与 KVM 指南](docs/mcp-kvm.md)。
- **OpenAI / 本地 Ollama & vLLM（`openai_grid`）** — 本机回环地址支持免 Key 直连 Ollama/vLLM，或填任意支持图片与 `tool_choice` 的兼容接口。
- **纯截图视觉** — 默认 `flash_grid` 使用 Gemini API Key，也可显式选 `openai_grid` 并配置可读图的 OpenAI 兼容端点。两者都看当前 JPEG，不需要 Live 视频连接、本地 OCR 控件树或缓存点按。
- **经典蓝牙 HFP 通话** — 安装 `[voice]`，设 `AUDIO_MODE=bluetooth`，手机另行配对 Linux 主机，由人手动拨号；不再提供内置自动代拨。选用 USB 音频时，输入与输出必须具有相同的设备 ID。详见[硬件与音频指南](docs/hardware-and-protocol.md)。

</details>

<details><summary>常用命令与 MCP 客户端配置</summary>

**脚本迁移**　先启动 `hub serve`。用 `hub observe --output view.jpg` 取图，根据这张图确定操作，把同次返回的 `--frame-id` 和 `--control-epoch` 传给动作命令。旧版 `/api/hid` 无票写入会被拒绝。守护进程失联后 CLI 不会自动转串口。详见[迁移示例和独占直连](docs/control-api.md)。

**谁能控制手机**　同一时刻只允许一个任务写入，其他客户端仍可观察和急停。物理挂断前，先核对投屏、BLE 键盘与 HFP 音频都属于同一台手机，在宿主机回环控制台点击同机确认。连接或路由变化后需重新核对。后台通话请保管 CLI 提示的私有文件，后续命令通过 `--writer-file` 指定它。详见[通话控制权](docs/control-api.md#call-ownership)。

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
