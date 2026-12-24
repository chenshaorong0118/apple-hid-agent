# MCP 与 Web KVM（Issue #15、#16）

旧脚本请先看[带票操作、结果判读和直连](control-api.md)。`/api/hid` 与 KVM 共用一次性票据。MCP 工具清单不随兼容接口扩展。

一个 `hub serve` 进程拥有屏幕和 HID 设备；Web 与 MCP 共用它。MCP 是物理设备接口，不做意图规划，不内置个人助理、日程、通用命令或 fast-step。可选的本机分页笔记仅存设备与应用布局。不要求安装 MCP 依赖即可在 Web Console 使用 KVM。

## Web KVM：无模型 API Key 也能手控

启动 `hub serve`，在本机打开 Web Console 并点击「手动 KVM · 无需模型 Key」。屏幕镜像和 BLE 配对仍需按现有说明完成。

- 鼠标点按、拖拽走原生 HID 0x0D；在当前可写焦点输入一行文字，用原生 HID 0x10 直输中文、Emoji，不用剪贴板、不自动按 Enter。拒绝换行、控制字符和超过单次上限的输入，不自动切块或重试。每次文字最多 128 个 UTF-16 单元。
- 手势绑定实际显示的 JPEG。网页仍按画面本身的 3 秒新鲜度注销预览和手势；服务端的 15 秒票据不会延长页面上冻住的画面。黑帧、断流、探测失败、投屏代次变化、画面尺寸或坐标动作的 HID 方向不匹配，都会拦截。普通 MJPEG 预览和 1A 的 VFR 处理不变。
- Home 是无坐标的唤醒尝试，可以在没有画面时使用，不解锁手机。急停先取消待发手势和票据，再请求停止当前运行和 AI 通话；不会默认挂断，也不能撤回已发到串口的命令。急停后控制权持续锁定。取消网络请求无法替代急停。
- “零 Key”指不需要模型提供商的 API Key，不等于关闭 Web 鉴权或暴露到公网。已有自动任务的确认保护保持不变；无语义的坐标工具不会识别支付、购买等高风险画面，外部客户端需在这些动作前让人确认。

## 急停后如何恢复

1. 在 Web 控制台按 Esc 或点击急停，也可以从 MCP 调用 `phone_stop`。当 `stopped=true` 时，当前服务拒绝新输入、Home、翻页、新任务、AI 语音和物理挂断。仍可查看镜像和状态。`abort_inflight=false` 表示板子可能继续执行已经收到的手势和文字。先检查手机是否已经完成该动作。
2. 使用 Linux 宿主机本地回环地址打开控制台。查看 `hub serve` 启动消息中的 `Operator rearm key file` 路径。如由 systemd 管理，可在宿主机查看 `journalctl --user -u iphone-hub-web -b` 的最近一次启动消息。在主机上读取该文件，在本地页面输入密钥并点击「恢复控制」。普通 Web 登录和 MCP 凭据均不能替代它。请勿把内容粘贴到对话、网址或日志。
3. 若旧任务或语音还在结束，等待完成后再确认。每次急停与成功恢复都会作废先前的画面票据。恢复后重新观察，之前的动作不会自动续跑。普通停止任务与本页暂停不锁定整台设备。

恢复仅通过本机 `POST /api/kvm/rearm` 接受当前 `control_epoch` 和独立 `operator_token`。MCP 未开放该路由。启动时为当前进程生成临时密钥，正常退出时清理。嵌入式调用 `create_server` 需显式使用 `operator_access(server)` 上下文启用恢复。锁存覆盖当前 daemon 生命周期，刷新、取帧、客户端重连均不会解锁。重启 daemon 会建立新会话。请将宿主账户、文件和原始串口访问限制给受信任的操作者，同账户进程与直连硬件不受 HTTP 权限隔离。

## MCP：stdio 或 Streamable HTTP

在同一主机运行 `hub serve` 后，为使用 MCP 的环境安装额外依赖，例如 `uv sync --extra mcp`。

- stdio：从 MCP 客户端启动 `hub mcp --transport stdio`。标准输出仅用于 MCP 协议，日志走标准错误。
- Streamable HTTP：在安全的本地环境中设独立的 `MCP_BEARER_TOKEN`，然后运行 `hub mcp --transport streamable-http`。默认地址为 `http://127.0.0.1:8766/mcp`；可用 `MCP_PORT` 改端口。由客户端在 `Authorization: Bearer …` 头里传入，不要把 Token 放进 URL、浏览器存储、日志或示例文件。HTTP 仅环回，校验 Host/Origin；Web cookie 不能用于 MCP。已有 Web 后端 Token（`WEB_API_TOKEN`）与 MCP Token 各有用途。
- MCP 只调用本机守护进程的固定接口。守护进程不可用时直接报错，不另开硬件连接；命令发出后响应丢失，结果可能不明。先重新观察，不自动重发。

## 工具边界

MCP 客户端（如启用 `use_structured_content=True` 的 OpenAI Agents SDK）请确认将 `ImageContent` 图像块传给视觉模型，避免只传结构化 JSON 而丢失截图。

| 工具 | 行为 |
| --- | --- |
| `phone_screen`、`phone_status` | 返回有效屏幕和最小设备状态；`phone_status` 不返回通话转录、密钥或输入原文。 |
| `phone_tap`、`phone_swipe`、`phone_multitouch`、`phone_type`、`phone_home` | 单次物理操作。坐标是整数 0–1000。多点仅支持当前固件现有的双指捏合，不提供任意五指轨迹。屏幕相关动作需新鲜画面凭据。 |
| `phone_call_start`、`phone_call_nudge`、`phone_call_status`、`phone_call_hangup` | 为手动通话启动语音会话，不启动规划器代拨。语音仍需原有 Key。挂断需要本地人工确认同机，找不到可靠挂断控件就停止。 |
| `phone_stop` | 停止受管操作与 AI 通话，不等价于结束手机系统通话。 |

### 通话期间的控制权

`phone_call_start` 成功返回私有的 `call_lease_id`。需要同一通话的写权限时，每次调用 `phone_screen`、`phone_status`、手势、输入、`phone_home`、`phone_read_list`、`phone_call_nudge` 或 `phone_call_hangup` 都传入它。挂断会先停止语音，设备结果看 `hung_up`，为 `null` 时不要重试。会话结束、换代或急停后旧凭据作废。仅在当前任务内存中保存，不要写入设备笔记、脚本、日志或网址。

这与 `phone_lease` 的只读检查授权分开。MCP 无权确认同机、解除急停或申请独立的屏幕写权限。使用本地控制台核对投屏、BLE 和 HFP，详见[通话控制权和凭据](control-api.md#call-ownership)。其他客户端可以看只读预览或急停。

`phone_screen` 和 `/api/kvm/frame` 签发的 `frame_id` 最长有效 15 秒，仍为单次票据，消费或急停等事件可提前作废。动作发出前，服务端独立检查当前最新画面是否仍在 3 秒内、可用且与出票时同一投屏代次、相同尺寸。相同页面的 VFR 新帧不会延长原票据的时限。

画面对比忽略顶部约 5% 状态栏，计算 64×140 灰度缩略图的平均绝对差（MAD ≥12 拦截）。这能容忍轻微重编码噪点、时钟和光标变化，不能证明每个控件或焦点不变。局部或低对比变化可能低于阈值；进入新页面、焦点不明或收到拒绝时，请重新取屏确认，不重放旧坐标。

`phone_call_status(include_transcript=false)` 默认不回转录。只在客户端显式传布尔值 `true` 时提供当前或最近会话的脱敏对话条目，不给原始音频、内部指令或 DTMF。脱敏有边界：不保证从自由文本里识别所有身份信息，分享前请检查。仅把 MCP Token 交给你授权操作设备并读取这些内容的客户端。

## 动作后取屏与列表翻读

原 12 个工具保留。只有上表中的五个屏幕操作增加可选布尔参数 `return_screen`。省略或传 `false` 时回包不变。另增 `phone_read_list`、`phone_lease` 和三个 `phone_memory_*` 工具。

例：客户端把 `phone_screen()` 返回的两个凭据填入一次点按：

```json
{"x":420,"y":600,"control_epoch":"<当前代次>","frame_id":"<当前票据>","return_screen":true}
```

- 只有 `ok=true` 且 `outcome_unknown=false` 的 HID 回执才触发取屏。MCP 顶层 `ok` 表示动作结果，`screen.status` 单独表示取屏结果。只有 `ready` 才有原生 JPEG（MCP ImageContent）和 `screen.frame_id`、`screen.control_epoch`。后续动作只取这两个字段，不要整段回传。
- 落稳要求出手后产生的新帧；静止 VFR 可以只来一帧并保持安静 320 ms，不用等第二次刷新。始终校验 3 秒新鲜度、相同投屏代次和尺寸。没有新帧或未能落稳就不签票，动作仍可能已经成功。下次用 `phone_screen` 重新观察，不补发前一动作。
- `phone_read_list(frame_id, control_epoch, max_pages=4, direction="up")` 最多 **4 页含当前页**，最多 3 次居中竖向滑动，方向可选 `up` / `down`。不接受自定义轨迹。即使只想读列表，也会真实滚动，不会滚回原位，且不能保证列表控件对滑动没有其他响应。
- 按首次出现顺序给出原生 JPEG 和 `frames` 元数据，由外部模型读图，无本地 OCR。连续不变、回到已见页、限额或中断都提前停。`pages` 是去重后的图数，`swipes` 是已确认的滑动数。原始 JPEG 合计最多 1400 KiB，批次预算 8 秒；这不是对底层 I/O 的硬实时保证。
- 检查 `reason`、`outcome_unknown` 和 `final`。不完整的列表可能只有部分图，早期页仅作历史观察。仅 `final` 中的新凭据可继续操作，`final.index` 是对应图像的从零开始的序号，不一定是最后一项。无末帧票据、断流或结果不明时重新观察，不自动重放列表。

## 只读租约

租约由一个守护进程统一执行，不依赖 HTTP 会话。没有租约时旧客户端无需增加参数。使用者应先获得本人对任务的授权，尤其不能由模型自行扩大只读任务范围。

1. 从 `phone_status()` 取 `control_epoch`。调用 `phone_lease(operation="acquire", control_epoch=…, label="查看列表")`，默认不允许翻页。**仅在本人明确允许翻页**时，在申请中加布尔值 `allow_list=true`。
2. 取得新的 `control_epoch` 和私密 `lease_id` 后重新取屏。只读期间可查状态和取屏。唯一可选的动作例外是调用 `phone_read_list` 时同时提交本租约的 `lease_id` 与当前两项画面凭据。直接滑动、点按、输入、Home、通话操作、启动自动化和记忆写入均不放行。Web Console 显示任务标签，不显示持有凭证；标签勿含隐私。
3. 调用 `phone_lease(operation="release", control_epoch=…, lease_id=…)` 释放。申请、释放、120 秒过期或急停会使旧票据失效。有效期结束不能继续使用原凭证。收到急停或租约失效后停止任务，不主动续接。已有自动任务、输入或语音通话占用时请等待，不能抢占。

这不是 OS 级设备权限隔离；不要让其他程序绕开守护进程直连硬件。持有 MCP 权限的调用方也可以急停，不能把它当成对恶意客户端的用户身份验证。

## 可选本地设备笔记

默认关闭。在守护进程设置 `IPHONE_HUB_MEMORY_ENABLED=1` 后启用；设回 `0` 再重启只关闭读写，不删除文件。按设备配置不同的 `IPHONE_HUB_MEMORY_DEVICE`（默认 `default`）。文件位于 `$XDG_DATA_HOME/iphone-hub/device-memory/<device>/`，未设置时使用 `~/.local/share` 作为数据根目录。勿放进仓库、云同步目录或共享路径。笔记目录 `0700`，文件 `0600`；每个应用一份 JSON，通用设备说明放 `about-you.json`。只在服务停止后手工编辑，保留字段、锁和权限；直接文件编辑不参与服务端并发控制。

- `phone_memory_list()` 仅列页名及摘要。`phone_memory_read(page="settings")` 返回整页及版本；或用 `phone_memory_read(query="设置")` 跨页检索，按字符二元组匹配，主题命中加 0.5，不连接向量库。读取内容会交给 MCP 客户端，是否再发给远程模型由客户端决定。
- 新建示例：`phone_memory_write(page="settings", revision="new", lines=[{"text":"蓝牙入口在设置首页"}])`。已有页传最近一次读取的 `revision`。默认 `append`；`update` 按行 ID 修改，`replace` 重写未锁行。冲突先重读，不覆盖较新的用户编辑。返回 `preserved_locked_ids` 标明保留的锁行。整页被锁就拒写。
- 不传 `author`、`locked`、系统时间或文件路径。每条 1–300 字；敏感词、验证码、长数字、卡号、密钥等会使整笔写入失败。过滤不能代替数据最小化，勿把私人偏好、联系人、通话、消息或屏幕内容当作设备笔记写入。
- 只有机主通过本机 `POST /api/kvm/memory/owner` 管理锁，需要事先设置独立 Web 凭据，并在请求头显式提供 Web Bearer；不要把该凭据给模型，不接受以 URL 或网页 Cookie 代替。示例请求体：`{"page":"settings","revision":"<当前版本>","mode":"update","lines":[{"id":"<行 ID>","locked":true}]}`。MCP 工具不能代为解锁。

## 单次自动任务的点按缓存（Step B，默认关闭）

仅在本地 `AgentLoop` 使用。将 **`IPHONE_HUB_ACTION_CACHE_ENABLED=1`** 设在运行任务的进程中才开启；未设置、`0` 或其他值均关闭。由 `hub serve` 执行的任务要在守护进程中配置并重启，`hub run --direct` 则读当前进程配置。不要让直接模式与守护进程同时操作同一设备。API 请求不能打开开关；自动代拨、MCP 工具和手动 KVM 不使用该缓存。

例如，模型依次点按「目录 → 下一页 → 返回」，连续两次完成同一模式后，模型第三次点中「目录」时，本机才可尝试「下一页 → 返回」。要求相同锚点后的 **1–4 次**有文字的单击序列全部相同且位置接近。原来的重复和循环保护优先，即使模式相同也可能中断。不截取共同前缀，不代输文字，不滑动，不重放旧坐标。缓存仅在本次任务内有效，不写入设备笔记。

- 每步重新对当前画面做全屏 OCR，不复用旧树；在上次位置半径 60（坐标 0–1000）内查找唯一的同名文字，按本次识别的中心点按。目标置信度至少 0.80，任一行低于 0.50 时不接管。点击前复核整张图，点击后须有明确 HID 回执及新画面变化；保留步数、停止、断流、黑帧、代次和 3 秒新鲜度保护。
- 学习和接管每一步都检查目标及全屏 OCR。价格或支付提示（如 `¥`、`$`、支付、付款、购买、转账、pay、buy）、通话提示或疑似通话控件组合（如「来电」「掛掉」「FaceTime Audio」「Answer」「静音 + 免提」）都会中断缓存。仅有「Phone」页标题不代表正在通话。发送按钮也不作为缓存目标。
- 目标不确定或出现风险时，丢弃整条候选链，重新取图交给模型，不能因提示消失自动续点。即使第一步已成功，第二步前也会重新检查。画面不可用、回执不明或急停时停止操作。此规则只约束缓存，不替代常规模型操作的确认流程。纯图标、OCR 漏字和未覆盖的语言仍可能漏判，不应用于交易、通话等高风险操作。

## 离线验证

Windows 本地测试建议使用 Python 3.13，在 PowerShell 中先设置 `$env:PYTHONUTF8 = "1"`，再运行 `uv sync --locked --python 3.13 --extra dev --extra all`。本机 Python 3.12 曾在动作缓存测试中报 `No new settled frame`。设备笔记依赖 POSIX 文件锁和目录描述符，相关测试及伪终端测试在 Windows 跳过，由 Linux CI 覆盖。

依赖已经缓存时，使用 `uv sync --offline --frozen --extra dev --extra mcp --extra ocr`，然后运行：

```sh
uv run --no-sync python -m pytest -q tests
node --test tests/*.cjs
uv run --no-sync python -m compileall -q src tests
git diff --check
```

保护文件逐字节对照使用原公开基准 `0494018`，测试替换真实屏幕、HID、语音和模型连接，不需要访问 iPhone 或调用模型。

Step A 的动作后取屏、列表、租约和设备笔记不调用 OCR。默认安装和 `--extra mcp` 都不包含 RapidOCR 或 ONNX Runtime。CI 的 `mcp-no-ocr` 在轻量环境验证这些入口。Step B 的本机点按缓存需要 OCR，请用 `uv sync --extra mcp --extra ocr`。
