# MCP 与 Web KVM（Issue #15）

一个 `hub serve` 进程拥有屏幕和 HID 设备；Web 与 MCP 共用它。MCP 是物理设备接口，不做意图规划，不内置记忆、日程、通用命令或 fast-step。不要求安装 MCP 依赖即可在 Web Console 使用 KVM。

## Web KVM：无模型 API Key 也能手控

启动 `hub serve`，在本机打开 Web Console 并点击「手动 KVM · 无需模型 Key」。屏幕镜像和 BLE 配对仍需按现有说明完成。

- 鼠标点按、拖拽走原生 HID 0x0D；在当前可写焦点输入一行文字，用原生 HID 0x10 直输中文、Emoji，不用剪贴板、不自动按 Enter。拒绝换行、控制字符和超过单次上限的输入，不自动切块或重试。每次文字最多 128 个 UTF-16 单元。
- 手势绑定实际显示的 JPEG。网页仍按画面本身的 3 秒新鲜度注销预览和手势；服务端的 15 秒票据不会延长页面上冻住的画面。黑帧、断流、探测失败、投屏代次变化、画面尺寸或坐标动作的 HID 方向不匹配，都会拦截。普通 MJPEG 预览和 1A 的 VFR 处理不变。
- Home 是无坐标的唤醒尝试，可以在没有画面时使用，不解锁手机。急停先取消待发手势和票据，再请求停止当前运行和 AI 通话；不会默认挂断，也不能撤回已发到串口的命令。网页急停后需主动恢复手动 KVM，不能靠后台轮询解锁。不要把取消网络请求当成急停。
- “零 Key”指不需要模型提供商的 API Key，不等于关闭 Web 鉴权或暴露到公网。已有自动任务的确认保护保持不变；无语义的坐标工具不会识别支付、购买等高风险画面，外部客户端需在这些动作前让人确认。

## MCP：stdio 或 Streamable HTTP

在同一主机运行 `hub serve` 后，为使用 MCP 的环境安装额外依赖，例如 `uv sync --extra mcp`。

- stdio：从 MCP 客户端启动 `hub mcp --transport stdio`。标准输出仅用于 MCP 协议，日志走标准错误。
- Streamable HTTP：在安全的本地环境中设独立的 `MCP_BEARER_TOKEN`，然后运行 `hub mcp --transport streamable-http`。默认地址为 `http://127.0.0.1:8766/mcp`；可用 `MCP_PORT` 改端口。由客户端在 `Authorization: Bearer …` 头里传入，不要把 Token 放进 URL、浏览器存储、日志或示例文件。HTTP 仅环回，校验 Host/Origin；Web cookie 不能用于 MCP。已有 Web 后端 Token（`WEB_API_TOKEN`）与 MCP Token 各有用途。
- MCP 只调用本机守护进程的固定接口。守护进程不可用时直接报错，不另开硬件连接；命令发出后响应丢失，结果可能不明。先重新观察，不自动重发。

## 工具边界

| 工具 | 行为 |
| --- | --- |
| `phone_screen`、`phone_status` | 返回有效屏幕和最小设备状态；`phone_status` 不返回通话转录、密钥或输入原文。 |
| `phone_tap`、`phone_swipe`、`phone_multitouch`、`phone_type`、`phone_home` | 单次物理操作。坐标是整数 0–1000。多点仅支持当前固件现有的双指捏合，不提供任意五指轨迹。屏幕相关动作需新鲜画面凭据。 |
| `phone_call_start`、`phone_call_nudge`、`phone_call_status`、`phone_call_hangup` | 接管现有语音会话、不启动规划器代拨。模型语音路径仍需原有 Key。挂断报告以原生挂断结果为准；找不到可靠挂断控件就不盲点。 |
| `phone_stop` | 停止受管操作与 AI 通话，不等价于结束手机系统通话。 |

`phone_screen` 和 `/api/kvm/frame` 签发的 `frame_id` 最长有效 15 秒，仍为单次票据，消费或急停等事件可提前作废。动作发出前，服务端独立检查当前最新画面是否仍在 3 秒内、可用且与出票时同一投屏代次、相同尺寸。相同页面的 VFR 新帧不会延长原票据的时限。

画面对比忽略顶部约 5% 状态栏，计算 64×140 灰度缩略图的平均绝对差（MAD ≥12 拦截）。这能容忍轻微重编码噪点、时钟和光标变化，不能证明每个控件或焦点不变。局部或低对比变化可能低于阈值；进入新页面、焦点不明或收到拒绝时，请重新取屏确认，不重放旧坐标。

`phone_call_status(include_transcript=false)` 默认不回转录。只在客户端显式传布尔值 `true` 时提供当前或最近会话的脱敏对话条目，不给原始音频、内部指令或 DTMF。脱敏有边界：不保证从自由文本里识别所有身份信息，分享前请检查。仅把 MCP Token 交给你授权操作设备并读取这些内容的客户端。

## 离线验证

依赖已经缓存时，使用 `uv sync --offline --frozen --extra dev --extra mcp`，然后运行：

```sh
uv run --no-sync python -m pytest -q tests
node --test tests/*.cjs
uv run --no-sync python -m compileall -q src tests
git diff --check
```

保护文件逐字节对照使用原公开基准 `0494018`，测试替换真实屏幕、HID、语音和模型连接，不需要访问 iPhone 或调用模型。
