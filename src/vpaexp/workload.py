"""Workload definitions and calibration identity for the ARM campaign."""

import importlib
import hashlib
from collections.abc import Callable
import json
import tomllib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class Workload:
    name: str
    image: str
    runtime: str
    source: str
    payload: dict[str, Any]
    expected_result: Any
    validator: str = "vpaexp.workload:numeric_result"

    def validate(self, body: Any) -> bool:
        module, name = self.validator.split(":")
        check: Callable[[Any, Any], bool] = getattr(importlib.import_module(module), name)
        return check(body, self.expected_result)

    @classmethod
    def load(cls, name: str) -> "Workload":
        return cls(name, **tomllib.loads((Path("workloads") / f"{name}.toml").read_text()))

    def calibration_key(self, testbed: str) -> str:
        data = json.dumps([testbed, asdict(self)], sort_keys=True).encode()
        return hashlib.sha256(data).hexdigest()

def numeric_result(body: Any, expected: float) -> bool:
    value = body.get("result") if isinstance(body, dict) else None
    return isinstance(value, (float, int)) and not isinstance(value, bool) and abs(float(value) - expected) <= 1e-9


def tuning_observations(runs: Path, case: dict[str, Any]) -> list[tuple[Path, dict[str, Any]]]:
    """Full valid observations under the same frozen calibration and arrival schedule."""
    observations = []
    for path in sorted(runs.glob("*/target/run.json")):
        report = path.with_name("summary.json")
        if not report.exists() or not json.loads(report.read_text())["valid"]:
            continue
        meta = json.loads(path.read_text())
        if (meta["replay_duration_s"] == 3600 and meta.get("scenario") == "single"
                and all(meta.get(k) == case.get(k) for k in ("calibration", "trace", "schedule_hash"))):
            observations.append((path.parent, meta))
    return observations
