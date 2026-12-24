from __future__ import annotations

import json
import os
import platform
import secrets
import statistics
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _read_cpu_temp_c() -> float | None:
    try:
        temps = psutil.sensors_temperatures()
        for key in ("coretemp", "x86_pkg_temp", "cpu_thermal", "acpitz"):
            entries = temps.get(key)
            if entries:
                vals = [e.current for e in entries if e.current and e.current > 0]
                if vals:
                    return round(max(vals), 1)
    except Exception:
        pass
    return None


@dataclass
class ResourceSample:
    ts: str
    proc_cpu_pct: float        # 100% = 1 full core (includes child processes)
    proc_rss_mb: float         # resident memory of self + child processes
    sys_cpu_pct: float
    sys_mem_avail_mb: float
    load_1m: float
    cpu_temp_c: float | None = None


class ResourceMonitor:
    """Background 250ms sampler tracking self + child processes (e.g. uxplay/ffmpeg)."""

    def __init__(self, interval_s: float = 0.25) -> None:
        self.interval_s = interval_s
        self.samples: list[ResourceSample] = []
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc = psutil.Process(os.getpid())

    def start(self) -> None:
        # Prime cpu_percent counters so first sample isn't 0
        self._proc.cpu_percent(interval=None)
        psutil.cpu_percent(interval=None)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True, name="resource-monitor")
        self._thread.start()

    def stop(self) -> dict[str, Any]:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2.0)
        return self.summary()

    def _sample_once(self) -> ResourceSample:
        procs = [self._proc]
        try:
            procs.extend(self._proc.children(recursive=True))
        except Exception:
            pass
        cpu_total = 0.0
        rss_bytes = 0
        for p in procs:
            try:
                cpu_total += p.cpu_percent(interval=None)
                rss_bytes += p.memory_info().rss
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        vm = psutil.virtual_memory()
        try:
            load1 = os.getloadavg()[0]
        except (AttributeError, OSError):
            load1 = 0.0
        return ResourceSample(
            ts=_utc_now(),
            proc_cpu_pct=round(cpu_total, 1),
            proc_rss_mb=round(rss_bytes / (1024 * 1024), 1),
            sys_cpu_pct=round(psutil.cpu_percent(interval=None), 1),
            sys_mem_avail_mb=round(vm.available / (1024 * 1024), 1),
            load_1m=round(load1, 2),
            cpu_temp_c=_read_cpu_temp_c(),
        )

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            self.samples.append(self._sample_once())

    def summary(self) -> dict[str, Any]:
        if not self.samples:
            self.samples.append(self._sample_once())
        cpus = [s.proc_cpu_pct for s in self.samples]
        rss = [s.proc_rss_mb for s in self.samples]
        temps = [s.cpu_temp_c for s in self.samples if s.cpu_temp_c is not None]
        peak_rss = max(rss)
        p95_cpu = sorted(cpus)[min(len(cpus) - 1, int(len(cpus) * 0.95))]
        peak_cpu = max(cpus)

        # Estimate conservative minimum hardware spec (with 2x RAM & headroom)
        min_ram_gb = 1 if peak_rss < 450 else (2 if peak_rss < 1100 else 4)
        min_cores = 2 if p95_cpu < 140 else 4
        return {
            "sample_count": len(self.samples),
            "proc_cpu_pct_avg": round(statistics.mean(cpus), 1),
            "proc_cpu_pct_p95": round(p95_cpu, 1),
            "proc_cpu_pct_peak": round(peak_cpu, 1),
            "proc_cores_equiv_peak": round(peak_cpu / 100.0, 2),
            "proc_rss_mb_avg": round(statistics.mean(rss), 1),
            "proc_rss_mb_peak": round(peak_rss, 1),
            "cpu_temp_c_peak": max(temps) if temps else None,
            "host_info": {
                "arch": platform.machine(),
                "logical_cpus": psutil.cpu_count(logical=True),
                "total_ram_mb": round(psutil.virtual_memory().total / (1024 * 1024), 1),
            },
            "estimated_min_spec": {
                "cpu_cores": min_cores,
                "ram_gb": min_ram_gb,
                "note": (
                    f"Measured peak RSS {peak_rss:.0f} MB, P95 CPU {p95_cpu:.0f}% "
                    f"(~{p95_cpu/100:.2f} cores). With OS + UxPlay headroom: "
                    f">={min_cores} vCPU / >={min_ram_gb} GB RAM + 5GHz/Ethernet + HW H.264 decode."
                ),
            },
        }


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, int(round((len(s) - 1) * p))))
    return round(s[idx], 1)


@dataclass
class RunLogger:
    """Structured JSONL event logger + step artifact archiver + latency breakdown."""

    runs_dir: Path
    run_id: str = field(default_factory=lambda: f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(4)}")
    goal: str = ""
    persist_sensitive: bool = False
    _finalized: dict[str, Any] | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self.root = self.runs_dir / self.run_id
        self.steps_dir = self.root / "steps"
        self.root.mkdir(parents=True, exist_ok=True)
        self.events_path = self.root / "events.jsonl"
        self.summary_path = self.root / "summary.json"
        self.started_at = time.perf_counter()
        self.writes: list[dict[str, Any]] = []
        self.interrupted_batch = False
        self.stage_ms: dict[str, list[float]] = {}
        self.tokens: dict[str, int] = {"prompt": 0, "completion": 0}
        self.counters: dict[str, int] = {
            "rounds": 0,
            "actions": 0,
            "cache_hits": 0,
            "uitree_cache_hits": 0,
            "errors": 0,
            "jev_attempts": 0,
            "jev_hits": 0,
            "jev_errors": 0,
            "planner_fallbacks": 0,
        }
        self.monitor = ResourceMonitor()
        self.log("run_start", goal=self.goal)
        self.monitor.start()

    def log(self, kind: str, **data: Any) -> None:
        if not self.persist_sensitive:
            safe = {"status", "stage", "ms", "step", "total_ms", "ok", "cached", "error_type", "outcome"}
            action = str(data.get("action", "")).split(maxsplit=1)
            data = {k: v for k, v in data.items() if k in safe}
            if action and action[0] in {"tap", "swipe", "type", "key", "home", "wait", "open", "find", "done"}:
                data["action"] = action[0]
        rec = {"ts": _utc_now(), "kind": kind, **data}
        with self.events_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def record_stage(self, stage: str, ms: float, **meta: Any) -> None:
        if stage == "hid_act":
            self.stage_ms.setdefault("hid_ms", []).append(round(ms, 1))
        self.stage_ms.setdefault(stage, []).append(round(ms, 1))
        self.log("stage", stage=stage, ms=round(ms, 1), **meta)

    def record_tokens(self, prompt_tokens: int, completion_tokens: int) -> None:
        self.tokens["prompt"] += prompt_tokens
        self.tokens["completion"] += completion_tokens

    def save_step_artifact(self, step_idx: int, name: str, content: bytes | str) -> Path:
        self.steps_dir.mkdir(exist_ok=True)
        path = self.steps_dir / f"step_{step_idx:03d}_{name}"
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    def finalize(self, status: str, answer: str = "") -> dict[str, Any]:
        if self._finalized is not None:
            return self._finalized
        total_ms = round((time.perf_counter() - self.started_at) * 1000, 1)
        res = self.monitor.stop()
        latencies = {
            stage: {
                "count": len(vals),
                "avg_ms": round(statistics.mean(vals), 1),
                "p50_ms": percentile(vals, 0.50),
                "p95_ms": percentile(vals, 0.95),
                "max_ms": round(max(vals), 1),
            }
            for stage, vals in self.stage_ms.items()
        }
        last = self.writes[-1] if self.writes else {}
        partial = (self.interrupted_batch or any(step.get("partial") for step in self.writes)
                   or (not last.get("ok") and any(step["ok"] for step in self.writes[:-1])))
        summary = {
            "run_id": self.run_id,
            "status": status,
            "total_ms": total_ms,
            "counters": self.counters,
            "tokens": self.tokens,
            "latencies": latencies,
            "resources": res,
            "writes": self.writes,
            "partial": partial,
            "outcome": "partial" if partial and not last.get("outcome_unknown") else last.get("outcome"),
            "outcome_unknown": any(step["outcome_unknown"] for step in self.writes),
            "observation": self.writes[-1]["observation"] if self.writes else "not_attempted",
            "goal_verification": "model_reported" if status == "done" else "unverified",
        }
        self._finalized = {**summary, "goal": self.goal, "answer": answer}
        if self.persist_sensitive:
            summary = self._finalized
        self.log("run_end", status=status, total_ms=total_ms)
        self.summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        return self._finalized
