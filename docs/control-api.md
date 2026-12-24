# Ticketed input and script migration / 控制脚本迁移

## Breaking change

Upgrade the daemon and CLI together. Start `hub serve` before using the CLI. A missing daemon fails closed. Existing KVM and MCP actions keep their own schemas. The legacy `POST /api/hid` route now checks the original single-use picture and its control epoch. Check `GET /api/kvm/status` for `control_capabilities.hid_version == 2`. An older server can ignore extra fields. Never probe compatibility with a write.

先升级守护进程和 CLI，启动 `hub serve`。旧脚本缺票会收到 HTTP 400、`code=observation_required` 和迁移提示，设备不会动作。票据已消耗、过期、代次变化或画面漂移时，重新观察再决定下一步。不要把旧坐标配给一张刚抓的新图。普通预览和 MJPEG 不签发操作票。

## Observe, decide, act once / 观察后只操作一次

Use a new private filename for each JPEG. The CLI never overwrites a file. This example asks the operator for coordinates based on the saved image. It requires the installed `hub` CLI. Choose a point in normalized units from 0 to 1000 on each axis. If the ticket expires, discard the plan.

```python
import json
import subprocess
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as folder:
    image = str(Path(folder) / "view.jpg")
    ticket = json.loads(subprocess.check_output(["hub", "observe", "--output", image]))
    x, y = input(f"Inspect {image} and enter x y (0..1000) > ").split()
    subprocess.run(["hub", "tap", x, y, "--frame-id", ticket["frame_id"],
                    "--control-epoch", ticket["control_epoch"]], check=True)
```

- HTTP clients read `X-Frame-Id` and `X-Control-Epoch` from the **same** `GET /api/kvm/frame` JPEG. Include `frame_id` and `control_epoch` in the JSON object. Use `Authorization: Bearer …` if configured. Do not put credentials in a query string. Each write consumes the observation. The source must still match when the hub commits the command.
- 点击、长按、滑动、缩放、旋转、文字、按键、清空、返回和方向设置均需原票。唤醒用的 `home` 可只传当前 `control_epoch`。`{"action":"status"}` 是只读请求。发送文字不会默认按回车。旧版 `type` 显式指定 `enter=true` 时，服务端在文字确认后等待新生产的画面并复查，无法确认则不按回车。新脚本宜分两次观察、独立提交。
- 票据最多保留 15 秒，提交时当前帧年龄最多 3 秒，同代次、同尺寸，去掉顶部 5% 后平均绝对灰度差必须小于 12。缓存点击另查整张 JPEG 字节一致。模型报告完成与设备实际达成目标分开记录。

## Interpret the result / 结果判读

| Field | Meaning |
| --- | --- |
| `outcome=sent` | The command was acknowledged. A later screen timeout leaves this intact. |
| `outcome=rejected` | This command did not take effect. Check the reason before planning again. |
| `outcome=outcome_unknown` | The device may have acted. Stop. Never resend the action automatically. |
| `partial=true` | A confirmed prefix exists. Inspect `steps`. A rejected suffix gives `outcome=partial`, an uncertain suffix gives `outcome_unknown`. |
| `observation` | Separate status such as `not_attempted`, `ready`, `timeout` or `interrupted`. |
| `goal_verification` | `unverified`, `model_reported` or `verified` for a separately verified result such as call release. |

若串口回执不明，所有旧票作废，包括 Home 在内的后续动作暂停。必须观察到事件后由接收端新生产的可信帧。仅查询状态不能解除限制。若客户端丢了 HTTP 回复，守护进程可能已成功执行，客户端仍须中止、重新同步、人工或业务核对。禁止自动重试整组命令。保留 `ok` 与 `outcome_unknown` 字段。

## Explicit direct mode / 显式独占直连

Use `hub status --direct` or `hub run "..." --direct` only when the daemon has released the board. The daemon claims the device before the first serial open. A disconnect leaves ownership unchanged. Linux automatic serial discovery reserves the full inventory. Explicit Linux ports also lock their resolved device path. Windows reserves one board per host user. A process exit releases the OS lock. The lock coordinates cooperating hub processes. It cannot stop unrelated programs with physical port privileges.

直连脚本用 `hub observe --direct --output new-view.jpg` 启动一个进程。读 stdout 第一行 JSON，检查图像后把同一行的 `frame_id`、`control_epoch` 和动作参数组成一行 JSON 写入该进程 stdin。读下一行结果，然后退出。关闭 stdin 可取消。单独启动 `hub tap --direct` 无法继承上个进程的票。加 `--mock` 可离线试运行。

```python
import json
import subprocess
import tempfile
from pathlib import Path

with tempfile.TemporaryDirectory() as folder:
    image = str(Path(folder) / "mock.jpg")
    with subprocess.Popen(["hub", "observe", "--mock", "--direct", "--output", image],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as hub:
        view = json.loads(hub.stdout.readline())
        action = {"action": "back", "control_epoch": view["control_epoch"], "frame_id": view["frame_id"]}
        reply, _ = hub.communicate(json.dumps(action) + "\n", timeout=10)
        print(json.loads(reply))
```


## Screen writer

A single manual request can act on an idle device with a valid ticket. For a multi-step screen task, hold one writer for the task. The daemon serializes physical input. A different client cannot queue input, change routing or take over an active task. Other clients can still use emergency stop or view a JPEG with `X-Ticket-Pool: observer`. This response has `X-Frame-Read-Only: true` and no frame ID. It cannot clear an uncertain-write fence.

1. Check `control_capabilities.writer_endpoint` and `control_epoch` in `GET /api/kvm/status`. Send `{"operation":"acquire","control_epoch":"…"}` to `POST /api/kvm/writer`.
2. Keep the returned `writer_token` private. Include `X-Writer-Token` on subsequent frame, input and writer requests, alongside any configured daemon authentication. Use the **new** epoch and a fresh frame ticket for each action. Never reuse the pre-acquisition image.
3. To renew, post `{"operation":"renew","control_epoch":"…"}` with the grant. In a cleanup block, post the same body with `"operation":"release"`. Release rotates the epoch again. Lost replies require resynchronization. Never resubmit a gesture.

写权限按任务分配。获取和释放均换代，旧票失效。授权检查或同任务音频工作会刷新 120 秒空闲期限，过期后在下次检查时撤权。服务端检测到授权或写入响应无法送达时撤回对应权限。普通 HTTP 请求之间没有持续连接，关掉浏览器不能保证立即交回控制权。需要马上接管时先急停，等任务、写入和语音结束后，在本机用独立密钥恢复，再观察。已发给固件的手势可能继续执行。只读检查仍使用 `/api/kvm/lease`，允许有限翻页时另需显式授权。

## Call ownership

Verify the mirrored screen, BLE link and selected HFP phone together **before** automatic dialing or a physical hangup. Open the local loopback Web console and click **我已核对同一部手机**; the page automatically sends the per-process operator token injected only into local loopback HTML. The host-only endpoint `POST /api/kvm/confirm-device` consumes the current `frame_id`, `control_epoch` and `operator_token`. The operator makes the association. Link readiness alone is insufficient. Verify again after an observed disconnect, source or route change, stop or daemon restart. Use manual dialing if you cannot confirm all three links.

`POST /api/call/start` grants its caller a private `writer_token` for that call. The voice session and its dial worker share ownership. Pass the grant on subsequent call controls and same-task input. A public call ID grants no control. The Web console keeps the grant in page memory. The MCP equivalent is `call_lease_id` from `phone_call_start`. Never send the operator key to a model. See [MCP guidance](mcp-kvm.md).

```sh
# Start a voice bridge for a manually placed call. Choose a new path in a private directory.
hub call --channel manual --audio bluetooth --brief "Check audio quality" --detach --writer-file ./call.json
hub status --writer-file ./call.json
# Stop the voice bridge. The native call can remain active.
hub call-stop --writer-file ./call.json
```

`--detach` 未指定文件时，CLI 会新建临时文件并在标准错误流提示路径。显式文件要求路径尚不存在，POSIX 权限为 0600。文件绑定守护进程地址。后续取图、输入、提示、DTMF、停止或挂断命令均可用 `--writer-file` 指定。会话结束后删除这个私有文件，不要同步、提交或分享。授权失效时请检查手机，不能靠旧文件接管新通话。

本机确认只针对当前观察到的连接组合。系统无法证明三条链路的物理身份，也无法检测所有瞬间断开后复用同一标识的情况。`hub hangup --direct --confirm-device` 仅供独占设备且已人工核对同机的操作者使用。停止语音、发出挂断点击和原生通话结束是三个独立结果。检查 `hangup.hung_up`，无法确认时不要连点。
