"""Run from the repo root: uv run python scripts/matmul-blas-campaign.py"""

import argparse
import fcntl
import json
from dataclasses import asdict
from pathlib import Path

from vpaexp import campaign, config, metrics
from vpaexp.records import load_run
from vpaexp.run import write_json
from vpaexp.workload import Workload, tuning_observations


def run_campaign(root: Path, spacing: float, workload_name: str = "matmul-blas-4096") -> None:
    workload = Workload.load(workload_name)
    args = argparse.Namespace(profile="full", results=root / "sizing", workload=workload.name,
                              scenario="single", window="single", stream="target", trace="target",
                              keep_every=1, k=None, neighbor=False, limit_s=None, budget_mib=6656,
                              static_memory_mib=None, policy="baseline", config=None)
    calibration_path = campaign.calibration_file(args, workload, "target")
    if not calibration_path.exists():
        print(f"Calibrating {workload.name} with {spacing:g}s between isolated requests", flush=True)
        campaign.calibrate(args, isolated_spacing_s=spacing)
    cal = json.loads(calibration_path.read_text())
    case = dict(calibration=cal, trace="target",
                schedule_hash=campaign.fingerprint(campaign.schedule("single", "target")))

    def ensure_run(label: str, overrides: dict[str, str], start_mib: int | None) -> Path:
        setting = "default" if args.policy == "baseline" else args.policy
        flags = None if setting == "static" else asdict(config.campaign_flags(overrides))
        memory = cal["memory_bytes"] if start_mib is None else start_mib * config.MI
        runs = campaign.root_dir(args) / "runs"

        def matching() -> list[Path]:
            return [p for p, meta in tuning_observations(runs, case)
                    if meta["setting"] == setting and meta["allocation"]["memory_bytes"] == memory
                    and meta["vpa_flags"] == flags]

        matches = matching()
        if matches:
            print(f"Reusing {label}: {matches[-1]}", flush=True)
            return matches[-1]
        print(f"Running {label}, starting memory {memory / config.MI:g} MiB", flush=True)
        campaign.run(args, initial_vpa_memory_mib=None if setting == "static" else start_mib)
        matches = matching()
        if not matches:
            raise RuntimeError(f"No valid matching observation for {label} under {runs}")
        return matches[-1]

    sizing = ensure_run("sizing default", {}, None)
    peak = metrics.static_memory(load_run(sizing))["observed_peak_bytes"]
    if peak is None or peak <= 0:
        raise ValueError(f"No positive replay memory peak in {sizing}")
    unit = 100 * config.MI
    start_mib = (115 * peak + unit - 1) // unit
    sizing_record = dict(sizing_run=str(sizing.resolve()), observed_peak_bytes=peak,
                         margin_percent=15, starting_memory_mib=start_mib)
    write_json(root / "sizing.json", sizing_record)
    print(f"Default peak {peak:,} bytes; comparison start {start_mib:,} MiB", flush=True)

    args.results = root / "comparison"
    copied = campaign.calibration_file(args, workload, "target")
    copied.parent.mkdir(parents=True, exist_ok=True)
    if copied.exists() and json.loads(copied.read_text()) != cal:
        raise ValueError(f"Different calibration already present in {copied}")
    write_json(copied, cal)
    ensure_run("comparison default", {}, start_mib)
    args.policy = "static"
    args.static_memory_mib = start_mib
    ensure_run("static", {}, start_mib)

    args.policy = "tuned"
    args.static_memory_mib = None
    for label, interval, decay, reason in [
        ("tuned-1", "5m0s", "15m0s", "Test shorter peak windows alone."),
        ("tuned-2", "15m0s", "5m0s", "Test faster decay alone."),
        ("tuned-3", "5m0s", "5m0s", "Test shorter peak windows with faster decay."),
    ]:
        overrides = {"memory-aggregation-interval": interval, "memory-histogram-decay-half-life": decay}
        args.config = args.results / f"{label}.toml"
        args.config.write_text(f'reason = "{reason}"\n\n[flags]\n'
                               + "".join(f'{k} = "{v}"\n' for k, v in overrides.items()))
        ensure_run(label, overrides, start_mib)
    print(f"All five comparison policies complete under {campaign.root_dir(args) / 'runs'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workload", choices=("matmul-blas-2048", "matmul-blas-4096"), default="matmul-blas-4096")
    parser.add_argument("--results", type=Path, help="campaign directory (default: results/<workload>)")
    parser.add_argument("--isolated-spacing-s", type=int, default=15,
                        help="seconds between the 20 isolated requests during a new calibration")
    options = parser.parse_args()
    if options.isolated_spacing_s <= 0:
        parser.error("--isolated-spacing-s must be positive")
    if options.results is None:
        options.results = Path("results") / options.workload
    options.results.mkdir(parents=True, exist_ok=True)
    with (options.results / "campaign.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run_campaign(options.results, options.isolated_spacing_s, options.workload)
