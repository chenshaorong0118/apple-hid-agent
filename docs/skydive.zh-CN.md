# Skydive 是怎么操控这台 iPhone 的？

[English](skydive.md) · [快速开始](../README.zh-CN.md#quick-start) · [硬件与串口协议](hardware-and-protocol.md)

**今天能跑到哪一步？** 这个仓库已经可以让你通过 Web KVM 或 MCP 看屏、点按、滑动、打字和双指缩放。视频里，我们在这套控制能力上接了一个实验性的 Skydive 适配器。我们计划后续开放适配器，当前仓库还没有一键启动 Skydive 的入口。想提前体验，可以把下面的任务说明交给编程 AI。

## 先让计算器显示一个 7

1. 按[快速开始](../README.zh-CN.md#quick-start)配置。实拍用了 Linux 主机、一块 USB 连接的 ESP32-S3 和一台 iPhone。刷入 iHIDCore-Hub，蓝牙配对，打开「辅助功能 → 缩放」并保持 1×，在同一局域网把屏幕镜像投到 iPhoneHub。手机端无需安装配套 App、越狱或开启开发者模式。
2. 在主机打开[本地控制台](http://127.0.0.1:8765/)。在手机上滑动，确认预览跟着变。打开计算器，从 Web KVM 点一次 **7**，看真机是否显示 7。先排除投屏、蓝牙和方向问题，这一步不消耗模型额度。
3. 默认本机配置下，下面两条命令只读状态和帧头，不保存画面。不要分享帧凭据。开启鉴权后沿用[现有 Web 会话或 Bearer 鉴权](mcp-kvm.md)，不要把令牌写进网址。

```sh
curl -fsS http://127.0.0.1:8765/api/kvm/status
curl -fsS -D - -o /dev/null http://127.0.0.1:8765/api/kvm/frame
```

## 一句话如何变成两根手指

```text
iPhone → AirPlay → UxPlay → Hub 画面和帧凭据 → 适配器 → WebRTC 视频 → Skydive
Linux 麦克风 → 适配器 → WebRTC 音频 → Skydive
Skydive → 动作和对应画面的时间戳 → 适配器 → Hub → USB 串口 → ESP32-S3 → 蓝牙 HID → iPhone
```

例如你说“放大 Apple Park”，适配器把模型的放大意图翻译成一次双指张开。固件让两个触点同时落下、逐步分开、一起抬起。手机收到的是外部蓝牙设备发来的触控报告。

实拍用的是[第三方 Skydive 客户端](https://github.com/kevinjosethomas/skydive)（openai-skydive 0.1.2），视频用 H.264，麦克风音频用 Opus。先确认账号权限和客户端兼容性。登录协商与音视频传输可以分机运行，Linux 仍需解码 AirPlay。启用云端会话后，屏幕和周围人声都会传出。先用测试页面、关闭通知、静音麦克风。Hub 只监听本机，不要把登录凭据交给编程 AI。

## 复制这段给编程 AI

> 阅读本指南、server.py、manual_control.py 和 tests/test_web_kvm.py。在 Hub 外写一个本地适配器。先用合成画面和模拟动作离线测试，不连接云端。把视频时间戳与原始帧凭据配对，处理缩放、黑边和方向变化。先只观察，再按需开放单次输入。重复指令、旧凭据、设备忙、画面不匹配、方向改变时都拒绝执行。断流时暂停输入。测试急停和重连。先展示测试结果，再由我决定是否登录、发送音频或操作真机。

**画面和动作要一一对应。** 先读 `GET /api/kvm/status` 的 `ready`、`ble_connected` 和 `busy`。建议从每秒约 6 帧开始，用 `GET /api/kvm/frame` 取 JPEG。按视频时间戳保存响应头里的 `X-Frame-Id`、`X-Control-Epoch`、`X-Frame-Age-Ms`、`X-Frame-Width`、`X-Frame-Height`。去掉视频黑边后，按有效画面宽高分别把坐标换算为 0–1000 的整数。落在黑边上的点直接丢弃。

向 `POST /api/kvm/input` 发送 JSON，使用 `Content-Type: application/json`。下面是围绕画面中心双指张开的示例。两个占位符必须来自模型当时看到的那一帧。

```json
{"action":"pinch","cx":500,"cy":500,"r1":100,"r2":270,"ms":480,"frame_id":"<X-Frame-Id>","control_epoch":"<X-Control-Epoch>"}
```

| 模型想做什么 | 如何接到 Hub |
| --- | --- |
| 指向再点击 | 移动时仅在适配器记录位置，点击时发一次 `tap` 和 `x,y`。 |
| 拖动 | 收集轨迹，松开时发一次 `swipe` 和 `x1,y1,x2,y2,ms`。 |
| 多语言输入 | 用 `type` 的 `text` 直接发送单行 Unicode。无需切键盘，确实需要回车时再单发 `enter`。 |
| 回主屏 | 直接发 `home` 和当前控制代次，不需要坐标或帧 ID。它不会解锁手机。 |
| 双指缩放 | 交换两个半径即可捏合。两个触点都要留在屏内。 |
| 双指旋转 | 固件有 `gestureRotate`。[本指南对应的公开版 Hub](https://github.com/chenshaorong0118/apple-hid-agent/blob/05fe0c84f090387d1fcb8bf3c82ac1b976d377c6/src/iphone_hub/manual_control.py) 双指动作只开放了缩放。演示版另接了主机侧旋转指令。请先检查当前版本的动作校验、方向检查和串口驱动。 |

### 让模型知道怎么发手势

实拍里，模型提示词与适配器约定了几个按键。把 `computer.press` 的 `h` 译成 Home，`i` 译成双指张开，`o` 译成双指捏合。之前有指针移动时，以移动目标为中心，否则用屏幕中央。输入文字始终用 `computer.text`，即使只输入一个字母。这些按键由适配器解释，iOS 本身不认识这组约定。只告诉模型已经实现的动作。

**第一次联机**，先打开计算器并清零，只允许一次点击，说“点一下数字 7”，然后停下来核对显示。如果预览正常，远端一直收不到首帧，先检查 H.264 视频轨和 WebRTC 协商。实拍用的是 BALANCED 打包策略。排查时只记录连接事件和首帧时间，避免记录画面或凭据。

**遇到断流、409 或动作没反应时**，一次只发一个动作，发完清掉旧凭据再看新画面。409 时先重新检查状态，不能给旧点击换一张新票重放。回执只能说明指令被接收，超时后先看真机。急停或控制代次改变时清空队列，手动重新开始。控制台聚焦时按 Esc 可急停。蓝牙已连但帧龄持续增长时，优先排查投屏。

## 顺着代码看底层实现

[apple-hid-agent](../README.zh-CN.md) 把设备端报告、指令传输和画面校验接成一条链路。以下是 [chenshaorong0118](https://github.com/chenshaorong0118) 与贡献者在这些项目中的具体实现。HID 用途页、AirPlay 和 WebRTC 是已有协议。

| 层级 | 实现入口 |
| --- | --- |
| 蓝牙报告描述符、触点编号、落指与抬指 | [iHIDCore-Hub 固件](../firmware/ihidcore_hub/ihidcore_hub.ino) · [多指触控项目](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) · Digitizers 0x0D，报告层最多五个触点 |
| 文字、键盘与 Home | 固件中的 `sendUtf8Fast` 和 `tapConsumer` · [Unicode 0x10](https://github.com/chenshaorong0118/ios-ble-hid-unicode) · 键盘 0x07 · [消费控制 0x0C](https://github.com/chenshaorong0118/ios-ble-hid-telephony) |
| 带编号的串口回执、坐标放大到 0–10000 | [SerialHID](../src/iphone_hub/hid.py) · [串口 v2](hardware-and-protocol.md) · 同一时间只让一个进程持有串口 |
| 取帧、时效校验与急停 | [UxPlay 启动脚本](../scripts/uxplay-runner.sh) · [取帧](../src/iphone_hub/screen.py) · [手动控制](../src/iphone_hub/manual_control.py) |
| 对外控制接口 | [HTTP 路由](../src/iphone_hub/server.py) · [MCP 工具](../src/iphone_hub/mcp_tools.py) · [KVM 测试](../tests/test_web_kvm.py) |

另一个项目 [macOS 投屏触控层](https://github.com/chenshaorong0118/skydive-iphone-ipad) 提供了在 Mac 上操作镜像的入口。本次语音实拍直接走 Hub 的 HTTP 接口。
