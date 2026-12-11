"""Repeat the four single-pod VPA policies using the recorded analysis_data cases."""
import argparse
import fcntl
import json
from dataclasses import asdict
from pathlib import Path

from vpaexp import campaign, config
from vpaexp.run import write_json
from vpaexp.workload import Workload, tuning_observations


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", type=Path, default=Path("results/analysis_data"))
    parser.add_argument("--results", type=Path, default=Path("results/analysis-repeats"))
    parser.add_argument("--repetitions", type=int, default=1, help="total number of new 16-run batches")
    parser.add_argument("--dry-run", action="store_true")
    options = parser.parse_args()
    if options.repetitions < 1:
        parser.error("--repetitions must be positive")

    cases = []
    baseline_cal: dict[str, object] = {}
    schedule_hash = campaign.fingerprint(campaign.schedule("single", "target"))
    for label in ("default", "tune-1", "tune-2", "tune-3"):
        for folder in ("matmul", "pagerank", "pointer_chase", "stream"):
            path = options.reference / folder / label / "target/run.json"
            meta = json.loads(path.read_text())
            workload = Workload.load(meta["workload"]["name"])
            cal = meta["calibration"]
            setting = "default" if label == "default" else "tuned"
            flags = meta["tuning"].get("flags", {})
            mib, remainder = divmod(meta["allocation"]["memory_bytes"], config.MI)
            if (meta["setting"] != setting or meta["profile"] != "full" or meta["scenario"] != "single"
                    or meta["window"] != "single" or meta["trace"] != "target" or meta["neighbor"]
                    or meta["replay_duration_s"] != 3600 or meta["schedule_hash"] != schedule_hash
                    or cal["key"] != workload.calibration_key("full") or cal["schedule_hash"] != schedule_hash
                    or cal != baseline_cal.setdefault(folder, cal) or remainder or mib <= 0
                    or asdict(config.campaign_flags(flags)) != meta["vpa_flags"]):
                raise ValueError(f"Recorded case does not match the current campaign: {path}")
            cases.append((label, workload, meta, mib))
            if options.dry_run:
                print(f"{label:8} {workload.name:18} {mib:6} MiB   {flags or 'campaign default'}")
    if options.dry_run:
        return

    options.results.mkdir(parents=True, exist_ok=True)
    with (options.results / "repeat.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for rep in range(1, options.repetitions + 1):
            root = options.results / f"rep-{rep:03d}"
            for label, workload, meta, mib in cases:
                args = argparse.Namespace(profile="full", results=root, workload=workload.name, scenario="single",
                                          window="single", trace="target", keep_every=1, k=None, neighbor=False,
                                          limit_s=None, budget_mib=6656, static_memory_mib=None, config=None,
                                          policy="baseline" if label == "default" else "tuned")
                cal_file = campaign.calibration_file(args, workload, "target")
                if cal_file.exists():
                    if json.loads(cal_file.read_text()) != meta["calibration"]:
                        raise ValueError(f"Different calibration already present in {cal_file}")
                else:
                    write_json(cal_file, meta["calibration"])
                runs = campaign.root_dir(args) / "runs"
                if any(old["setting"] == meta["setting"] and old["allocation"] == meta["allocation"]
                       and old["vpa_flags"] == meta["vpa_flags"] for _, old in tuning_observations(runs, meta)):
                    print(f"Already complete: {root.name} / {label} / {workload.name}", flush=True)
                    continue
                if args.policy == "tuned":
                    args.config = campaign.root_dir(args) / f"{label}.toml"
                    tuning = meta["tuning"]
                    args.config.write_text("reason = " + json.dumps(tuning["reason"]) + "\n[flags]\n"
                                           + "".join(f"{k} = {json.dumps(v)}\n" for k, v in tuning["flags"].items()))
                print(f"Running {root.name} / {label} / {workload.name} at {mib} MiB", flush=True)
                campaign.run(args, initial_vpa_memory_mib=mib)


if __name__ == "__main__":
    main()
