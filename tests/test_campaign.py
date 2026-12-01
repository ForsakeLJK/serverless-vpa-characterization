import argparse
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from vpaexp import campaign, cli, config, metrics, rq4
from vpaexp.campaign_report import analyze
from vpaexp.records import load_run
from vpaexp.workload import Workload

from .synthetic import scenario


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
    (folder / "single-24x-target.json").write_text(json.dumps({
        "key": workload.calibration_key("full"), "cpu_m": 30000, "service_s": .95,
        "memory_bytes": 2048 * config.MI, "schedule_hash": campaign.fingerprint(campaign.schedule("single", "target")),
    }))
    with pytest.raises(ConnectionError, match="offline test cluster"):
        cli.main()
    plan = executor.call_args.args[1][config.APP]
    assert (plan.k, plan.duration_s, len(plan.schedule)) == (24, 120, 207)
    assert plan.flags == config.campaign_flags()


@pytest.mark.parametrize("policy", ["static", "baseline"])
@pytest.mark.parametrize("neighbor", [True, False])
def test_contention_command_uses_stream_calibration_and_common_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: str, neighbor: bool
) -> None:
    args = argparse.Namespace(profile="full", results=tmp_path, workload="pagerank", scenario="contention",
                              window="contention", policy=policy, neighbor=neighbor, config=None, limit_s=None,
                              budget_mib=6656, k=4, keep_every=1, trace="target")
    workload = Workload.load(args.workload)
    for stream, mib in (("target", 900), ("neighbor", 1100)):
        destination = campaign.calibration_file(args, workload, stream)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps({"key": workload.calibration_key("full"), "cpu_m": 30000,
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
    assert target.allocation == config.Allocation(30000, 900*config.MI)
    assert (target.flags is None) == (policy == "static")
    assert len(plans) == 1 + int(neighbor)
    if neighbor:
        other = plans[rq4.NEIGHBOR]
        assert len(other.schedule) == 11464 and other.flags == config.campaign_flags()
        assert other.allocation == config.Allocation(30000, 1100*config.MI)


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
