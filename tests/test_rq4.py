import argparse
import json
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from vpaexp import cli, config, rq4
from vpaexp.config import MI
from vpaexp.run import RunPlan


def test_reservation_accounts_for_background_and_both_samplers() -> None:
    kc = Mock()
    node = {"metadata": {"name": "arm01"}, "status": {"nodeInfo": {"machineID": "arm"},
            "allocatable": {"memory": "16000Mi", "cpu": "64"},
            "conditions": [{"type": "MemoryPressure", "status": "False"}]}}
    kc.json.side_effect = [{"items": []}, {"items": [node]}]
    kc.run.side_effect = ["Non-terminated Pods: (1 in total)\n"
                          "  kube-system controller 2200m (3%) 3 (4%) 300Mi (1%) 500Mi (3%) 3m\n"
                          "Allocated resources:\n  cpu  2200m (3%)\n  memory  300Mi (1%)\n",
                          json.dumps({"kubeletconfig": {"systemReserved": {"memory": "1Gi"}}})]
    plan = rq4.reservation_plan(kc)
    assert plan["effective_budget"] == (16000 - 300 - 128) * MI
    assert plan["desired_system_reserved_bytes"] == (1024 + 16000 - 300 - 128 - 6656) * MI
    assert plan["allocated_cpu_m"] == 2200


def test_separate_objects_and_audit(tmp_path: Path) -> None:
    plans: dict[str, RunPlan] = {}
    pods = {}
    events = []
    for i, app in enumerate(["function", rq4.NEIGHBOR]):
        dep = config.deployment_manifest("vpaexp", "image", config.Allocation(30000, 2565 * MI), 72, app)
        resources = dep["spec"]["template"]["spec"]["containers"][0]["resources"]
        assert resources == {"requests": {"cpu": "30000m", "memory": "2565Mi"}, "limits": {"memory": "2565Mi"}}
        service = config.service_manifest("vpaexp", app, 30080 + i)
        assert dep["spec"]["selector"]["matchLabels"] == service["spec"]["selector"] == {"app": app}
        assert config.vpa_manifest("vpaexp", rq4.BUDGET, app)["spec"]["targetRef"]["name"] == app
        folder = tmp_path / app
        folder.mkdir()
        plans[app] = Mock(out_dir=folder)
        pods[app] = app + "-xyz"
        for resource, name in [("pods", pods[app]), ("verticalpodautoscalers", app)]:
            events.append({"objectRef": {"resource": resource, "name": name, "namespace": "vpaexp"}})
    audit = tmp_path / "audit.jsonl"
    audit.write_text("".join(json.dumps(e) + "\n" for e in [*events, {"objectRef": {
        "namespace": "elsewhere", "resource": "pods", "name": "function-xyz"}}]))
    rq4.split_audit(audit, "vpaexp", pods, plans)
    for i, plan in enumerate(plans.values()):
        assert [json.loads(line) for line in (plan.out_dir / "audit.jsonl").read_text().splitlines()] == events[i*2:i*2+2]


def test_pair_replay_records_one_origin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    import numpy as np

    from vpaexp.run import RunPlan

    plans = {}
    urls = {}
    observed: list[tuple[float, float]] = []
    for app in ["function", rq4.NEIGHBOR]:
        folder = tmp_path / app
        folder.mkdir()
        (folder / "run.json").write_text("{}")
        plans[app] = RunPlan(folder, "default", "A", 1, 4, np.array([0.0]), 0.01,
                             config.Allocation(30000, 250 * MI), 16, config.vpa_flags(4), 0.33)
        urls[app] = "http://unused"

    async def fake_replay(*args: Any) -> float:
        assert args[3] is None
        observed.append(args[-2])
        return float(args[-2][0])

    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemAvailable: 30000 kB\n")
    real_path = Path
    monkeypatch.setattr(rq4, "Path", lambda name: meminfo if name == "/proc/meminfo" else real_path(name))
    monkeypatch.setattr(rq4, "replay_async", fake_replay)
    monkeypatch.setattr(rq4, "capacity", lambda *_: {})
    asyncio.run(rq4.replay_pair(plans, urls, Mock(), tmp_path))
    assert len(observed) == 2 and observed[0] == observed[1]
    for plan in plans.values():
        assert json.loads((plan.out_dir / "run.json").read_text())["replay_start"] == observed[0][0]


@pytest.mark.parametrize("target_mib", [250, 1919])
def test_live_budget_uses_pod_rows_during_resize(target_mib: int) -> None:
    kc = Mock(namespace="vpaexp")
    kc.json.return_value = {"items": [{"metadata": {"name": "arm01"}, "status": {
        "nodeInfo": {"machineID": "arm"}, "allocatable": {"cpu": "64", "memory": "8474Mi"},
        "conditions": [{"type": "MemoryPressure", "status": "False"}]}}]}
    kc.run.return_value = f"""Non-terminated Pods: (5 in total)
      vpaexp function-abc 30 (47%) 30 (47%) {target_mib}Mi (3%) {target_mib}Mi (3%) 3m
      vpaexp function-neighbor-abc 30 (47%) 30 (47%) 250Mi (3%) 250Mi (3%) 3m
      vpaexp sampler 50m (0%) 0 (0%) 64Mi (0%) 0 (0%) 3m
      vpaexp sampler-neighbor 50m (0%) 0 (0%) 64Mi (0%) 0 (0%) 3m
      kube-system background 1200m (1%) 0 (0%) 1690Mi (20%) 0 (0%) 3m
    Allocated resources:
      cpu  60300m (94%)
      memory 2318Mi (27%)
    """
    state = rq4.capacity(kc, {"function-abc", "function-neighbor-abc"})
    assert state["allocatable_memory"] - state["other_requests"] == rq4.BUDGET
    assert state["allocated_memory"] == (1818 + 250 + target_mib) * MI
    assert state["other_pod_requests"]["kube-system/background"] == 1690 * MI
    kc.run.return_value = kc.run.return_value.replace("(5 in total)", "(6 in total)")
    with pytest.raises(ValueError, match="incomplete non-terminated"):
        rq4.capacity(kc)


def test_constrained_preflight_waits_for_rollout_accounting(monkeypatch: pytest.MonkeyPatch) -> None:
    steady = {"node": "arm01", "allocatable_memory": rq4.BUDGET + rq4.SAMPLER_MEMORY + 1000 * MI,
              "allocated_memory": 1000 * MI}
    surge = steady | {"allocated_memory": 1500 * MI}
    monkeypatch.setattr(rq4, "capacity", Mock(side_effect=[surge, steady]))
    monkeypatch.setattr("vpaexp.rq4.time.sleep", Mock())
    assert rq4.preflight_capacity(Mock(), ample=False) == steady


def test_persistent_shortfall_blocks_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"node": "arm01", "allocatable_memory": rq4.BUDGET + rq4.SAMPLER_MEMORY,
             "allocated_memory": 500 * MI}
    monkeypatch.setattr(rq4, "capacity", Mock(return_value=state))
    monkeypatch.setattr("vpaexp.rq4.time.monotonic", Mock(side_effect=[0, 91]))
    with pytest.raises(ValueError, match="6156 MiB"):
        rq4.preflight_capacity(Mock(), ample=False)
