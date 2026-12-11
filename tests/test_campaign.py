import argparse
import csv
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from vpaexp import campaign, cli, config, metrics, rq4
from vpaexp.campaign_report import analyze, paired
from vpaexp.cluster import Profile
from vpaexp.records import load_run
from vpaexp.run import RunPlan
from vpaexp.workload import Workload

from .synthetic import T0, scenario, write_run


def test_single_cli_requires_full_day_calibration_and_records_24x(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workload = Workload.load("pagerank")
    folder = tmp_path / "full/campaign/pagerank/calibration" / workload.calibration_key("full")
    folder.mkdir(parents=True)
    (folder / "single-target.json").write_text("{}")
    monkeypatch.setattr(sys, "argv", ["vpaexp", "--profile", "full", "--results", str(tmp_path),
                        "run", "--window", "single", "--scenario", "single", "--workload", "pagerank",
                        "--policy", "baseline", "--limit-s", "120"])
    executor = Mock(side_effect=ConnectionError("offline test cluster"))
    monkeypatch.setattr(rq4, "execute_campaign", executor)
    with pytest.raises(ValueError, match="single-24x-target.json"):
        cli.main()
    executor.assert_not_called()
    cal = {
        "key": workload.calibration_key("full"), "cpu_m": None, "service_s": .95,
        "memory_bytes": 2048 * config.MI, "schedule_hash": campaign.fingerprint(campaign.schedule("single", "target")),
    }
    path = folder / "single-24x-target.json"
    path.write_text(json.dumps(cal | {"cpu_m": 30000}))
    with pytest.raises(ValueError, match="Recalibrate"):
        cli.main()
    executor.assert_not_called()
    path.write_text(json.dumps(cal))
    with pytest.raises(ConnectionError, match="offline test cluster"):
        cli.main()
    plan = executor.call_args.args[1][config.APP]
    assert (plan.k, plan.duration_s, len(plan.schedule)) == (24, 120, 207)
    assert plan.flags == config.campaign_flags()


@pytest.mark.parametrize(("name", "extra", "expected_mib"), [
    ("pagerank", [], 65536), ("matmul", ["--static-memory-mib", "98304"], 98304)])
def test_single_static_uses_matching_baseline_and_generous_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, extra: list[str], expected_mib: int
) -> None:
    workload = Workload.load(name)
    root = tmp_path / "full/campaign" / name
    folder = root / "calibration" / workload.calibration_key("full")
    folder.mkdir(parents=True)
    offsets = campaign.schedule("single", "target")
    cal = {"key": workload.calibration_key("full"), "cpu_m": None, "service_s": .95,
           "memory_bytes": 2048 * config.MI, "schedule_hash": campaign.fingerprint(offsets)}
    (folder / "single-24x-target.json").write_text(json.dumps(cal))
    monkeypatch.setattr(sys, "argv", ["vpaexp", "--profile", "full", "--results", str(tmp_path), "run",
                        "--window", "single", "--scenario", "single", "--workload", name, "--policy", "static", *extra])
    executor = Mock(side_effect=ConnectionError("offline test cluster"))
    monkeypatch.setattr(rq4, "execute_campaign", executor)
    baseline = root / "runs" / "first" / "target"
    baseline.mkdir(parents=True)
    meta = {"setting": "default", "scenario": "single", "trace": "target", "calibration": cal,
            "schedule_hash": cal["schedule_hash"], "replay_duration_s": 3600}
    mismatches: list[tuple[dict[str, object], bool]] = [
        ({"replay_duration_s": 120}, True), ({"calibration": {}}, True), ({"setting": "tuned"}, True), ({}, False)]
    for changes, valid in mismatches:
        (baseline / "run.json").write_text(json.dumps(meta | changes))
        (baseline / "summary.json").write_text(json.dumps({"valid": valid}))
        with pytest.raises(ValueError, match="full single-pod baseline"):
            cli.main()
    executor.assert_not_called()
    (baseline / "run.json").write_text(json.dumps(meta))
    (baseline / "summary.json").write_text(json.dumps({"valid": True}))
    with pytest.raises(ConnectionError):
        cli.main()
    _, plans, _, budget = executor.call_args.args
    assert budget is None and set(plans) == {config.APP}
    plan = plans[config.APP]
    assert plan.flags is None and plan.setting == "static"
    assert plan.allocation == config.Allocation(None, expected_mib * config.MI)
    assert plan.extra["baseline_run_id"] == "first" and plan.extra["calibration"] == cal
    assert plan.duration_s == 3600 and plan.service_s == .95
    assert list(plan.schedule) == list(offsets)


@pytest.mark.parametrize(("window", "policy", "size"), [
    ("contention", "static", "65536"), ("single", "baseline", "65536"),
    ("single", "tuned", "65536"), ("single", "static", "0")])
def test_static_size_is_scoped_to_single_static(monkeypatch: pytest.MonkeyPatch, window: str, policy: str, size: str) -> None:
    monkeypatch.setattr(sys, "argv", ["vpaexp", "run", "--window", window, "--scenario", window, "--workload",
                        "pagerank", "--policy", policy, "--static-memory-mib", size])
    with pytest.raises(ValueError, match="--static-memory-mib"):
        cli.main()


@pytest.mark.parametrize("policy", ["static", "baseline"])
@pytest.mark.parametrize("neighbor", [True, False])
def test_contention_command_uses_stream_calibration_and_common_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str, neighbor: bool
) -> None:
    args = argparse.Namespace(profile="full", results=tmp_path, workload="pagerank", scenario="contention",
                              window="contention", policy=policy, neighbor=neighbor, config=None, limit_s=None,
                              budget_mib=6656, k=4, keep_every=1, trace="target", static_memory_mib=None)
    workload = Workload.load(args.workload)
    for stream, mib in (("target", 900), ("neighbor", 1100)):
        destination = campaign.calibration_file(args, workload, stream)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps({"key": workload.calibration_key("full"), "cpu_m": None,
            "service_s": .3, "memory_bytes": mib*config.MI,
            "schedule_hash": campaign.fingerprint(campaign.schedule("contention", stream))}))
    # Stop at the cluster boundary so the test observes exactly the plans the command submits.
    executor = Mock(side_effect=ConnectionError("offline test cluster"))
    monkeypatch.setattr(rq4, "execute_campaign", executor)
    with pytest.raises(ConnectionError, match="offline test cluster"):
        campaign.run(args)
    _, plans, _, budget = executor.call_args.args
    assert budget == 6656*config.MI
    target = plans[config.APP]
    assert len(target.schedule) == 10411 and target.duration_s == 3600
    assert target.allocation == config.Allocation(None, 900*config.MI)
    assert (target.flags is None) == (policy == "static")
    assert len(plans) == 1 + int(neighbor)
    if neighbor:
        other = plans[rq4.NEIGHBOR]
        assert len(other.schedule) == 11464 and other.flags == config.campaign_flags()
        assert other.allocation == config.Allocation(None, 1100*config.MI)


def test_pilot_report_and_quarters_render_with_empty_intervals(tmp_path: Path) -> None:
    run = load_run(scenario(tmp_path))
    run.meta.update(campaign=True, replay_duration_s=3600, ready_at="2026-01-01T10:00:00Z")
    # Earlier-format observations have no worker telemetry.
    analyze(run)
    report = json.loads((run.path / "pilot.json").read_text())
    assert report["populated_intervals"] == 0
    assert (run.path / "timeline.png").stat().st_size > 1000
    summaries = metrics.as_json(run)["phases"]
    assert summaries["quarter_1"]["scheduled"] == summaries["whole"]["scheduled"]
    assert summaries["quarter_2"]["sent"] == 0


def test_static_comparison_allows_only_single_pod_memory_difference(tmp_path: Path) -> None:
    case = dict(profile="full", workload="matmul", window="single", scenario="single", trace="target",
                ceiling_bytes=100000*config.MI, calibration={}, image_id="digest", schedule_hash="same")
    runs = []
    for setting, mib in (("default", 1000), ("static", 4000)):
        path = write_run(tmp_path / setting, duration_s=3600, client=[],
                         sampler=[(t, 0, m, 0, 0, 0) for t, m in [(0, 1), (10, 800), (3601, 900)]],
                         meta=case | {"setting": setting, "allocation": {"cpu_millicores": 30000, "memory_bytes": mib*config.MI}})
        (path / "client.csv").write_text("request_id,scheduled,sent,completed,status\n1,1000010,1000010,1000011,ok\n")
        (path / "summary.json").write_text('{"valid": true}')
        runs.append(load_run(path))
    vpa, static = runs
    expected = {"fixed_memory_bytes": 4000*config.MI, "observed_peak_bytes": 800*config.MI,
                "headroom_at_observed_peak_bytes": 3200*config.MI}
    assert metrics.as_json(static)["static_control"] == expected
    for policy in ("default", "tuned"):
        vpa.meta["setting"] = policy
        for left, right in ((vpa, static), (static, vpa)):
            report = paired(left, right)
            assert report["common_successes"] == 1
            assert report["static_control"] == expected | {"vpa_policy": policy,
                "vpa_mean_applied_bytes": 1000*config.MI, "allocation_savings_pct": 75}
    static.meta["allocation"]["cpu_millicores"] = 1000
    with pytest.raises(ValueError, match="allocation"):
        paired(vpa, static)
    static.meta["allocation"]["cpu_millicores"] = 30000
    static.meta["setting"] = "default"
    with pytest.raises(ValueError, match="allocation"):
        paired(vpa, static)
    static.meta["setting"] = "static"
    vpa.meta["scenario"] = static.meta["scenario"] = "contention"
    with pytest.raises(ValueError, match="allocation"):
        paired(vpa, static)


@pytest.mark.parametrize("name", ["crud-api", "crud-api-large", "crud-api-rich", "crud-api-rich-spring", "stream", "multichase"])
def test_new_profiles_require_probe_evidence_and_share_the_full_schedule(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workload = Workload.load(name)
    offsets = campaign.schedule("single", "target")
    folder = tmp_path / "full/campaign" / name / "calibration" / workload.calibration_key("full")
    folder.mkdir(parents=True)
    path = folder / "single-24x-target.json"
    cal = {"key": workload.calibration_key("full"), "cpu_m": None, "memory_bytes": 1000 * config.MI,
           "service_s": .025, "observed_active": 2, "kernel_overlap": 2, "schedule_hash": campaign.fingerprint(offsets)}
    path.write_text(json.dumps(cal))
    monkeypatch.setattr(sys, "argv", ["vpaexp", "--profile", "full", "--results", str(tmp_path),
                        "run", "--window", "single", "--scenario", "single", "--policy", "baseline",
                        "--workload", name])
    executor = Mock(side_effect=ConnectionError("offline test cluster"))
    monkeypatch.setattr(rq4, "execute_campaign", executor)
    with pytest.raises(ValueError, match="probe"):
        cli.main()
    executor.assert_not_called()
    probes = ["isolated", "overlap"] + (["cache_resident"] if workload.cache_resident_chain_bytes else [])
    evidence = {"requests": 2, "median": dict.fromkeys(workload.measurement_fields, 1)
                | {"db_fraction_of_handler": .8}, "aggregate_useful_GB_s": 1.0,
                "backend_status_counts": {"200": 2}}
    for broken in ({"requests": 1}, {"median": dict.fromkeys(workload.measurement_fields, None)}):
        path.write_text(json.dumps(cal | {"measurements": dict.fromkeys(probes, evidence) |
                                          {"overlap": evidence | broken}}))
        with pytest.raises(ValueError, match="probe"):
            cli.main()
        executor.assert_not_called()
    path.write_text(json.dumps(cal | {"measurements": dict.fromkeys(probes, evidence)}))
    with pytest.raises(ConnectionError):
        cli.main()
    plan = executor.call_args.args[1][config.APP]
    assert plan.workload == workload and plan.duration_s == 3600
    assert len(plan.schedule) == 10717 and plan.schedule.tolist() == offsets.tolist()


@pytest.mark.parametrize("name", ["crud-api", "crud-api-large", "crud-api-rich", "crud-api-rich-spring", "stream", "multichase"])
def test_calibrate_cli_records_measurements_from_the_probe_batch(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workload = Workload.load(name)
    payloads = {}

    def execute(profile: Profile, plans: dict[str, RunPlan], root: Path, fixed_budget: int | None) -> None:
        plan = plans[config.APP]
        case = plan.workload
        assert case is not None
        payloads[root.name] = case.payload
        write_run(plan.out_dir, client=[], duration_s=plan.duration_s,
                  sampler=[(i, 1, 200, 0, 0, 0) for i in range(10)],
                  meta={"image_id": "digest", "machine_id": "arm", "setting": "generous"})
        samples = dict.fromkeys(case.measurement_fields, 1.)
        if "db_s" in workload.measurement_fields:
            samples.update(db_s=.025, backend_status=200)
        # Match the raw data boundary used by the Kubernetes executor.
        telemetry = ["active", "kernel_start", "kernel_end", "kernel_s", "cpu_s", "dispatch_s", "measurements"]
        with (plan.out_dir / "client.csv").open("w", newline="") as out:
            writer = csv.writer(out)
            writer.writerow(["scheduled", "sent", "completed", "status", *telemetry])
            for i, offset in enumerate(plan.schedule):
                start = T0 + offset
                writer.writerow([start, start, start + .125, "ok", i+1 if root.name == "overlap" else 1,
                                 start, start + .1, .1, .01, .001, json.dumps(samples)])

    monkeypatch.setattr(rq4, "execute_campaign", execute)
    monkeypatch.setattr(sys, "argv", ["vpaexp", "--profile", "full", "--results", str(tmp_path),
                        "calibrate", "--window", "single", "--workload", name])
    cli.main()
    path, = tmp_path.glob("full/campaign/*/calibration/*/single-24x-target.json")
    record = json.loads(path.read_text())
    overlap = record["measurements"]["overlap"]
    assert overlap["requests"] == record["observed_active"] == record["kernel_overlap"]
    assert record["measurements"]["isolated"]["requests"] == 20
    assert payloads["overlap"] == payloads["isolated"] == workload.payload
    if "db_s" in workload.measurement_fields:
        assert overlap["median"]["db_fraction_of_handler"] == .25
        assert overlap["backend_status_counts"] == {"200": overlap["requests"]}
    if name == "stream":
        assert overlap["aggregate_useful_GB_s"] == pytest.approx(overlap["requests"] / .125e9)
    if name == "multichase":
        assert payloads["cache-resident"] == workload.payload | {
            "chain_bytes": workload.cache_resident_chain_bytes, "cache_resident": True}
        assert record["measurements"]["cache_resident"]["requests"] == 20
