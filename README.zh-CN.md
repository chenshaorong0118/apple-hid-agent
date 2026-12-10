# apple-hid-agent

<p align="center">
  <strong>零 App、免越狱 iPhone / iPad / Mac 硬件 AI 操控与经典蓝牙 HFP 全双工语音通话中枢</strong><br/>
  Linux + AirPlay (<code>UxPlay</code>) + 单颗 ESP32-S3 (<code>iHIDCore-Hub</code>) + 经典蓝牙 HFP (PipeWire) + OpenAI (<code>gpt-6-luna</code> Decisions API + <code>gpt-6.2-sol</code> + <code>gpt-realtime-2.1</code> 实时联网搜索)
</p>

<p align="center">
  <a href="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml"><img src="https://github.com/chenshaorong0118/apple-hid-agent/actions/workflows/ci.yml/badge.svg" alt="CI"/></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-AGPL%20v3-blue.svg" alt="License: AGPL v3"/></a>
  <a href="https://doi.org/10.5281/zenodo.25009719"><img src="https://img.shields.io/badge/Zenodo-10.5281%2Fzenodo.25009719-0f6ab4.svg" alt="HID 0x10 论文 DOI"/></a>
  <a href="README.md"><img src="https://img.shields.io/badge/Docs-English-blue.svg" alt="English"/></a>
</p>

---

## 核心特性

不需要越狱、不需要开发者模式、不需要被控设备装任何 App、不需要劫持剪贴板、也不需要外接 USB 声卡，基于标准 **BLE HID + AirPlay** 覆盖 **iPhone / iPad / Mac**（iPhone 与 iPad 已完成全链路真机实测，macOS 同样兼容标准 AirPlay 投屏与 BLE HID 输入）：

- **真正零 App 操控免越狱 Apple 设备**：只用单颗约 20–30 元的 **ESP32-S3** 刷入四合一 BLE HID 固件（`429 B <= 512 B` GATT Report Map）：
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

## 快速部署（Linux）

1. **准备配置 `.env`**：
   ```bash
   cp .env.example .env
   # 填写 OPENAI_API_KEY
   # 填写 SERIAL_PORT=/dev/serial/by-id/usb-Espressif_Systems_ESP32S3_DEV_...-if00
   # WEB_HOST 默认 127.0.0.1（如需局域网/Tailscale 访问可改为对应内网 IP）
   ```
2. **烧录 ESP32-S3 四合一 BLE HID 固件**：将 `firmware/ihidcore_hub/ihidcore_hub.ino` 刷入任意 ESP32-S3（推荐通用参数：`esp32:esp32 3.3.12`、`NimBLE-Arduino 2.5.1`、`USBMode=hwcdc`、`FlashSize=4M`、`PSRAM=disabled`、`PartitionScheme=huge_app`）。
3. **安装依赖、PipeWire 虚拟声卡与常驻服务**：
   ```bash
   uv sync --extra dev
   bash scripts/install-linux.sh
   # 可选：无需重启即可赋予非 root 用户访问 ESP32-S3 串口权限
   sudo cp deploy/udev/99-ihidcore-esp32.rules /etc/udev/rules.d/
   sudo udevadm control --reload-rules && sudo udevadm trigger
   ```
4. **iPhone / iPad 一次性配对（不装任何 App）**：
   - **设置 › 辅助功能 › 缩放 = 开**（保持 `1x`，辅助触控可关闭）
   - **设置 › 蓝牙** → 配对 **`iHIDCore-Hub`**（屏幕触控与 `0x10` 原生输入）
   - **设置 › 蓝牙** → 运行 `iphone-hub bt pair`（或在 Web 控制台点“开启蓝牙配对”）后配对你的 Linux 宿主机（经典蓝牙 HFP 语音透传）
   - **控制中心 › 屏幕镜像** → 选择 **`iPhoneHub`**
5. **开始使用**：
   - 浏览器打开 `http://<WEB_HOST>:8765/` 使用可视化控制台；
   - 或命令行执行 `iphone-hub doctor`、`iphone-hub run "..."`、`iphone-hub call --target ... --brief "..."`。

---

## 安全与开源协议

- 隐私与负责任使用说明见 **[SECURITY.md](SECURITY.md)**。
- 本项目采用 **[GNU AGPL-3.0-or-later](LICENSE)** 开源协议，同时提供**独立商业授权**：个人学习、本地修改与 AGPL-3.0 兼容开源项目可免费使用；如需集成至闭源硬件、专有固件或商业产品而免除 AGPL-3.0 开源义务，请联系作者 `@chenshaorong0118` 获取商业授权。
