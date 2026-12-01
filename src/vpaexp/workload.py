"""Workload definitions and calibration identity for the ARM campaign."""

import hashlib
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
    expected_result: float

    @classmethod
    def load(cls, name: str) -> "Workload":
        return cls(name, **tomllib.loads((Path("workloads") / f"{name}.toml").read_text()))

    def calibration_key(self, testbed: str) -> str:
        data = json.dumps([testbed, asdict(self)], sort_keys=True).encode()
        return hashlib.sha256(data).hexdigest()
