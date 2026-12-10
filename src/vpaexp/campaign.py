"""One-hour campaign entry points. Run and calibration use the same deployment path."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import math
import time
import tomllib
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from vpaexp import config, figures, metrics, rq4, sizing
from vpaexp.cluster import Kubectl, Profile
from vpaexp.records import Run, csv_rows, load_run
from vpaexp.run import RunPlan, Setting, write_json
from vpaexp.trace import CAMPAIGN_WINDOWS, Floats, load_arrivals, replay_schedule
from vpaexp.workload import Workload, tuning_observations


def root_dir(args: argparse.Namespace) -> Path:
    return Path(args.results) / str(args.profile) / "campaign" / str(args.workload)


def run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]


def replay_factor(window: str) -> int:
    """Compress the complete trace window into one wall-clock hour."""
    return int(CAMPAIGN_WINDOWS[window].trace_duration_s // 3600)


def validate_replay_options(args: argparse.Namespace) -> None:
    factor = replay_factor(args.window)
    if args.k is not None and args.k != factor:
        raise ValueError(f"{args.window} uses --k {factor}; omit --k to use the window default")
    if args.keep_every != 1 or args.trace != "target":
        raise ValueError("campaign commands use complete schedules; use --stream for calibration")


def schedule(window: str, stream: str) -> Floats:
    filename = "arrivals.txt.gz" if stream == "target" else "neighbor-arrivals.txt.gz"
    return replay_schedule(load_arrivals(Path("data") / filename), CAMPAIGN_WINDOWS[window], replay_factor(window))


def fingerprint(offsets: Floats) -> str:
    return hashlib.sha256(offsets.astype("<f8").tobytes()).hexdigest()


def calibration_file(args: argparse.Namespace, workload: Workload, stream: str) -> Path:
    window = f"single-{replay_factor(args.window)}x" if args.window == "single" else args.window
    return root_dir(args) / "calibration" / workload.calibration_key(args.profile) / f"{window}-{stream}.json"


def plan_for(folder: Path, args: argparse.Namespace, workload: Workload, stream: str,
             offsets: Floats, duration: float, memory: int, service: float, setting: Setting,
             overrides: dict[str, str] | None = None, **extra: Any) -> RunPlan:
    flags = config.campaign_flags(overrides) if setting in ("default", "tuned") else None
    return RunPlan(folder, setting, args.window, 1, replay_factor(args.window), offsets, duration,
                   config.Allocation(None, memory), 0, flags, service,
                   workload=workload, extra={"trace": stream, "schedule_hash": fingerprint(offsets), **extra})


def probe_measurements(run: Run, workload: Workload) -> dict[str, Any]:
    rows = csv_rows(run.path / "client.csv")
    samples = [json.loads(row["measurements"]) for row in rows]
    medians = {field: float(np.median([s[field] for s in samples])) for field in workload.measurement_fields}
    result: dict[str, Any] = {"requests": len(rows), "median": medians}
    if "db_s" in medians:
        medians["db_fraction_of_handler"] = float(np.median(
            [s["db_s"] / float(row["kernel_s"]) for row, s in zip(rows, samples)]))
        result["backend_status_counts"] = dict(Counter(str(s["backend_status"]) for s in samples))
    if "useful_bytes" in medians:
        elapsed = float(max(run.client.completed) - min(run.client.sent))
        result["batch_elapsed_s"] = elapsed
        result["aggregate_useful_GB_s"] = sum(s["useful_bytes"] for s in samples) / elapsed / 1e9
    return result


def check_probe_evidence(workload: Workload, calibration: dict[str, Any]) -> None:
    if not workload.measurement_fields:
        return
    if min(calibration.get("observed_active", 0), calibration.get("kernel_overlap", 0)) < 2:
        raise ValueError("the overlap probe must observe concurrent invocations")
    probes = calibration.get("measurements", {})
    names = ["isolated", "overlap"] + (["cache_resident"] if workload.cache_resident_chain_bytes else [])
    fields = set(workload.measurement_fields)
    if "db_s" in fields:
        fields.add("db_fraction_of_handler")
    for name in names:
        evidence = probes.get(name, {})
        medians = evidence.get("median", {})
        if (evidence.get("requests", 0) < (2 if name == "overlap" else 1)
                or any(type(medians.get(f)) not in (float, int) or not math.isfinite(medians[f]) for f in fields)):
            raise ValueError(f"missing {name} probe evidence for {workload.name}; recalibrate")
        if "db_s" in fields and (not 0 <= medians["db_fraction_of_handler"] <= 1
                                 or evidence.get("backend_status_counts", {}).get("200") != evidence["requests"]):
            raise ValueError(f"incomplete {name} probe database timings or status counts")
        if "useful_bytes" in fields:
            bandwidth = evidence.get("aggregate_useful_GB_s")
            if type(bandwidth) not in (float, int) or not math.isfinite(bandwidth) or bandwidth <= 0:
                raise ValueError(f"missing {name} probe aggregate bandwidth")


def calibrate(args: argparse.Namespace, *, isolated_spacing_s: float = 3.) -> None:
    validate_replay_options(args)
    workload = Workload.load(args.workload)
    profile = Profile.load(Path("cluster") / f"{args.profile}.toml")
    stream = args.stream
    if args.window == "contention" and workload.name != "pagerank":
        raise ValueError("the contention window requires PageRank")
    if stream == "neighbor" and args.window != "contention":
        raise ValueError("the neighbor uses the contention window")
    root = root_dir(args) / "probes" / run_id()
    destination = calibration_file(args, workload, stream)
    offsets = schedule(args.window, stream)
    def probe(name: str, sends: Floats, duration: float, case: Workload = workload) -> Run:
        folder = root / name
        plan = plan_for(folder / "target", args, case, stream, sends, duration,
                        profile.generous.memory_bytes, 12, "generous")
        rq4.execute_campaign(profile, {config.APP: plan}, folder, fixed_budget=None)
        return load_run(plan.out_dir)

    def isolated_probe(name: str, case: Workload) -> Run:
        sends = 10. + np.arange(20, dtype=np.float64) * isolated_spacing_s
        observation = probe(name, sends, float(sends[-1]) + isolated_spacing_s + 2., case)
        client = observation.client
        if np.any(client.completed[:-1] >= client.sent[1:]):
            raise ValueError(f"{name} requests overlapped; increase the isolation spacing")
        return observation

    isolated = isolated_probe("isolated", workload)
    cost = metrics.payload_cost(isolated, 10)
    overlap = max(2, sizing.offline_demand(offsets, cost).peaks.concurrency)
    measured = probe("overlap", np.full(overlap, 5.), 10.)
    peaks = metrics.measured_peaks(measured)
    rows = csv_rows(measured.path / "client.csv")
    active = max(int(row["active"]) for row in rows)
    if max(measured.samples.memory_peak_bytes, default=0) <= 0:
        raise ValueError("the overlap probe requires the kernel memory.peak counter")
    if active < overlap:
        raise ValueError(f"probe reached {active} active requests; sizing requires {overlap}")
    events = sorted((float(r[key]), delta) for r in rows for key, delta in (("kernel_start", 1), ("kernel_end", -1)))
    kernel_overlap = int(np.max(np.cumsum([delta for _, delta in events])))
    if overlap > 1 and kernel_overlap < 2:
        raise ValueError("the overlap probe did not observe concurrent kernels")
    probes = {"isolated": isolated, "overlap": measured}
    if workload.cache_resident_chain_bytes is not None:
        payload = workload.payload | {"chain_bytes": workload.cache_resident_chain_bytes, "cache_resident": True}
        probes["cache_resident"] = isolated_probe("cache-resident", replace(workload, payload=payload))
    for key in ("image_id", "machine_id", "handler_context"):
        if any(run.meta.get(key) != isolated.meta.get(key) for run in probes.values()):
            raise ValueError(f"{key} changed during calibration")
    record = {"key": workload.calibration_key(profile.name), "workload": workload.definition(),
              "profile": profile.name, "machine_id": isolated.meta["machine_id"], "image_id": isolated.meta["image_id"], "cpu_m": None,
              "window": args.window, "k": replay_factor(args.window), "stream": stream, "schedule_hash": fingerprint(offsets),
              "probe": str(root), "service_s": cost.service_s, "idle_bytes": cost.baseline_mem_bytes,
              "peak_bytes": peaks.memory_bytes, "increment_bytes": peaks.memory_bytes - cost.baseline_mem_bytes,
              "peak_overlap": overlap, "observed_active": active, "kernel_overlap": kernel_overlap,
              "memory_bytes": sizing.sizing_from_peaks(peaks).memory_bytes,
              "median_cpu_s": float(np.median([float(r["cpu_s"]) for r in csv_rows(isolated.path / "client.csv")])),
              "median_dispatch_s": float(np.median([float(r["dispatch_s"]) for r in csv_rows(isolated.path / "client.csv")])),
              "median_kernel_s": float(np.median([float(r["kernel_s"]) for r in csv_rows(isolated.path / "client.csv")])),
              "overlap_summary": metrics.summarize(measured)["whole"]}
    if isolated.meta.get("handler_context") is not None:
        record["handler_context"] = isolated.meta["handler_context"]
    if workload.measurement_fields:
        record["measurements"] = {name: probe_measurements(run, workload) for name, run in probes.items()}
    check_probe_evidence(workload, record)
    write_json(destination, record)


def run(args: argparse.Namespace, *, initial_vpa_memory_mib: int | None = None) -> None:
    profile = Profile.load(Path("cluster") / f"{args.profile}.toml")
    validate_replay_options(args)
    workload = Workload.load(args.workload)
    if args.window != args.scenario:
        raise ValueError("use the window defined for the selected scenario")
    if args.scenario == "contention" and (workload.name != "pagerank" or args.policy == "tuned"):
        raise ValueError("contention requires PageRank and a static or baseline target")
    if args.scenario == "single" and args.neighbor:
        raise ValueError("the single-pod case requires an absent neighbor")
    single_static = args.scenario == "single" and args.policy == "static"
    if args.static_memory_mib is not None and (not single_static or args.static_memory_mib <= 0):
        raise ValueError("--static-memory-mib requires a positive size and the single-pod static policy")
    if initial_vpa_memory_mib is not None and (args.scenario != "single" or single_static or initial_vpa_memory_mib <= 0):
        raise ValueError("initial VPA memory requires a positive size and a single-pod VPA policy")
    if args.policy == "tuned" and not args.config:
        raise ValueError("a tuned run needs --config with a reason and a [flags] table")
    tuning = tomllib.loads(Path(args.config).read_text()) if args.config else {}
    if args.config and (args.policy != "tuned" or not tuning.get("reason") or not tuning.get("flags")):
        raise ValueError("tuning requires a reason and at least one declared flag")
    duration = args.limit_s if args.limit_s is not None else 3600.
    if not 0 < duration <= 3600:
        raise ValueError("duration must be in (0, 3600]")
    root = root_dir(args) / "runs" / run_id()
    plans = {}
    for stream in (["target", "neighbor"] if args.neighbor else ["target"]):
        path = calibration_file(args, workload, stream)
        if not path.exists():
            raise ValueError(f"Missing {path}. Run calibrate --workload {args.workload} --window {args.window} --stream {stream} first.")
        cal = json.loads(path.read_text())
        offsets = schedule(args.window, stream)
        if (cal["key"] != workload.calibration_key(profile.name) or cal["schedule_hash"] != fingerprint(offsets)
                or "cpu_m" not in cal or cal["cpu_m"] is not None):
            raise ValueError("calibration does not match the workload, schedule or CPU policy. Recalibrate without CPU requests or limits.")
        check_probe_evidence(workload, cal)
        setting: Setting = "default" if stream == "neighbor" or args.policy == "baseline" else args.policy
        memory = cal["memory_bytes"] if initial_vpa_memory_mib is None else initial_vpa_memory_mib * config.MI
        provenance = {}
        if single_static:
            memory = profile.generous.memory_bytes if args.static_memory_mib is None else args.static_memory_mib * config.MI
            if duration == 3600:
                case = {"calibration": cal, "trace": stream, "schedule_hash": cal["schedule_hash"]}
                baselines = [path for path, meta in tuning_observations(root.parent, case) if meta["setting"] == "default"]
                if not baselines:
                    raise ValueError("run a full single-pod baseline with this workload and calibration before static")
                provenance["baseline_run_id"] = baselines[-1].parent.name
        plans[config.APP if stream == "target" else rq4.NEIGHBOR] = plan_for(
            root / stream, args, workload, stream, offsets[offsets < duration], duration,
            memory, cal["service_s"], setting, tuning.get("flags"),
            calibration=cal, scenario=args.scenario, neighbor=args.neighbor, tuning=tuning, **provenance)
    rq4.execute_campaign(profile, plans, root, args.budget_mib * config.MI if args.scenario == "contention" else None)
    from vpaexp.campaign_report import analyze
    for plan in plans.values():
        observation = load_run(plan.out_dir)
        figures.run_figures(observation, plan.out_dir / "figures")
        analyze(observation)
    if args.scenario == "contention":
        from vpaexp.campaign_report import contention
        contention(root)


def register(sub: Any) -> None:
    def common(name: str, fn: Any) -> Any:
        p = sub.add_parser(name)
        p.set_defaults(fn=fn)
        p.add_argument("--workload", choices=sorted(f.stem for f in Path("workloads").glob("*.toml")), required=True)
        p.add_argument("--window", choices=sorted(CAMPAIGN_WINDOWS), required=True)
        return p
    p = common("calibrate", calibrate)
    p.add_argument("--stream", choices=("target", "neighbor"), default="target")
    p = common("run", run)
    p.add_argument("--scenario", choices=("single", "contention"), required=True)
    p.add_argument("--policy", choices=("baseline", "tuned", "static"), required=True)
    p.add_argument("--neighbor", action="store_true")
    p.add_argument("--static-memory-mib", type=int,
                   help="fixed memory request and limit for single-pod static only (default: profile generous memory)")
    p.add_argument("--config")
    p.add_argument("--budget-mib", type=int, default=6656)
    p.add_argument("--limit-s", type=float)
    p = sub.add_parser("rq4-budget")
    p.add_argument("--budget-mib", type=int, default=6656)
    p.set_defaults(fn=budget_plan)


def budget_plan(args: argparse.Namespace) -> None:
    profile = Profile.load(Path("cluster") / f"{args.profile}.toml")
    print(json.dumps(rq4.reservation_plan(Kubectl(profile.context, profile.namespace), args.budget_mib * config.MI)))
