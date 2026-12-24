# Skydive 是怎么语音操控这台真机 iPhone 旋转地图的？（原理与适配器）

[English](skydive.md) · [适配器说明](../tools/skydive/README.md) · [快速开始](../README.zh-CN.md#quick-start) · [硬件与串口协议](hardware-and-protocol.md)

> **现已全部开源：** 视频《用语音让 iPhone 地图顺时针旋转》用到的**主机侧双指旋转接口**（[`manual_control.py`](../src/iphone_hub/manual_control.py) / [`hid.py`](../src/iphone_hub/hid.py) 中的 `rotate`）以及独立隔离的**实验性 Skydive 适配器**（[`tools/skydive/`](../tools/skydive/) 与根目录 [`skydive.command`](../skydive.command)）现已合并进本仓库，并附带无需登录、不碰真机的全套离线 WebRTC + 模拟 Hub 回归测试。

---

## 一、为什么不用开发者模式、不装任何 App，就能真双指旋转 Apple Maps？

市面上大多数操控 iPhone 的方案只有两条路：
- **走开发者调试通道**（Xcode / WebDriverAgent / CoreDevice）：需要开启开发者模式、签名描述文件或绑定 Apple ID；
- **套一层电脑桌面镜像**（如 Mac 的 iPhone 镜像窗口）：把桌面单指针鼠标映射进窗口，在无头 Linux 上跑不起来，也无法直接发出独立双指手势。

`apple-hid-agent` 走的是第三条路——**纯物理蓝牙外设路径**：

1. 一块约 30 元的 **ESP32-S3** 刷入 [`ihidcore_hub.ino`](../firmware/ihidcore_hub/ihidcore_hub.ino)，通过标准低功耗蓝牙（BLE）和未越狱 iPhone 配对，向系统声明自己是一套合规的复合 HID 外设：
   - **多点触控板（Digitizer `0x0D`）**：同时上报多个带独立编号、绝对坐标（`0..10000`）和完整按下/移动/抬起生命周期的真手指触点；
   - **Unicode 直输（`0x10`）**：直接送出 UTF-16LE 字符，无需切换中英文键盘、不点屏幕虚拟键盘；
   - **标准键盘（`0x07`）与消费控制键（`0x0C`）**：负责 `Cmd+Space`、回车、退格与物理 Home 键。
2. iPhone 侧只需在系统设置打开 **「辅助功能 → 缩放」并保持 1×**，系统就会直接接收外部蓝牙多点触控报告——**免越狱、免装配套 App、免开开发者模式，也无需开启辅助触控小白点**。
3. 当你对着麦克风说“把地图顺时针旋转一下”时，固件不是在“拖鼠标”，而是让**两根独立触点同时落在屏幕上**，在 27 帧定时蓝牙 HID 报告中沿着对称圆弧同步转动，最后一起抬起。对 Apple Maps 而言，这和人手两根手指直接拧动屏幕没有本质区别。

---

## 二、一句话如何变成两根手指：端到端数据链路

```text
iPhone 画面 ──AirPlay──▶ UxPlay ──JPEG + 帧票据──▶ tools/skydive ──WebRTC H.264──▶ Skydive
Linux 麦克风 ──ALSA PCM（16 kHz 单声道）─────────▶ tools/skydive ──WebRTC Opus───▶ Skydive
Skydive ──动作 + 视频采集时间戳──▶ tools/skydive ──POST /api/kvm/input──▶ Hub
                                                                           │
                                                      USB 串口 v2 ◀────────┘
                                                           │
                                                           ▼
                                           ESP32-S3 ──蓝牙 HID（0x0D/0x10/0x0C）──▶ iPhone
```

有三个工程细节决定了这条链路能在公网下稳定跑通：

- **适配器隔离、单一串口持有者**：`tools/skydive/` 从不直接抢占 ESP32 串口，所有动作统一走本机回环的 `/api/kvm/input` 准入层，共享同一套控制代次（`X-Control-Epoch`）和急停开关。
- **WebRTC `BALANCED` 打包策略与覆盖网过滤（[`rtc_path.py`](../tools/skydive/rtc_path.py)）**：当远端 SDP Answer 只在第一个媒体段携带 ICE 候选时，`aiortc` 默认的 `MAX_BUNDLE` 会卡死超时，切到 `RTCBundlePolicy.BALANCED` 即可稳定连通（[`verify_bundle.py`](../tools/skydive/verify_bundle.py) 可离线复现两种行为）；同时 `public_path()` 会自动过滤 RFC 6598（`100.64.0.0/10`）等 VPN/Tailscale 地址段，避免 ICE 候选绕弯。
- **可选分机信令架构（[`linux_live.py`](../tools/skydive/linux_live.py)）**：如果浏览器登录态在你的 Mac / 笔记本上，而 AirPlay 投屏、ESP32-S3 和麦克风都在 Linux 主机上，控制机可以只保留登录令牌并经 SSH 交换一次 SDP，把 H.264 视频、Opus 音频、WebRTC 传输和 Hub HTTP 请求全部留在 Linux 端本地完成。

---

## 三、怎么防止“旧画面点歪”和“断流乱点”？

云端视觉模型从“看到画面”到“发出点击”必然存在几百毫秒延迟。如果直接把迟到的坐标打在当前屏幕上，页面一旦切换就会误点。

```text
Hub GET /api/kvm/frame  ──▶  (JPEG + X-Frame-Id + X-Control-Epoch + 宽高 + 帧龄)
                                        │
                                        ▼  PTS 重标到 1/30 s 编码时基
                        pending[pts] = Ticket(epoch, frame_id, W, H, expires)
                                        │
Skydive 返回动作 + capture_ntp_ms ──────┴──▶ frames.lookup(capture_ms) ──▶ 找回对应那一帧的票据
                                                                                  │
                                          POST /api/kvm/input（附 frame_id/epoch）◀┘
                                                       │
                      Hub 二次校验：控制代次一致 · 横竖屏方向一致 · 画面灰度差 MAD < 12 · 票据用完即毁
```

四道护栏层层兜底：

1. **视频时间戳精准回溯（[`bridge.py`](../tools/skydive/bridge.py)）**：适配器发送每一帧 H.264 前，将帧 PTS 对齐到 `1/30` 秒时基，并把 Hub 签发的 `Ticket` 存入 32 帧滑动表。模型吐出动作并附带 `input_video_capture_ntp_ms` 时，按时间戳精准找回模型**当时看到的那一帧**，绝不拿最新帧顶替。
2. **Hub 侧双保险校验（[`manual_control.py`](../src/iphone_hub/manual_control.py)）**：指令写入串口前，Hub 会复核控制代次、确认蓝牙 HID 方向与画面横竖屏一致、把此刻实时画面与票据缩略图做灰度平均绝对差比对（若 `MAD >= 12` 说明页面已变，直接 `409` 拒绝），并立刻作废旧票据，杜绝重复重放。
3. **取帧与手势严格互斥（`Source.io_lock`）**：ESP32 正在执行手势期间暂停拉帧并清空旧票据，手势结束后才重新发新票据。
4. **投屏断流自动静默拦截**：如果 AirPlay 休眠或短暂断流，适配器立刻清空全部旧票据，并向 WebRTC 续发深色 `"Waiting for live screen"` 占位画面维持时钟（最长等待 25 秒恢复）。**占位画面永不签发票据**，断流期间模型发来的任何指令都会被直接拦下，直到真实画面恢复（`verify_bundle.py` 内置超过 7 秒断流恢复回归测试）。

---

## 四、桌面键鼠模型如何学会双指缩放/旋转，以及为什么必须做长宽比角度换算？

Skydive 输出的是桌面计算机原语（`move`、`click`、`drag`/`release`、`scroll`、`press`、`text`），本身没有手机多指指令。[`phone_controls.py`](../tools/skydive/phone_controls.py) 把同一份精简约定同时注入模型上下文与本地分发器：

| 模型动作 | 映射到的 Hub `/api/kvm/input` 指令与保护 |
| --- | --- |
| `move` → 左键 `click` | `move` 只在本地记录光标位置；`click` 发出单次 `tap(x, y)`，并用移动时那一帧的票据校验。 |
| `move` → `drag` → `move` → `release` | 合并为一次 `swipe(x1, y1, x2, y2, 300)`；竖屏底部中央上滑自动映射为 `home`。 |
| `text` | 走蓝牙 HID Unicode `0x10` 直输（单次最高 128 个 UTF-16 码元，中英日韩混排直打，无需切键盘）。 |
| `press` `h / s / b / e / d` | `home`（向 Hub 发送时仅附带控制代次，不走画面静止校验，因此播放视频/动画时也能立即生效；熄屏无帧时的唤醒则由 `live.py` 在开播前直接调 `/api/kvm/input` 完成）· `spotlight`（`Cmd+Space`）· `back` · `enter` · `backspace`。 |
| `press` `i / o` | 双指张开放大 `pinch(100→270)` / 捏合缩小 `pinch(270→100)`，以最近 `move` 目标点或屏幕中央为中心，靠边等比缩半径，过近边缘直接拒绝。 |
| `press` `r / l` | 双指顺时针（`+45°`）/ 逆时针（`-45°`）旋转 `rotate`，同样支持指定中心与边缘安全半径保护。 |

### 关键几何细节：为什么直接传 `0° → 45°` 会把竖屏地图“拧歪并放大”？

ESP32 固件的 `gestureRotate(cx, cy, radius, deg1, deg2, ms)` 工作在 **HID 归一化坐标系 `[0, 10000] × [0, 10000]`**，让两个相对触点按 `(cx ± r·cos θ, cy ± r·sin θ)` 同步移动。

但在竖屏 iPhone（例如 `498 × 1080`，高宽比约 `2.17 : 1`）上，归一化坐标里的“正圆”投影到物理屏幕上是一个**被纵向拉长两倍多的竖椭圆**。如果直接从 `0°` 转到 `45°`，终点两指的物理距离会明显大于起点——Apple Maps 就会一边转一边放大。

代码在两层配合彻底消除了这个问题：

1. **主机驱动层采用对称起止弧段（[`SerialHID.rotate`](../src/iphone_hub/hid.py)）**：把有符号归一化角度 `degrees` 拆成 **`[-degrees/2, +degrees/2]`**（例如 `-11° → +11°`）。因为 `cos(-α) = cos(+α)` 且 `sin(-α) = -sin(+α)`，起止两端点的物理指距完全相等，首尾净缩放归零。
2. **适配器层按当前画面宽高比反算角度（[`tools/skydive/bridge.py`](../tools/skydive/bridge.py)）**：根据目标物理转角 $\theta_{\text{screen}}$（默认 `±45°`）与实时帧的 `width / height` 反解归一化角：

$$\theta_{\text{norm}} = 2 \cdot \arctan\!\left(\tan\!\left(\frac{\theta_{\text{screen}}}{2}\right) \cdot \frac{\text{width}}{\text{height}}\right)$$

代入竖屏 `498 × 1080` 与目标 `45°`，算出 $\theta_{\text{norm}} = 21.63° \rightarrow 22°$，主机最终发给固件 `rotate 5000 5000 2100 -11 11 600`，落在真机地图上恰好是一记利落的约 `45°` 顺时针双指旋转。

---

## 五、自己动手复现（先离线自检，再连真机）

### 第 1 步：先把 Hub 的单次点击跑通

按[快速开始](../README.zh-CN.md#quick-start)配好 ESP32-S3（蓝牙配对 **iHIDCore-Hub**）、打开 iPhone「辅助功能 → 缩放」并保持 `1×`、局域网镜像到 **iPhoneHub**。打开 [http://127.0.0.1:8765/](http://127.0.0.1:8765/)，先在计算器里用 Web KVM 点出一个 **7**，确认蓝牙、投屏、横竖屏都没问题再接模型。

也可以用两条只读命令自查本机接口（不保存图片）：

```sh
curl -fsS http://127.0.0.1:8765/api/kvm/status
curl -fsS -D - -o /dev/null http://127.0.0.1:8765/api/kvm/frame
```

双指旋转的 `POST /api/kvm/input` 请求示例（`frame_id` 与 `control_epoch` 须取自 `/api/kvm/frame` 响应头）：

```json
{"action":"rotate","cx":500,"cy":500,"radius":210,"degrees":22,"ms":600,"frame_id":"<X-Frame-Id>","control_epoch":"<X-Control-Epoch>"}
```

### 第 2 步：运行全套离线回归测试（免登录、不联网、不碰真机）

安装 [uv](https://docs.astral.sh/uv/)，在仓库根目录运行（需先 `uv sync` 生成 `.venv`，或通过 `HUB_PYTHON` 指定 Hub 解释器）：

```bash
./skydive.command --offline-test
```

脚本会在临时端口拉起一个模拟 Hub，依次运行：
- **`verify_bundle.py`**：本地双端 aiortc WebRTC 回环测试，复现 `MAX_BUNDLE` 超时并验证 `BALANCED` 连通、H.264 解码与点击 ACK、以及原生 Opus 音频 + H.264 视频在模拟断流超过 7 秒期间自动作废旧票据并在恢复后无缝续传；
- **`verify.py`**：用真实 `TimedH264Encoder` 与 SDK 动作投影测试 `tap`、`swipe`、`scroll`、多语言 `type`、底边上滑 `home`、全部 5 个快捷键、双指 `pinch`、双向宽高比换算 `rotate`、越界拦截、只观察模式以及重复指令拒绝。

### 第 3 步：启动真机文本或实时语音模式

```bash
# 检查本地 Hub 就绪（若 Hub 在远程 Linux，先 export IPHONE_HUB_SSH=你的SSH别名）
./skydive.command --check

# 首次使用第三方客户端独立登录授权
./skydive.command --login

# 方式 A：文本任务（交互模式，回车仅观察，按 1 允许执行，输入 YES 确认）
./skydive.command

# 方式 B：原生实时语音 + 投屏（Linux ALSA 麦 -> Opus，片中同款）
SKYDIVE_MIC=default ./skydive.command --voice --seconds 30

# 方式 C：分机模式（控制机保存令牌，Linux 端跑媒体与麦）
IPHONE_HUB_SSH=my-linux-hub ./skydive.command --remote-voice --seconds 30
```

更多参数、分机部署步骤和急停方式（本机或已有 8765 隧道时用 `IPHONE_HUB_SSH="" ./skydive.command --stop`，无本地隧道的 `--remote-voice` 保留 `IPHONE_HUB_SSH=my-linux-hub ./skydive.command --stop`，或在 Web KVM 按 `Esc`）请见 [`tools/skydive/README.md`](../tools/skydive/README.md)。

---

## 六、边界提醒与源码索引

- **第三方客户端边界**：`tools/skydive/` 使用非官方客户端 [openai-skydive](https://github.com/kevinjosethomas/skydive)（`0.1.2`），账号资格、服务端点与接口兼容性可能随上游变化。
- **隐私与确认**：开启联网会话后，手机投屏画面（以及语音模式下的麦克风环境音）会经 WebRTC 传给 Skydive。请始终使用测试页面、关闭隐私通知、保持 Hub 仅监听 `127.0.0.1`。
- **回执不等于业务结果**：串口与 HTTP 回执只代表 ESP32 已收到指令，无法替代肉眼核对屏幕；急停也不能撤回已发出的动作。

| 层级 | 本仓库实现入口 |
| --- | --- |
| 蓝牙 HID 报告描述符、5 指 `0x0D`、`gesturePinch` 与 `gestureRotate` | [iHIDCore-Hub 固件](../firmware/ihidcore_hub/ihidcore_hub.ino) · [ios-ble-hid-multitouch](https://github.com/chenshaorong0118/ios-ble-hid-multitouch) |
| UTF-16LE 文字直输（`0x10`）、键盘（`0x07`）与 Home（`0x0C`） | 固件 `sendUtf8Fast` / `tapConsumer` · [ios-ble-hid-unicode](https://github.com/chenshaorong0118/ios-ble-hid-unicode) · [ios-ble-hid-telephony](https://github.com/chenshaorong0118/ios-ble-hid-telephony) |
| 带编号串口 v2 驱动与对称弧段 `rotate` | [`SerialHID`](../src/iphone_hub/hid.py) · [串口 v2 协议](hardware-and-protocol.md) |
| 取帧时效、灰度 MAD 校验、方向一致性与急停 | [`UxPlay 启动脚本`](../scripts/uxplay-runner.sh) · [`screen.py`](../src/iphone_hub/screen.py) · [`manual_control.py`](../src/iphone_hub/manual_control.py) |
| 本机 HTTP KVM / MCP 路由与旋转回归测试 | [`server.py`](../src/iphone_hub/server.py) · [`mcp_tools.py`](../src/iphone_hub/mcp_tools.py) · [`test_skydive_rotate.py`](../tests/test_skydive_rotate.py) |
| 独立隔离的 Skydive 实验适配器与离线 WebRTC 测试 | [`tools/skydive/`](../tools/skydive/) · [`skydive.command`](../skydive.command) |

如果你想在 Mac 上通过苹果自带的「iPhone 镜像」窗口操作而非 ESP32-S3 + Linux Hub，可另见 [macOS 投屏触控层](https://github.com/chenshaorong0118/skydive-iphone-ipad)。本次语音旋转地图实拍直接走本仓库 Hub 的物理蓝牙 HID 链路。
