# Device evidence v1 · 跨实验数据

[Benchmark index](../../benchmarks.md) · [Machine-readable catalog](manifest.json)

Start with the manifest. Read UTF-8 JSON Lines, one object per line. Run
`python3 verify.py` here for integrity checks and a compact summary. All times
are milliseconds except duration_s. IDs are local to a file unless joined below.
A null means unknown. Acknowledgement, visual progress, task completion and
session duration measure different things. Never pool them into one success rate.

先读 manifest.json。每行是一条记录，各表的统计单位不同。设备回执只说明接收了指令。
只有明确核实目标页面的任务才可按到达率统计。拍摄摘要的任务结果未知，不能拿来给模型排名。
这些是历史实验数据，包含失败和中断。数据出现于此不代表对应适配器已经发布。

## What can I learn?

- **[Keyboard runs](keyboard_runs.jsonl) and [actions](navigation.jsonl)** · Dec 19, 2026.
  Join on run (string), order by step from 1. One spoken request on a portrait
  iPhone to navigate from Home through Settings and General to Keyboard.
  GPT-Live 1.2 delegated to GPT-6 Luna. Run 1 resumed Bluetooth settings, the
  others resumed the Settings root. ack_only returned device receipts.
  jpeg_650 added a screenshot after 650 ms. jpeg_2100 waited 2100 ms after
  swipes and 650 ms after taps. one_step used one action per delegation.
  grid added a coordinate grid to that setup. The grid control runs appear only once.
  reached means the target was observed before stopping. end records the stop
  condition or last observed outcome. Interrupted attempts are retained.
  The only observed completion used jpeg_2100. Each condition had too few trials
  to infer an optimal delay. In run 2 the target moved after the scroll and the
  next tap went to a different page. Recheck the view after scrolling.
  interval_ms is measured between tool requests, initially from the end of speech.
  delegate_ms measures the wait for the next delegation when recorded.
  luna_ms measures model response to tool call, ack_ms includes transport and
  execution. Timings overlap. effect separates progress, corrective moves and
  misses. No unexecuted proposals are counted.
- **[About](about.jsonl)** · Dec 16. Gemini 4 Live MEDIUM, portrait iPhone, masked
  KVM, no local OCR. Settings → General → About is a different task.
  Group by run and zero-based step. tap/done record a proposal attempt,
  dispatch records a sent tap, verified closes the run. frame_ms, dispatch_ms,
  about_frame_ms and verified_ms are run-relative offsets. decision_ms,
  proposal_ms, ack_ms and tap_to_stable_ms are durations. Use about_frame_ms
  for first target observation and verified_ms for confirmation.
- **[Grounding](grounding.jsonl)** · Dec 20. Two static screens (iPhone home,
  iPad editor), six named targets each, three repetitions per model.
  hit means inside the target. error_px is distance to its center in source pixels.
  response_ms measures response latency, total_ms includes initialization.
  All targets were explicitly specified. No touches occurred. This supports
  latency and precision analysis, not replay, autonomous navigation or claims
  about GPT-Live. Compare pixel errors within a scene.
- **[Skydive](skydive.jsonl)** · Dec 23–24. Five selected, deduplicated operator
  summaries from a Linux + USB ESP32-S3 voice demo. No raw per-action logs.
  accepted is the count reported by the hub. video describes interruptions.
  A session can reach 120 s with a stalled picture. task_success stays null.
  No row-to-video mapping or total attempt count is available.
- **[Receiver](receiver.jsonl)** · Dec 22–23. Standalone box observations.
  legacy (UxPlay 1.71) and updated (1.73.7) measure receiver request to first
  JPEG, excluding discovery and time before the request. Authentication and
  configuration also changed. ble measures observed Bluetooth recovery.
  Small samples, separate from the Linux voice demo.
- [Earlier sanitized device and call traces](../2026-12-10/) use their original schema.

## Publishing another dataset

Export only reviewed numerical metrics and fixed categories. Keep media, raw
logs, credentials, personal text, absolute timestamps, private paths, network
and device identifiers, and source image hashes out of this directory.
Document the task, sample unit, selection, failure cases and evidence source.
Use a new version for incompatible changes. Verify the exported rows before
updating the manifest. Checksums detect changes, not disclosure.
