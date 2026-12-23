# Device benchmarks · 真机实测

[English](../README.md#benchmarks) · [简体中文](../README.zh-CN.md#benchmarks)

[Machine-readable experiments · 跨实验数据与失败记录](benchmarks/v1/README.md) · [JSON manifest](benchmarks/v1/manifest.json)

## Recorded Real-Device Benchmarks

Each row describes an archived real-device run (Linux + ESP32-S3 unless noted). Synthetic tests do not establish real-device success rates.

| Benchmark / Trace | Device | Key Metrics | Outcome |
| :--- | :--- | :--- | :--- |
| **Settings → General → About (Gemini 4 Live MEDIUM, 5× consecutive)** | iPhone (Portrait, no local OCR, masked KVM) | 5/5 passed · target page P50 **`6.71 s`** (min `6.10 s`) · verified P50 **`7.94 s`** (min `7.00 s`) | **5/5 `done` · 0 retries** |
| **Dynamic Weather Radar + Ease-Out Scroll + Live Warmup (`main@17a0f62`)** | iPhone (Portrait, `LIVE_GRID_RECOVERY=1 --precise-scroll`) | Total **`9.12 s`** · dynamic `settle_ms` **`103–244 ms`** · ease-out lift drift MAD **`0.05`** · 0 screenshots on disk | **`done` · 0 errors** |
| [Notes Multilingual + Emoji](benchmarks/2026-12-10/run-20261210-001443-ipad-notes.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **22.5 s** · Peak RSS 428.5 MB | `done` · 0 errors |
| [Settings → About (Cloud Jev)](benchmarks/2026-12-10/run-20261210-002525-ipad-jev-about.json) | iPad mini A17 Pro (Landscape) | 5 rounds · **23.6 s** · Jev P50 **`428.8 ms`** (min `315.6 ms`, `0` out tokens) | `done` · 0 errors |
| [WeChat Auto-Dial (from WeChat)](benchmarks/2026-12-10/run-20261210-231148-wechat-dial-23s.json) | iPhone (Portrait) | 7 rounds · **23.7 s** · Jev P50 **`390.4 ms`** | `done` · 0 errors |
| [Full Hands-Free AI Sales Call + 3× Live `web_search`](benchmarks/2026-12-10/call-20261211-001156-excavator-sales-3x-search.json) | iPhone (Classic Bluetooth HFP) | 3 `web_search` calls · automatic hang-up | `ai_completed` |

[JSON traces](benchmarks/2026-12-10/) · [Dec 9 log](archive/WORKLOG_2026-12-09.md) · [Dec 10 log](archive/WORKLOG_2026-12-10.md) · [Archived status](archive/STATUS.md)

## 真机实测记录

每行对应一次历史真机归档运行（除特别说明外均为 Linux + ESP32-S3）。模拟测试不计入真机验收。

| 实测任务 / 时间线 | 设备 | 关键指标 | 结果 |
| :--- | :--- | :--- | :--- |
| **Settings → General → About（Gemini 4 Live MEDIUM · 5 轮连跑）** | iPhone（竖屏 · 零本地 OCR · 遮罩 KVM） | 5/5 通关 · 落地目标页 P50 **`6.71 s`**（最快 `6.10 s`）· 确认闭环 P50 **`7.94 s`**（最快 `7.00 s`） | **5/5 `done` · 0 重试** |
| **天气动态雷达 + 缓出竖滑 + Live 预热（`main@17a0f62`）** | iPhone（竖屏 · `LIVE_GRID_RECOVERY=1 --precise-scroll`） | 全程 **`9.12 s`** · 动态 `settle_ms` **`103–244 ms`** · 缓出抬手漂移 MAD **`0.05`** · 0 截图落盘 | **`done` · 0 错误** |
| [备忘录多语言 + Emoji](benchmarks/2026-12-10/run-20261210-001443-ipad-notes.json) | iPad mini A17 Pro（横屏） | 5 轮 · **22.5 s** · 峰值 RSS 428.5 MB | `done` · 0 错误 |
| [设置 → 关于本机（Cloud Jev）](benchmarks/2026-12-10/run-20261210-002525-ipad-jev-about.json) | iPad mini A17 Pro（横屏） | 5 轮 · **23.6 s** · Jev P50 **`428.8 ms`**（最低 `315.6 ms`，0 输出 token） | `done` · 0 错误 |
| [微信自动找人拨打语音](benchmarks/2026-12-10/run-20261210-231148-wechat-dial-23s.json) | iPhone（竖屏） | 7 轮 · **23.7 s** · Jev P50 **`390.4 ms`** | `done` · 0 错误 |
| [全自动 AI 电话 + 3 次通话中实时搜索](benchmarks/2026-12-10/call-20261211-001156-excavator-sales-3x-search.json) | iPhone（经典蓝牙 HFP） | 3 次 `web_search` · 自动挂断 | `ai_completed` |

[JSON 记录](benchmarks/2026-12-10/) · [12 月 9 日工作日志](archive/WORKLOG_2026-12-09.md) · [12 月 10 日工作日志](archive/WORKLOG_2026-12-10.md) · [历史状态](archive/STATUS.md)
