"""Campaign summaries, paired outcomes, capacity evidence and history checks."""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

import matplotlib.pyplot as plt
import numpy as np

from vpaexp import decisions, metrics
from vpaexp.config import APP, MI
from vpaexp.records import Run, csv_rows, load_run, parse_memory
from vpaexp.run import write_json
from vpaexp.workload import tuning_observations


def metrics_samples(run: Run, filename: str = "metrics_api.jsonl") -> list[dict[str, Any]]:
    samples = {}
    path = run.path / filename
    for line in path.read_text().splitlines() if path.exists() else []:
        poll = json.loads(line)
        for c in poll.get("containers") or []:
            if c["name"] == APP and poll["timestamp"]:
                stamp = datetime.fromisoformat(poll["timestamp"])
                if stamp.timestamp() < run.t0 + run.duration_s:
                    samples[stamp] = {"timestamp": stamp.isoformat(), "bytes": parse_memory(c["usage"]["memory"])}
    return [samples[t] for t in sorted(samples)]


def analyze(run: Run) -> None:
    available = metrics_samples(run)
    observed = metrics_samples(run, "recommender-samples.jsonl")
    samples = observed or available
    origin = datetime.fromisoformat(samples[0]["timestamp"]).timestamp() if samples else None
    intervals: dict[int, list[int]] = {}
    flags = run.meta.get("vpa_flags") or {}
    duration = flags.get("recommender", {}).get("memory-aggregation-interval", "15m")
    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|us|µs|ns|h|m|s)", duration)
    if "".join(v + unit for v, unit in parts) != duration:
        raise ValueError(f"unrecognized aggregation duration {duration}")
    width = sum(float(v) * {"h":3600,"m":60,"s":1,"ms":.001,"us":1e-6,"µs":1e-6,"ns":1e-9}[u] for v,u in parts)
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
    if run.setting != "generous":
        timeline(run, peaks, bool(observed))
    write_json(run.path / "pilot.json", {"sample_source": "recommender list responses" if observed else "available Metrics API samples",
               "freshness": asdict(decisions.metrics_refresh_check(available)), "first_metrics_timestamp": origin, "populated_intervals": len(peaks),
               "history_intervals": peaks, "cgroup_gaps": gaps,
               "oom_times": metrics.oom_kill_times(run).tolist(),
               "container_restarts": [asdict(r) for r in metrics.container_restarts(run)],
               "max_dispatch_lag_s": max((float(r["sent"])-float(r["scheduled"]) for r in sent), default=None),
               "max_active": max((int(r["active"]) for r in sent if r.get("active")), default=None),
               "ready_at": run.meta["ready_at"], "replay_start": run.t0})


def timeline(run: Run, intervals: list[dict[str, Any]], observed: bool) -> None:
    edges = np.arange(0, run.duration_s, 60).tolist() + [run.duration_s]
    centers = (np.array(edges[:-1]) + edges[1:]) / 120
    fig, axes = plt.subplots(5, 1, sharex=True, figsize=(11, 11))
    events = run.path / "worker.jsonl"
    admissions = []
    if events.exists():
        with events.open() as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    continue  # a worker may be killed during its last write
                if event.get("active") is not None and event.get("id") is not None:
                    # Forked workers log their admission count after reading the request.
                    accepted = event["t"] - event.get("dispatch", 0)
                    admissions.append(((accepted - run.t0) / 60, event["active"]))
    if admissions:
        at, active = zip(*admissions)
        axes[4].scatter(at, active, s=2, label="active at admission")

    c = run.client
    for status in ("scheduled", "ok", "timeout", "error"):
        times = c.scheduled if status == "scheduled" else c.scheduled[c.status == status]
        counts, _ = np.histogram(times-run.t0, edges)
        ax = axes[0] if status in ("scheduled", "ok") else axes[1]
        ax.plot(centers, counts / np.diff(edges) if ax is axes[0] else counts, label=status)
    t, latency = metrics.latencies(run)
    per_minute = [latency[(t >= run.t0+a) & (t < run.t0+b)] for a,b in zip(edges, edges[1:])]
    axes[2].plot(centers, [float(np.percentile(v,99)) if len(v) else np.nan for v in per_minute], label="p99")
    axes[3].plot((run.samples.t-run.t0)/60, run.samples.memory_bytes/MI, lw=.7, label="cgroup usage")
    t, mem = metrics.allocation_steps(run)
    applied = mem[np.searchsorted(t, run.samples.t, side="right") - 1]
    axes[3].plot((run.samples.t-run.t0)/60, (applied-run.samples.memory_bytes)/MI, lw=.7, label="headroom")
    axes[3].step(np.append((np.maximum(t,run.t0)-run.t0)/60, run.duration_s/60), np.append(mem,mem[-1])/MI,
                 where="post", label="applied")
    recs = run.recommendations
    if recs:
        rt = [(r.t-run.t0)/60 for r in recs]
        axes[3].step(rt,[r.target/MI for r in recs], where="post", label="VPA target")
        axes[3].fill_between(rt,[r.lower/MI for r in recs],[r.upper/MI for r in recs], step="post", alpha=.15, label="bounds")
    for i,interval in enumerate(intervals):
        axes[3].axvline((interval["start"]-run.t0)/60,color=".4",ls=":",lw=.8,
                         label=("sample interval" if observed else "available-sample interval") if i==0 else None)
    for i,r in enumerate(run.resizes):
        axes[3].axvline((r.patched_t-run.t0)/60,color="orange",lw=.8,label="patch" if i==0 else None)
    for i,kill in enumerate(metrics.oom_kill_times(run)):
        axes[1].axvline((kill-run.t0)/60,color="red",lw=.8,label="OOM" if i==0 else None)
    for ax,label in zip(axes,("Requests/s","Failed requests","Latency (s)","Memory (MiB)","Active requests")):
        ax.set_ylabel(label)
        if ax.get_legend_handles_labels()[0]:
            ax.legend(loc="upper right", ncols=3, fontsize=8)
    axes[-1].set(xlabel="Replay time (min)", xlim=(0,run.duration_s/60))
    fig.tight_layout()
    fig.savefig(run.path / "timeline.png")
    plt.close(fig)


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
               "input": json.loads((run.path / "pilot.json").read_text())["sample_source"],
               "oom_inputs_in_replay": False, "oom_events_in_observation": len(metrics.oom_kill_times(run))})


def common_case(runs: list[Run], *, compare_static_memory: bool = False) -> None:
    for r in runs:
        if metrics.invalid_reason(r) or not json.loads((r.path / "summary.json").read_text())["valid"]:
            raise ValueError(f"incomplete observation {r.path}")
    for key in ("profile", "workload", "window", "scenario", "trace", "timeout_s",
                "ceiling_bytes", "calibration", "image_id", "schedule_hash", "replay_duration_s"):
        if any(r.meta[key] != runs[0].meta[key] for r in runs[1:]):
            raise ValueError(f"incompatible observations: {key}")
    for r in runs[1:]:
        if r.initial.cpu_millicores != runs[0].initial.cpu_millicores or (
                not compare_static_memory and r.initial.memory_bytes != runs[0].initial.memory_bytes):
            raise ValueError("incompatible observations: allocation")


def paired(left: Run, right: Run) -> dict[str, Any]:
    settings = {left.setting, right.setting}
    static_control = left.meta["scenario"] == "single" and settings in ({"static", "default"}, {"static", "tuned"})
    common_case([left, right], compare_static_memory=static_control)
    def successful(run: Run) -> dict[str, float]:
        return {r["request_id"]: float(r["completed"])-float(r["scheduled"])
                for r in csv_rows(run.path / "client.csv") if r["status"] == "ok"}
    a, b = successful(left), successful(right)
    ids = sorted(a.keys() & b.keys())
    summaries = [metrics.summarize(r) for r in (left, right)]
    delta = {key: summaries[1]["whole"][key] - summaries[0]["whole"][key]
             for key in ("alloc_mem_bytes", "p99_s", "timeout", "error", "throughput_rps")}
    report: dict[str, Any] = {
        "change_right_minus_left": delta, "runs": [str(left.path), str(right.path)], "common_successes": len(ids),
        "common_p99_s": [float(np.percentile([side[i] for i in ids], 99)) if ids else None for side in (a, b)],
        "phases": summaries,
    }
    if static_control:
        static, vpa, vpa_summary = (left, right, summaries[1]) if left.setting == "static" else (right, left, summaries[0])
        mean = vpa_summary["whole"]["alloc_mem_bytes"]
        report["static_control"] = {
            **metrics.static_memory(static), "vpa_policy": vpa.setting, "vpa_mean_applied_bytes": mean,
            "allocation_savings_pct": 100 * (1 - mean / static.initial.memory_bytes),
        }
    return report


def select(args: argparse.Namespace) -> None:
    base = load_run(Path(args.baseline))
    candidates = [load_run(Path(p)) for p in args.candidates]
    common_case([base, *candidates])
    if (base.setting != "default" or base.duration_s != 3600 or base.meta["scenario"] != "single"
            or not 1 <= len(candidates) <= 3 or any(r.setting != "tuned" for r in candidates)):
        raise ValueError("select one full single-pod baseline and one to three tuned observations")
    if len({json.dumps(r.meta["vpa_flags"], sort_keys=True) for r in [base, *candidates]}) != len(candidates)+1:
        raise ValueError("each candidate must change the effective baseline configuration")
    recorded = {p.resolve() for p, meta in tuning_observations(base.path.parent.parent, base.meta) if meta["setting"] == "tuned"}
    if recorded != {r.path.resolve() for r in candidates}:
        raise ValueError("include every measured tuning candidate for this case")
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
        axes[0].step(np.append((np.maximum(times, run.t0) - run.t0)/60, run.duration_s/60), np.append(sizes, sizes[-1]) / MI, where="post", label=run.meta["trace"])
        axes[1].plot((run.samples.t - run.t0)/60, run.samples.memory_bytes / MI, label=run.meta["trace"])
        for i, resize in enumerate(run.resizes):
            if not run.t0 <= resize.patched_t < run.t0 + run.duration_s:
                continue
            allocations = {}
            for other in runs:
                step_times, step_sizes = metrics.allocation_steps(other)
                allocations[other.meta["pod"]["name"]] = int(step_sizes[np.searchsorted(step_times, resize.patched_t) - 1])
            before = next((s for s in reversed(snapshots) if s["t"] <= resize.patched_t), None)
            if not before or resize.after.memory_bytes <= resize.before.memory_bytes:
                continue
            headroom = before["allocatable_memory"] - before["allocated_memory"]
            increment = resize.after.memory_bytes - resize.before.memory_bytes
            neighbor_bytes = sum(v for k,v in before["function_requests"].items() if k != run.meta["pod"]["name"])
            end = min(run.t0 + run.duration_s, run.resizes[i+1].patched_t if i+1 < len(run.resizes) else math.inf,
                      resize.applied_t or math.inf)
            releases = [s for s in snapshots if resize.patched_t < s["t"] <= end and
                        sum(v for k,v in s["function_requests"].items() if k != run.meta["pod"]["name"]) < neighbor_bytes]
            attempts.append({**asdict(resize), "stream": run.meta["trace"], "snapshot": before,
                             "applied_at_patch": allocations, "headroom_bytes": headroom, "increment_bytes": increment, "first_release": next(iter(releases), None),
                             "neighbor_constrained": bool(0 <= resize.patched_t-before["t"] <= 3 and
                                 before["function_requests"] == allocations and
                                 allocations[run.meta["pod"]["name"]] == resize.before.memory_bytes and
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
