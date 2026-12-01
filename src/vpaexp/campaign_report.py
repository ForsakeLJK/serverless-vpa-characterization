"""Campaign summaries, paired outcomes, capacity evidence and history checks."""
from __future__ import annotations

import argparse
import csv
import json
import math
import subprocess
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib.pyplot as plt
import numpy as np

from vpaexp import decisions, metrics
from vpaexp.campaign import csv_rows
from vpaexp.config import APP, MI
from vpaexp.records import Run, load_run, parse_memory
from vpaexp.run import write_json


def metrics_samples(run: Run) -> list[dict[str, Any]]:
    samples = {}
    for line in (run.path / "metrics_api.jsonl").read_text().splitlines():
        poll = json.loads(line)
        for c in poll.get("containers") or []:
            if c["name"] == APP and poll["timestamp"]:
                stamp = datetime.fromisoformat(poll["timestamp"])
                if stamp.timestamp() < run.t0 + run.duration_s:
                    samples[stamp] = {"timestamp": stamp.isoformat(), "bytes": parse_memory(c["usage"]["memory"])}
    return [samples[t] for t in sorted(samples)]


def analyze(run: Run) -> None:
    samples = metrics_samples(run)
    origin = datetime.fromisoformat(samples[0]["timestamp"]).timestamp() if samples else None
    intervals: dict[int, list[int]] = {}
    flags = run.meta.get("vpa_flags") or {}
    from re import fullmatch
    duration = flags.get("recommender", {}).get("memory-aggregation-interval", "15m")
    match = fullmatch(r"(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", duration)
    if not match:
        raise ValueError(f"unrecognized aggregation duration {duration}")
    width = sum(int(v or 0) * k for v, k in zip(match.groups(), (3600, 60, 1)))
    for sample in samples:
        t = datetime.fromisoformat(sample["timestamp"]).timestamp()
        index = math.floor((t - float(origin or 0)) / width)
        intervals.setdefault(index, []).append(sample["bytes"])
    peaks = []
    for index, values in intervals.items():
        start = float(origin or 0) + index * width
        mask = (run.samples.t >= start) & (run.samples.t < start + width) & (run.samples.t < run.t0 + run.duration_s)
        current = run.samples.memory_bytes[mask]
        peaks.append({"start": start, "end": start + width, "samples": len(values),
                      "max_working_set": max(values), "max_memory_current": max(current.tolist(), default=None)})
    client = csv_rows(run.path / "client.csv")
    sent = [r for r in client if r["status"] != "unsent"]
    raw = csv_rows(run.path / "sampler.csv")
    gaps = [{"from": a["t"], "to": b["t"], "old": a.get("container"), "new": b.get("container")}
            for a, b in zip(raw, raw[1:]) if float(b["t"])-float(a["t"]) > 1.5 or a.get("container") != b.get("container")]
    write_json(run.path / "history-input.json", samples)
    write_json(run.path / "pilot.json", {"first_metrics_timestamp": origin, "populated_intervals": len(peaks),
               "available_sample_intervals": peaks, "cgroup_gaps": gaps,
               "oom_times": metrics.oom_kill_times(run).tolist(),
               "container_restarts": [asdict(r) for r in metrics.container_restarts(run)],
               "max_dispatch_lag_s": max((float(r["sent"])-float(r["scheduled"]) for r in sent), default=None),
               "max_active": max((int(r["active"]) for r in sent if r["active"]), default=None),
               "ready_at": run.meta["ready_at"], "replay_start": run.t0})


def history(args: argparse.Namespace) -> None:
    run = load_run(Path(args.run_dir))
    analyze(run)
    checkout = Path(args.upstream).resolve()
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=checkout, text=True).strip()
    if sha != "352365899477910018f40d89fa3ea30b2c5d0e78":
        raise ValueError("history comparison needs the vertical-pod-autoscaler-1.7.1 checkout")
    driver = Path("scripts/history/main.go").resolve()
    result = subprocess.run(["go", "run", str(driver)], cwd=checkout / "vertical-pod-autoscaler",
                            input=(run.path / "history-input.json").read_text(), capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr)
    path = run.path / "history-targets.csv"
    path.write_text(result.stdout)
    rows = csv_rows(path)
    write_json(run.path / "history-check.json", {"revision": sha, "samples": len(rows),
               "target_differences": sum(r["accelerated_target_bytes"] != r["upstream_target_bytes"] for r in rows),
               "input": "Distinct available Metrics API samples. OOM events are recorded separately in pilot.json."})


def common_case(runs: list[Run]) -> None:
    for r in runs:
        if metrics.invalid_reason(r) or not json.loads((r.path / "summary.json").read_text())["valid"]:
            raise ValueError(f"incomplete observation {r.path}")
    for key in ("profile", "workload", "window", "scenario", "trace", "allocation", "timeout_s",
                "ceiling_bytes", "calibration", "image_id", "schedule_hash", "replay_duration_s"):
        if any(r.meta[key] != runs[0].meta[key] for r in runs[1:]):
            raise ValueError(f"incompatible observations: {key}")


def paired(left: Run, right: Run) -> dict[str, Any]:
    common_case([left, right])
    def successful(run: Run) -> dict[str, float]:
        return {r["request_id"]: float(r["completed"])-float(r["scheduled"])
                for r in csv_rows(run.path / "client.csv") if r["status"] == "ok"}
    a, b = successful(left), successful(right)
    ids = sorted(a.keys() & b.keys())
    return {"runs": [str(left.path), str(right.path)], "common_successes": len(ids),
            "common_p99_s": [float(np.percentile([side[i] for i in ids], 99)) if ids else None for side in (a, b)],
            "phases": [metrics.summarize(r) for r in (left, right)]}


def select(args: argparse.Namespace) -> None:
    base = load_run(Path(args.baseline))
    candidates = [load_run(Path(p)) for p in args.candidates]
    common_case([base, *candidates])
    if (base.setting != "default" or base.duration_s != 3600 or base.meta["scenario"] != "single"
            or not 1 <= len(candidates) <= 3 or any(r.setting != "tuned" for r in candidates)):
        raise ValueError("select one full single-pod baseline and one to three tuned observations")
    if len({json.dumps(r.meta["vpa_flags"], sort_keys=True) for r in [base, *candidates]}) != len(candidates)+1:
        raise ValueError("each candidate must change the effective baseline configuration")
    whole = metrics.summarize(base)["whole"]
    summaries = {str(r.path): metrics.summarize(r)["whole"] for r in candidates}
    choice = decisions.select_tuned(summaries, [whole])
    selected = next(r for r in candidates if str(r.path) == choice.chosen.name)
    write_json(base.path / "tuning-selection.json", {"baseline": str(base.path), "baseline_summary": whole,
               "selected": str(selected.path), "constraints_met": choice.quality_kept,
               "missed_targets": [k for k, meets in (("p99", choice.chosen.p99_s <= whole["p99_s"]),
                 ("failed_rate", choice.chosen.failed_rate <= metrics.failed_rate(whole))) if not meets],
               "log": [{"observation": str(r.path), "reason": r.meta["tuning"]["reason"],
                        "flags": r.meta["vpa_flags"], "outcome": summaries[str(r.path)]} for r in candidates],
               "paired": paired(base, selected)})


def contention(root: Path) -> None:
    runs = [load_run(root / stream) for stream in ("target", "neighbor") if (root / stream).is_dir()]
    snapshots = [json.loads(line) for line in (root / "node.jsonl").read_text().splitlines()]
    snapshots = [s for s in snapshots if "other_requests" in s]
    attempts = []
    fig, axes = plt.subplots(3, 1, sharex=True, figsize=(10, 7))
    for run in runs:
        times, sizes = metrics.allocation_steps(run)
        axes[0].step((np.maximum(times, run.t0) - run.t0)/60, sizes / MI, where="post", label=run.meta["trace"])
        axes[1].plot((run.samples.t - run.t0)/60, run.samples.memory_bytes / MI, label=run.meta["trace"])
        for resize in run.resizes:
            before = next((s for s in reversed(snapshots) if s["t"] <= resize.patched_t), None)
            if not before or resize.after.memory_bytes <= resize.before.memory_bytes:
                continue
            headroom = before["allocatable_memory"] - before["allocated_memory"]
            increment = resize.after.memory_bytes - resize.before.memory_bytes
            neighbor_bytes = sum(v for k,v in before["function_requests"].items() if k != run.meta["pod"]["name"])
            releases = [s for s in snapshots if s["t"] > resize.patched_t and
                        sum(v for k,v in s["function_requests"].items() if k != run.meta["pod"]["name"]) < neighbor_bytes]
            attempts.append({**asdict(resize), "stream": run.meta["trace"], "snapshot": before,
                             "headroom_bytes": headroom, "increment_bytes": increment, "first_release": next(iter(releases), None),
                             "neighbor_constrained": bool(0 <= resize.patched_t-before["t"] <= 3 and
                                 before["function_requests"].get(run.meta["pod"]["name"]) == resize.before.memory_bytes and
                                 headroom < increment <= headroom + neighbor_bytes and
                                 resize.after.memory_bytes <= run.meta["ceiling_bytes"] and
                                 {"Deferred","Infeasible"}.intersection(resize.issues))})
    axes[2].plot([(s["t"]-runs[0].t0)/60 for s in snapshots],
                 [(s["allocatable_memory"]-s["allocated_memory"])/MI for s in snapshots])
    for ax, label in zip(axes, ("Applied memory (MiB)", "Memory use (MiB)", "Headroom (MiB)")):
        ax.set_ylabel(label)
    axes[0].legend()
    axes[-1].set_xlabel("Replay time (min)")
    fig.tight_layout()
    fig.savefig(root / "shared-memory.png")
    plt.close(fig)
    write_json(root / "contention.json", {"evidence_found": any(a["neighbor_constrained"] for a in attempts),
                                          "attempts": attempts})


def register(sub: Any) -> None:
    p = sub.add_parser("history-check")
    p.add_argument("run_dir")
    p.add_argument("--upstream", required=True)
    p.set_defaults(fn=history)
    p = sub.add_parser("select")
    p.add_argument("baseline")
    p.add_argument("candidates", nargs="+")
    p.set_defaults(fn=select)
    p = sub.add_parser("compare")
    p.add_argument("left", type=Path)
    p.add_argument("right", type=Path)
    p.set_defaults(fn=lambda args: write_json(args.left / "comparison.json", paired(load_run(args.left), load_run(args.right))))
