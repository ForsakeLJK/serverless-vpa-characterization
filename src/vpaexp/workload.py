"""Workload definitions and calibration identity for the ARM campaign."""

import hashlib
import importlib
import math
from collections.abc import Callable
import json
import tomllib
from dataclasses import asdict, dataclass, field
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

    environment: dict[str, str] = field(default_factory=dict)
    cache_resident_chain_bytes: int | None = None
    measurement_fields: list[str] = field(default_factory=list)

    def definition(self) -> dict[str, Any]:
        # Preserve the identity of previously calibrated profiles without optional settings.
        return {key: value for key, value in asdict(self).items()
                if value or key not in {"environment", "cache_resident_chain_bytes", "measurement_fields"}}

    def validate(self, body: Any) -> bool:
        module, name = self.validator.split(":")
        check: Callable[[Any, Any], bool] = getattr(importlib.import_module(module), name)
        if not check(body, self.expected_result):
            return False
        if not self.measurement_fields:
            return True
        samples = body.get("measurements", {})
        return all(isinstance(samples, dict) and type(samples.get(key)) in (int, float)
                   and math.isfinite(samples[key]) for key in self.measurement_fields)

    @classmethod
    def load(cls, name: str) -> "Workload":
        folder = Path("workloads")
        settings = tomllib.loads((folder / f"{name}.toml").read_text())
        fixture = settings.pop("fixture_profile", None)
        if fixture is not None:
            shared = tomllib.loads((folder / f"{fixture}.toml").read_text())
            settings = {key: shared[key] for key in ("payload", "expected_result", "validator",
                                                     "environment", "measurement_fields")} | settings
        profile = cls(name, **settings)
        control_size = profile.cache_resident_chain_bytes
        if control_size is not None and (profile.payload.get("cache_resident") is not False
                                         or not 0 < control_size < profile.payload["chain_bytes"]):
            raise ValueError("the cache-resident control must be smaller than the out-of-cache replay chain")
        return profile

    def calibration_key(self, testbed: str) -> str:
        data = json.dumps([testbed, self.definition()], sort_keys=True).encode()
        return hashlib.sha256(data).hexdigest()


def exact_result(body: Any, expected: Any) -> bool:
    return isinstance(body, dict) and type(body.get("result")) is type(expected) and body["result"] == expected


def rich_cart_result(body: Any, expected: list[dict[str, Any]]) -> bool:
    """Check all five write acknowledgements and the growing cart after each read."""
    results: list[Any] = []
    total = 0
    for count, line in enumerate(expected, start=1):
        total += line["line_total_cents"]
        results.extend([{}, {"lines": expected[:count], "total_cents": total}])
    return exact_result(body, results)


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
