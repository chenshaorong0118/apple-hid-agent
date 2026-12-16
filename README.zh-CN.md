# apple-hid-agent

<p align="center">
  <strong>零 App、免越狱 iPhone / iPad / Mac 硬件 AI 操控与全双工语音通话中枢</strong><br/>
  AirPlay + BLE HID (<code>0x0D</code> + <code>0x10</code>) + 可选经典蓝牙 HFP + OpenAI (<code>gpt-6-luna</code> Decisions API + <code>gpt-6.2-sol</code> + <code>gpt-realtime-2.1</code> 实时联网搜索)<br/>
  <sub>默认开箱参考方案：Linux + 单颗 ESP32-S3 —— 各层协议完全解耦，不锁死 Linux 或 ESP32-S3</sub>
</p>

[在 iPhone 上使用 Gemini Live](docs/gemini-live.md) · 一次派发，真机连续操作，无需本地 OCR。Gemini 按需开启。

**[单电脑安装与选配指南](docs/host-hid.md)** · 不填模型 Key 也能用网页手控或 MCP。可以继续用串口板，也可以试用电脑自带蓝牙 HID。Linux 的 HFP 通话单独安装。

<p align="center">
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml/badge.svg" alt="CI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL%20v3-blue.svg" alt="License: AGPL v3"/></a>
  <a href="https://doi.org/10.5281/zenodo.25009719"><img src="https://img.shields.io/badge/Zenodo-10.5281%2Fzenodo.25009719-0f6ab4.svg" alt="HID 0x10 论文 DOI"/></a>
  <a href="README.md"><img src="https://img.shields.io/badge/Docs-English-blue.svg" alt="English"/></a>
</p>

---

## 核心特性

不需要越狱、不需要开发者模式、不需要被控设备装任何 App、不需要劫持剪贴板、也不需要外接 USB 声卡，基于标准 **BLE HID + AirPlay** 覆盖 **iPhone / iPad / Mac**（iPhone 与 iPad 已完成全链路真机实测，macOS 同样兼容标准 AirPlay 投屏与 BLE HID 输入）：

- **真正零 App 操控免越狱 Apple 设备**：只需一颗低价 BLE MCU（参考方案为单颗约 20 元的 **ESP32-S3**，也兼容 ESP32-C3 / nRF52 等）刷入四合一 BLE HID 固件（`429 B <= 512 B` GATT Report Map）：
  - `0x0D` 5 指绝对坐标多点触控（自动适配竖屏/横屏旋转）
  - `0x10` 原生 **UTF-16LE Unicode / Emoji 直出**（直接绕过中文/日文/韩文输入法与剪贴板，配套论文 [DOI `10.5281/zenodo.25009719`](https://doi.org/10.5281/zenodo.25009719)）
  - `0x07` 硬件键盘与快捷键（`Cmd+Space`、`Enter`、`Backspace`）
  - `0x0C` 媒体与系统 Home 键
- **零额外硬件的经典蓝牙 HFP 全双工 AI 打电话（`v0.3.2`）**：
  - Linux 宿主机通过标准蓝牙以 **HFP-HF (`0000111e`)** 免提设备配对 iPhone，通过 PipeWire 隔离虚拟汇（`iphone_hub_from_phone` / `iphone_hub_to_phone`）与动态断开宿主机扬声器/麦，实现**零回声全双工通话透传**（微信语音、FaceTime、蜂窝电话通用）。
  - 接入 **OpenAI Realtime (`gpt-realtime-2.1`)** 24 kHz 实时语音，内置**通话中实时联网搜索 `web_search`**（OpenAI Responses API `gpt-6-luna`）、**`ui_timer:00:00` 0 秒视觉接听检测**、**Smart Answer Gate 铃声过滤**、**双阶段礼貌告别屏障（绝不截断再见语）**、**三级红键自动挂断**、**DTMF 按键音 (`press_dtmf`)** 与**通话中耳语指令（Whisper Nudge）**。
- **亚秒级 Cloud Jev 决策层（`POST /v1/decisions`, `gpt-6-luna`）**：
  - 热态延迟 **315–429 ms**、**0 输出 token**、带校准置信度自动决定直出点击还是升级 `gpt-6.2-sol` 规划，相比常规对话模型快约 **7 倍**，无需微调小模型或自建 GPU。
- **开箱即用 Linux 守护中枢**：
  - `systemd --user` 常驻（`iphone-hub-uxplay` 断连自动重启 + `iphone-hub-web`）、零 CDN 内置 Web 控制台、REST API、全局 `iphone-hub` CLI。实测峰值内存仅约 **420 MB**，`≥ 1 GB RAM` 的低价 Linux 开发板即可流畅运行。

---

## 真机实测演示（iPad mini A17 Pro 横屏 · 零人工干预）

![iPad 备忘录多语言与 Emoji 输入演示](assets/ipad-notes-demo.jpg)

<sub>5 轮动作 · 22.5 秒 · 0 错误 · HID 丢包 `fail=0`。在中文拼音键盘保持弹出的状态下直接输入中/日/韩/英/Emoji（`✅🥹🎉`），零输入法候选框干扰。</sub>

---

## 真机端到端实测数据

完整工程复盘与脱敏时间线 JSON 见 **[WORKLOG_2026-12-09.md](WORKLOG_2026-12-09.md)**、**[WORKLOG_2026-12-10.md](WORKLOG_2026-12-10.md)** 与 **[`benchmarks/2026-12-10/`](benchmarks/2026-12-10/)**。

| 实测任务 / 时间线 | 设备 | 关键指标 | 结果 |
| :--- | :--- | :--- | :--- |
| [备忘录多语言 + Emoji](benchmarks/2026-12-10/run-20261210-001443-ipad-notes.json) | iPad mini A17 Pro（横屏） | 5 轮 · **22.5 s** · 峰值 RSS 428.5 MB | `done` · 0 错误 |
| [设置 → 关于本机（Cloud Jev）](benchmarks/2026-12-10/run-20261210-002525-ipad-jev-about.json) | iPad mini A17 Pro（横屏） | 5 轮 · **23.6 s** · Jev P50 **`428.8 ms`**（最低 `315.6 ms`，0 输出 token） | `done` · 0 错误 |
| [微信自动找人拨打语音](benchmarks/2026-12-10/run-20261210-231148-wechat-dial-23s.json) | iPhone（竖屏） | 7 轮 · **23.7 s** · Jev P50 **`390.4 ms`** | `done` · 0 错误 |
| [全自动 AI 电话 + 3 次通话中实时搜索](benchmarks/2026-12-10/call-20261211-001156-excavator-sales-3x-search.json) | iPhone（竖屏 · 经典蓝牙 HFP） | **`ui_timer:00:00` 0 秒接听** · 连续 **3 次 `web_search`** 实时查天气自然口播 · 完整告别语 · OpenCV `[502, 837]` 自动挂断（`HFP: False`） | **100% 零人工通关** |

---

## 最小硬件与平台支撑（不锁死 Linux + ESP32-S3）

本项目核心建立在 4 项开放标准之上（AirPlay、标准 BLE HID、经典蓝牙 HFP、标准 HTTP/WebSocket AI API）。仓库内置的 `scripts/install-linux.sh` 提供 **Linux + ESP32-S3** 一键参考部署，但**并不锁死任何单一系统或芯片**：

| 层次 | 最小硬性门槛 | 当前一键参考方案 | 可替代方案（不锁死） |
| :--- | :--- | :--- | :--- |
| **宿主机 / 算力** | **≥ 1 GB 内存**、2–4 核 CPU、**无需 GPU**、Python 3.11+（实测运行峰值 RSS ~420 MB，待机 ~14 MB） | 任意 x86_64 / ARM64 **Linux**（旧笔记本、树莓派 / 香橙派等百元级开发板） | **macOS / Windows** 同样可跑核心 Python + `UxPlay` + 串口 HID（仅 `systemd` 守护与 PipeWire HFP 脚本为 Linux 专用） |
| **HID 执行器** | 任意支持 **429 B GATT HID Report Map**（`0x0D`+`0x10`+`0x07`+`0x0C`）与串口/UART 指令的 **BLE 4.2/5.0+ 外设**（`0` PSRAM、`≤ 4 MB` Flash） | 单颗 **ESP32-S3**（约 ¥20–35，原生 USB CDC，通用编译参数 `FlashSize=4M, PSRAM=disabled`） | **ESP32-C3 / ESP32-C6 / 普通 ESP32**（约 ¥10–20，同套 `NimBLE-Arduino` 栈）、**nRF52840 / nRF52832** 开发板/Dongle；理论上甚至可 **0 外置芯片** 直接由 Linux BlueZ HoG BLE HID / USB Gadget 模拟（推荐独立十几元 MCU 主要是为了与经典蓝牙 HFP 隔离、免配对冲突） |
| **屏幕采集（眼睛）** | 任意可输出 JPEG/RGB 帧的本地 AirPlay 接收端或采集卡（**无需硬件视频解码**） | `UxPlay -avdec -vsync no` 纯 CPU 软解（`354 FPS`，免 VA-API/GPU 依赖） | macOS / Windows 版 `UxPlay`、其他 AirPlay 接收软件，或 USB-C / HDMI 采集卡（零 Wi-Fi 场景） |
| **语音通话（可选）** | 仅屏控需 **0 额外音频硬件**；AI 拨打电话需经典蓝牙 **HFP-HF** 或任意全双工音频口 | 宿主机自带蓝牙 + PipeWire 隔离虚拟汇（**¥0 额外硬件**） | 本版内置 HFP 路由仅支持 Linux |

- **极低成本方案**：复用手头任意电脑 / Mac / 旧笔记本 + 一颗 **¥10–25 的 BLE MCU**（ESP32-C3 / S3）即可跑起；若做独立盒子，一块 **¥100–200 级** 的 ≥ 1 GB 内存 Linux 开发板 + ESP32 即可全天候常驻。

---

## 快速部署（Linux 参考方案）

1. **准备配置 `.env`**：
   ```bash
   cp .env.example .env
   # 仅使用 OpenAI 自动操作时填写 OPENAI_API_KEY
   # 填写 SERIAL_PORT=/dev/serial/by-id/usb-Espressif_Systems_ESP32S3_DEV_...-if00
   # WEB_HOST 默认 127.0.0.1（如需局域网/Tailscale 访问可改为对应内网 IP）
   ```
2. **烧录 ESP32-S3 四合一 BLE HID 固件**：将 `firmware/ihidcore_hub/ihidcore_hub.ino` 刷入任意 ESP32-S3（推荐通用参数：`esp32:esp32 3.3.12`、`NimBLE-Arduino 2.5.1`、`USBMode=hwcdc`、`FlashSize=4M`、`PSRAM=disabled`、`PartitionScheme=huge_app`）。
   - **升级到串口 v2**：先停掉守护进程、关闭串口监视器，刷入新固件并冷重启开发板，再启动新版主机。旧固件不能安全丢弃残留半行。新固件保留旧串口终端命令（含 `s`），新版主机只接受带编号的状态回执，探测失败不发 HID 操作，不降级到无编号模式。只让一个进程占用串口。
   - 帧格式为 `CAN (0x18) + @<32 位小写十六进制数> + 空格 + 命令 + LF`。每次请求使用新的随机编号，回执带相同编号。UTF-8 命令上限 1,024 字节，包含 `w:`，不含帧头和换行。结果未知时先核对手机画面，不要盲目重试；串口回执不代表 iOS 已执行。
3. **安装依赖与常驻服务**：
   ```bash
   uv sync --extra dev
   bash scripts/install-linux.sh
   # 仅需 HFP 通话时执行 bash scripts/install-linux.sh --with-hfp
   # 可选：无需重启即可赋予非 root 用户访问 ESP32-S3 串口权限
   sudo cp deploy/udev/99-ihidcore-esp32.rules /etc/udev/rules.d/
   sudo udevadm control --reload-rules && sudo udevadm trigger
   ```
4. **iPhone / iPad 一次性配对（不装任何 App）**：
   - **设置 › 辅助功能 › 缩放 = 开**（保持 `1x`，辅助触控可关闭）
   - **设置 › 蓝牙** → 配对 **`iHIDCore-Hub`**（屏幕触控与 `0x10` 原生输入）
   - **仅选装 HFP 时**，在 **设置 › 蓝牙** → 运行 `iphone-hub bt pair`（或在 Web 控制台点“开启蓝牙配对”）后配对你的 Linux 宿主机（经典蓝牙 HFP 语音透传）
   - **控制中心 › 屏幕镜像** → 选择 **`iPhoneHub`**
5. **开始使用**：
   - 浏览器打开 `http://<WEB_HOST>:8765/` 使用可视化控制台；
   - 或命令行执行 `iphone-hub doctor`、`iphone-hub run "..."`、`iphone-hub call --target ... --brief "..."`。

---

## 安全与开源协议

- 隐私与负责任使用说明见 **[SECURITY.md](SECURITY.md)**。
- 本项目采用 **[GNU AGPL-3.0-or-later](LICENSE)** 开源协议，同时提供**独立商业授权**：个人学习、本地修改与 AGPL-3.0 兼容开源项目可免费使用；如需集成至闭源硬件、专有固件或商业产品而免除 AGPL-3.0 开源义务，请联系作者 `@chenshaorong0118` 获取商业授权。
