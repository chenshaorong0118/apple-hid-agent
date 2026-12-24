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
