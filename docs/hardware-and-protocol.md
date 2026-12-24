# Hardware and serial protocol · 硬件与串口协议

[English quick start](../README.md) · [中文快速开始](../README.zh-CN.md)

## ESP32-S3

**1-Click Web Flasher (recommended)** · Open [https://chenshaorong0118.github.io/apple-hid-agent/](https://chenshaorong0118.github.io/apple-hid-agent/) in desktop Chrome or Edge, plug in a 4 MB+ ESP32-S3 board with a **native USB-OTG port** over USB, and flash the firmware in one click (leave **Erase device** unchecked when upgrading so the 4-part layout skips the `0x9000–0xE000` NVS partition) — no Arduino IDE or `esptool` required.

**Prebuilt firmware (CLI)** · For the reference 4 MB board below, download the merged binary and `SHA256SUMS.txt` from [GitHub Releases](https://github.com/chenshaorong0118/apple-hid-agent/releases). Stop the hub, close serial monitors and connect the board over USB. Run `sha256sum -c SHA256SUMS.txt`, then `esptool.py write_flash 0x0 ihidcore-hub-esp32s3-merged.bin`. Continue at step 3. For other boards, build with Arduino IDE.

**Linux quick install** · Run `curl -fsSL https://raw.githubusercontent.com/chenshaorong0118/apple-hid-agent/main/install.sh | bash` or `bash install.sh` in a checkout. Follow the printed commands, then use **Quick Setup** at [http://127.0.0.1:8765/](http://127.0.0.1:8765/) to configure API keys without editing `.env`.

**Arduino IDE**

1. Install the Arduino ESP32 board package `esp32:esp32 3.3.12` and `NimBLE-Arduino 2.5.1`. Open the [hub sketch](../firmware/ihidcore_hub/ihidcore_hub.ino) in Arduino IDE and select your ESP32-S3 board.
2. Use the reference settings below. Connect the native USB data port, select its serial port and upload. Stop the hub and close serial monitors before uploading.
3. Disconnect and reconnect power **before starting the updated host**. Pair **iHIDCore-Hub** in Bluetooth settings. On iPhone or iPad enable Accessibility → Zoom at 1×. AssistiveTouch can stay off.

在 Arduino IDE 安装上述开发板包和库，打开[固件](../firmware/ihidcore_hub/ihidcore_hub.ino)，选择对应的 ESP32-S3 和原生 USB 数据口。先停服务、关闭串口监视器，再按下表设置并上传。升级后先断电重启开发板，再启动新版主机程序。手机配对 **iHIDCore-Hub**，开启辅助功能里的缩放并保持 1×，无需开启辅助触控。

| Setting | Reference value |
| --- | --- |
| USBMode | `default` (USB-OTG / TinyUSB) |
| CDCOnBoot | `cdc` (Enabled) |
| FlashSize | `4M` |
| FlashMode | `dio` |
| PSRAM | `disabled` |
| PartitionScheme | `huge_app` |

The 429-byte HID report map covers five-finger touch (`0x0D`), Home (`0x0C`), keyboard shortcuts (`0x07`) and UTF-16LE input (`0x10`). See the [Unicode paper](https://doi.org/10.5281/zenodo.25009719).

## Linux setup · 主机配置

Use `ls -l /dev/serial/by-id/` to find the board. If discovery fails, set `SERIAL_PORT` in the local `.env` to the full path. For non-root access, review the [udev rule](../deploy/udev/99-ihidcore-esp32.rules) before installing it.

自动发现失败时，将上述命令列出的设备完整路径填入本地 `.env` 的 `SERIAL_PORT`。普通用户无串口权限时，可先检查规则，再执行以下命令。

```sh
sudo cp deploy/udev/99-ihidcore-esp32.rules /etc/udev/rules.d/
sudo udevadm control --reload-rules && sudo udevadm trigger
```

The [UxPlay runner](../scripts/uxplay-runner.sh) expects `/usr/bin/uxplay`, GStreamer with H.264 software decoding and JPEG support, and working mDNS discovery. It uses `-avdec -vsync no` and keeps three JPEGs (quality 85) in `/dev/shm/iphone-hub`. If the receiver disappears after disconnect, restart the runner and mirror again.

投屏列表没有 **iPhoneHub** 时，检查同一局域网内的 mDNS 发现、UxPlay 路径及 GStreamer 解码组件。手动启动的接收脚本会在断开后退出，重新投屏前再次运行 `bash scripts/uxplay-runner.sh`。可用 `uv run --no-sync hub status` 查看连接状态。

## Optional HFP calls · 可选通话

The Linux host acts as a Classic Bluetooth headset. The ESP32-S3 handles input only. Install BlueZ, PipeWire and WirePlumber and configure `OPENAI_API_KEY` for OpenAI Realtime. Install `[voice]`, set `AUDIO_MODE=bluetooth`, and dial manually. Stop manual UxPlay and hub processes before installing persistent services.

主机通过经典蓝牙传送通话音频，开发板只负责输入。准备好上述音频组件和 OpenAI 密钥，安装 `[voice]`，配置 `AUDIO_MODE=bluetooth`，再手动拨号。先关闭手动运行的投屏和服务进程。以下[安装脚本](../scripts/install-linux.sh)会写入用户配置、重启音频服务并启用常驻服务，可能中断当前音频。

```sh
uv sync --extra all
bash scripts/install-linux.sh --with-hfp
systemctl --user status iphone-hub-uxplay iphone-hub-web
uv run --no-sync hub bt pair
```

Only `--with-hfp` writes the project's audio configuration and restarts PipeWire and WirePlumber. Without it, the installer enables the receiver and Web services and leaves existing audio settings untouched. Pair the **Linux host** in the phone’s Bluetooth settings for HFP. Keep the board paired for touch. Do not launch another `hub serve` while the web service is active.

在手机蓝牙设置中另行配对 **Linux 主机**，保留开发板配对。常驻服务运行时无需重复启动 `hub serve`。仅在获授权的设备上使用，并遵循[安全说明](../SECURITY.md)。

### Optional USB audio · 可选 USB 音频

USB audio mode requires exactly one named source and one named sink with the same valid PipeWire `device.id`. If the identity is missing or ambiguous, the hub refuses to start the audio stream. Check the two nodes in `pw-dump` on the host. The node IDs themselves are expected to differ.

USB 音频模式要求恰好一个有名称的输入节点和一个有名称的输出节点，两者的 PipeWire `device.id` 必须有效且相同。缺失或不一致时，服务会拒绝启动音频流。可在宿主机用 `pw-dump` 核对节点属性。请对照设备 ID，两个节点自身的 ID 通常不同。

## Serial v2 · 串口协议

Use a single serial owner. The [host](../src/iphone_hub/hid.py) sends the following sequence over USB CDC at 115200 baud.

```text
CAN (0x18) + @<32 lowercase hex digits> + space + command + LF
```

CAN is one byte. It discards a partial line on the new firmware. Each request uses a fresh random ID echoed in the reply. The UTF-8 command limit is 1,024 bytes including `w:`, excluding framing. The host requires a tagged status reply before HID actions and never falls back to untagged replies. New firmware still accepts legacy console commands such as `s`.

串口只允许一个进程占用。旧固件不能安全丢弃半行数据，升级时先刷板并断电重启。新版以单字节 CAN 清除残帧，每次请求使用新的 32 位小写十六进制随机编号，回执带相同编号。命令上限为 1,024 个 UTF-8 字节，包含 `w:`，不含帧头与换行。主机须先收到带编号的状态回执才会发送 HID 操作，不回退到无编号模式。

**An ACK does not prove iOS acted.** Inspect the screen before repeating an uncertain command. 回执不能证明手机已执行，结果不明时先看屏幕再决定是否重试。
