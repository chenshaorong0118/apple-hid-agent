<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hero-dark.svg"><img width="100%" src="assets/hero.svg" alt="让 AI 操作你的 iPhone 和 iPad"></picture>

<p align="center"><strong>让 AI 在 iPhone 和 iPad 上使用原生 N 指触控、输入文字或接入双向通话，手机端免装 App。</strong></p>
<p align="center"><img alt="HID Multi-touch" src="https://img.shields.io/badge/HID-Multi--touch-ff4e20?style=flat&amp;labelColor=17150F"> <img alt="Linux ESP32-S3" src="https://img.shields.io/badge/Linux-ESP32--S3-2A251B?style=flat&amp;labelColor=17150F"> <img alt="MCP 17 tools" src="https://img.shields.io/badge/MCP-17%20tools-2A251B?style=flat&amp;labelColor=17150F"></p>

<p align="center"><a href="#quick-start"><b>快速开始</b></a> · <a href="https://chenshaorong0118.github.io/apple-hid-agent/?lang=zh">网页刷机</a> · <a href="README.md">English</a> · <a href="docs/mcp-kvm.md">使用文档</a></p>

<a id="demos"></a>
## 真机演示

<!-- VIDEO 1 · Replace this entire line with the bare GitHub user-attachments URL for give-ai-hands-v2.1-web.mp4 -->

[▶ 双机合奏与通话输入](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4) · 先看 iPhone 和 iPad 合奏，再看通话中如何直接输入多种语言。

<!-- VIDEO 2 · Replace this entire line with the bare GitHub user-attachments URL for iphone-hub-live-v5.mp4 -->

[▶ Gemini Live 原速控屏](https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4) · 说一句话，Gemini 就会打开天气 App，查出伦敦什么时候下雨。

<table><tr>
    <td width="33%" align="center" valign="middle"><a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/give-ai-hands-v2.1-web.mp4"><img width="100%" src="assets/demo-multitouch-call.gif" alt="🎹 合奏与通话"></a></td>
    <td width="33%" align="center" valign="middle"><a href="https://github.com/chenshaorong0118/apple-hid-agent/releases/download/v0.3.3/iphone-hub-live-v5.mp4"><img width="100%" src="assets/demo-live-weather.gif" alt="⚡ 原速控屏"></a></td>
    <td width="33%" align="center" valign="middle"><a href="assets/ipad-notes-demo.jpg"><img width="100%" src="assets/ipad-notes-demo.jpg" alt="🌏 中日韩与表情"></a></td>
</tr><tr><th>🎹 合奏通话</th><th>⚡ 原速控屏</th><th>🌏 多语直输</th></tr></table>

<a id="comparison"></a>
## 为什么加一块蓝牙板？

- **保留原生系统。** 免装 App、免越狱、免辅助触控，无需开启开发者模式或用 Apple ID 签名。
- **多个触点同时落下。** 物理 BLE HID `0x0D` 按绝对坐标发送原生 N 指触控手势。
- **直接输入中日韩文字和 Emoji。** [HID `0x10`](https://doi.org/10.5281/zenodo.25009719) 原生发送 UTF-16LE，不改写剪贴板。
- **随时手动接管。** Web KVM 和 17 个 MCP 工具共享实时画面，手动控制无需模型密钥。
- **双向 AI 语音通话。** 可选[经典蓝牙 HFP](docs/hardware-and-protocol.md)，通过 Linux 主机收发通话音频。

| 蓝牙 HID | 开发通道 | 鼠标 | 系统镜像 |
| --- | --- | --- | --- |
| ✓ 免开发模式 | 看配置 | ✓ | ✓ |
| ✓ N 指 | HID / WDA | 指针 | 系统 |
| ✓ `0x10` | 看实现 | 常用粘贴 | 系统 |
| ✓ HFP | 另接音频 | 另接音频 | 看系统 |

蓝牙 HID 指本项目，开发通道以 [CoreDevice / WDA](https://github.com/Derrors/iphone-control) 为例，鼠标方案搭配快捷指令。

在 iOS 27 及以上，iphone-control 可免 WDA、免 Apple ID 原生控制，适合希望通过 USB 或 Wi-Fi 连接且不加开发板的用户。

<a id="minimal-hardware"></a>
## 从现有电脑到常开小主机

<picture><source media="(prefers-color-scheme: dark)" srcset="assets/hardware-dark.svg"><img width="100%" src="assets/hardware-light.svg" alt="现有 Linux 电脑搭配约 4 美元的 ESP32-S3，或使用约 20–35 美元的板载蓝牙单盒原型。"></picture>

**01 · 公开版**　下方架构图与安装步骤使用 ESP32-S3 和 USB 数据线。**02 · 单盒原型**　HK1 RBOX X4 通过定制 Linux 环境使用板载蓝牙，无需外接开发板。当前公开版暂未包含该方案。

Mac 和 Windows 客户端可通过安全隧道连接 Linux 上的 Web KVM 或带鉴权的 HTTP MCP。

<a id="how-it-works"></a>
<picture><source media="(prefers-color-scheme: dark)" srcset="assets/architecture-dark.svg"><img width="100%" src="assets/architecture-light.svg" alt="AirPlay 将画面送至 Linux，AI 或操作者通过 ESP32-S3 回传触控。可选 HFP 收发通话音频。"></picture>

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

### 2 · 刷写与配对

用数据线连接原生 USB-OTG 口（闪存 ≥4 MB）。在桌面 Chrome 或 Edge 打开[网页刷机](https://chenshaorong0118.github.io/apple-hid-agent/?lang=zh)。四段刷写跳过 NVS（`0x9000–0xE000`，不含末地址），升级保留蓝牙配对。

<details><summary>命令行备用方案 · 会清除蓝牙配对</summary>

从 [Releases](https://github.com/chenshaorong0118/apple-hid-agent/releases) 下载 4 MB 合并固件和 `SHA256SUMS.txt`。写入会覆盖整个 4 MB 闪存，包括 NVS。

```sh
sha256sum -c SHA256SUMS.txt &&
esptool.py write_flash 0x0 ihidcore-hub-esp32s3-merged.bin
```

</details>

重新插拔 USB。打开「设置 → 辅助功能 → 缩放」并保持 **1×**，蓝牙配对 **iHIDCore-Hub**。运行 `bash scripts/uxplay-runner.sh`，在同一局域网下用「屏幕镜像」选择 **iPhoneHub**。

### 3 · 先手动点击，再接入 AI

```sh
uv run --no-sync hub serve
```

另开终端运行上面的服务。在主机打开 [Web KVM](http://127.0.0.1:8765/) 点一下图标。接入 [MCP](docs/mcp-kvm.md)，或在快速配置中选择 [Gemini Live](docs/gemini-live.md) 或 Ollama（`openai_grid`）。

<details><summary>常用命令与 MCP 客户端配置</summary>

```sh
uv run --no-sync hub status
uv run --no-sync hub doctor
uv run --no-sync hub run "打开设置"
uv run --no-sync hub mcp --transport stdio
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
