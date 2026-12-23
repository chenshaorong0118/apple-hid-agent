"""Offline integrity checks for the published v1 benchmark snapshot."""
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent


def load():
    catalog = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    tables = {}
    for entry in catalog["tables"]:
        path = ROOT / entry["file"]
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != entry["sha256"]:
            raise ValueError(f"Checksum mismatch in {path.name}")
        rows = [json.loads(line) for line in data.decode().splitlines()]
        if len(rows) != entry["rows"]:
            raise ValueError(f"Row count mismatch in {path.name}")
        tables[path.stem] = rows
    return tables


def main():
    tables = load()
    runs = tables["keyboard_runs"]
    actions = tables["navigation"]
    if len({r["run"] for r in runs}) != len(runs):
        raise ValueError("Duplicate run")
    if {a["run"] for a in actions} != {r["run"] for r in runs}:
        raise ValueError("Unmatched action or run")
    for run in runs:
        steps = [a for a in actions if a["run"] == run["run"]]
        if any(a["mode"] != run["mode"] or a["step"] != i
               for i, a in enumerate(steps, 1)):
            raise ValueError("Invalid action sequence")
    print("Keyboard targets reached by condition:",
          Counter(r["mode"] for r in runs if r["reached"]))
    print("Keyboard actions:", Counter(a["effect"] for a in actions))
    verified = [r for r in tables["about"] if r["event"] == "verified"]
    print("About first target median (ms):", median(r["about_frame_ms"] for r in verified))
    print("Grounding trials:", Counter(r["model"] for r in tables["grounding"]))
    if any(r["task_success"] is not None for r in tables["skydive"]):
        raise ValueError("Demo outcomes must remain unscored")
    print("Unscored demo sessions:", len(tables["skydive"]))


if __name__ == "__main__":
    main()
