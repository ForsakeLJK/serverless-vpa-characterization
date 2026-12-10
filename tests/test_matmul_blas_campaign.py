import json
import runpy
from dataclasses import asdict
from pathlib import Path
from unittest.mock import Mock

import pytest

from vpaexp import campaign, campaign_report, config, figures, metrics, records, rq4
from vpaexp.cluster import Profile
from vpaexp.run import RunPlan
from vpaexp.workload import Workload


@pytest.mark.parametrize("name", ["matmul-blas-2048", "matmul-blas-4096"])
def test_blas_matrix_uses_sizing_default_peak_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    workload = Workload.load(name)
    key = workload.calibration_key("full")
    cal = {"key": key, "cpu_m": None, "memory_bytes": 512 * config.MI, "service_s": 1.0,
           "schedule_hash": campaign.fingerprint(campaign.schedule("single", "target"))}
    folder = tmp_path / "sizing/full/campaign" / workload.name / "calibration" / key
    folder.mkdir(parents=True)
    (folder / "single-24x-target.json").write_text(json.dumps(cal))
    plans: list[RunPlan] = []

    def execute(profile: Profile, targets: dict[str, RunPlan], root: Path, budget: int | None) -> None:
        plan = targets[config.APP]
        plans.append(plan)
        plan.out_dir.mkdir(parents=True)
        assert plan.extra is not None
        meta = {**plan.extra, "setting": plan.setting, "replay_duration_s": plan.duration_s,
                "vpa_flags": asdict(plan.flags) if plan.flags else None, "allocation": asdict(plan.allocation)}
        (plan.out_dir / "run.json").write_text(json.dumps(meta))
        (plan.out_dir / "summary.json").write_text('{"valid": true}')

    monkeypatch.setattr(rq4, "execute_campaign", execute)
    monkeypatch.setattr(campaign, "load_run", Mock())
    monkeypatch.setattr(records, "load_run", Mock())
    monkeypatch.setattr(figures, "run_figures", Mock())
    monkeypatch.setattr(campaign_report, "analyze", Mock())
    monkeypatch.setattr(metrics, "static_memory", lambda run: {"observed_peak_bytes": 100 * config.MI + 1})
    script = Path(__file__).resolve().parents[1] / "scripts/matmul-blas-campaign.py"
    launch = runpy.run_path(str(script))["run_campaign"]
    launch(tmp_path, 15, name)
    launch(tmp_path, 15, name)
    assert [p.setting for p in plans] == ["default", "default", "static", "tuned", "tuned", "tuned"]
    assert [p.allocation.memory_bytes // config.MI for p in plans] == [512] + [116] * 5
    assert plans[2].extra is not None
    assert plans[2].extra["baseline_run_id"] == plans[1].out_dir.parent.name
    assert [(p.flags.recommender["memory-aggregation-interval"],
             p.flags.recommender["memory-histogram-decay-half-life"]) for p in plans if p.flags] == [
        ("15m0s", "15m0s"), ("15m0s", "15m0s"), ("5m0s", "15m0s"), ("15m0s", "5m0s"), ("5m0s", "5m0s")]
