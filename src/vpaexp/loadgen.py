"""Open-loop load generator (spec section 5)."""

from __future__ import annotations

import asyncio
import csv
import json
from collections.abc import Callable
import time
from pathlib import Path
from typing import Any, TextIO

import aiohttp
import numpy as np

from vpaexp.trace import Floats
from vpaexp.workload import numeric_result

RESULT_TOLERANCE = 1e-9  # the tolerance SeBS's validate_output uses
TELEMETRY = ["active", "created", "reused", "dispatch_s", "kernel_s", "cpu_s", "worker", "kernel_start", "kernel_end"]
DIAGNOSTICS = ["http_status", "error_kind", "stage", "exception_type", "errno", "detail"]
HEADER = ["scheduled", "sent", "completed", "status", "request_id", *TELEMETRY, "measurements", *DIAGNOSTICS]


def run_replay(
    url: str,
    schedule: Floats,
    payload: dict[str, Any],
    timeout_s: float | None,
    log_path: Path,
    expected_result: float | Callable[[Any], bool] | None = None,
) -> float:
    """Send one request per schedule entry (seconds from now). Returns the epoch time of replay start."""
    return asyncio.run(replay_async(url, schedule, payload, timeout_s, log_path, expected_result))


async def replay_async(
    url: str,
    schedule: Floats,
    payload: dict[str, Any],
    timeout_s: float | None,
    log_path: Path,
    expected_result: float | Callable[[Any], bool] | None,
    origin: tuple[float, float] | None = None,
    duration_s: float | None = None,
) -> float:
    loop = asyncio.get_running_loop()
    epoch0, mono0 = origin or (time.time(), loop.time())

    def epoch(mono: float) -> float:
        return epoch0 + (mono - mono0)

    timeout = aiohttp.ClientTimeout(total=timeout_s, ceil_threshold=float("inf"))
    connector = aiohttp.TCPConnector(limit=0, force_close=True)
    with open(log_path, "w", newline="") as f:
        out = csv.writer(f)
        out.writerow(HEADER)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session, asyncio.TaskGroup() as tasks:
            for request_id, offset in enumerate(np.sort(schedule).tolist()):
                delay = mono0 + offset - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                tasks.create_task(
                    _send_one(session, url, payload, expected_result, epoch(mono0 + offset), epoch, out, f, request_id,
                              mono0 + duration_s if duration_s is not None else None, timeout_s is not None)
                )
    return epoch0


async def _send_one(
    session: aiohttp.ClientSession,
    url: str,
    payload: dict[str, Any],
    expected_result: float | Callable[[Any], bool] | None,
    scheduled: float,
    epoch: Any,
    out: Any,
    f: TextIO,
    request_id: int,
    end: float | None,
    has_deadline: bool,
) -> None:
    loop = asyncio.get_running_loop()
    sent = loop.time()
    if end is not None and sent >= end:
        out.writerow([f"{scheduled:.6f}", "nan", "nan", "unsent", request_id, *(None for _ in HEADER[5:])])
        f.flush()
        return
    body: Any = {}
    status = "error"
    stage = "request_headers"
    http_status = error_kind = exception_type = error_number = detail = None
    try:
        async with session.post(url, json=payload, headers={"X-Request-ID": str(request_id)}, allow_redirects=False) as resp:
            http_status = resp.status
            stage = "response_body"
            raw = await resp.read()
            if http_status != 200:
                error_kind = "http_status"
                detail = raw[:1024].decode("utf-8", errors="replace")
            else:
                stage = "decode"
                body = json.loads(raw)
                stage = "validate"
                if _result_ok(body, expected_result):
                    status = "ok"
                else:
                    error_kind = "invalid_result"
                    detail = raw[:1024].decode("utf-8", errors="replace")
    except (aiohttp.ClientError, OSError, ValueError) as exc:
        exception_type = type(exc).__name__
        error_number = getattr(exc, "errno", None) or getattr(exc.__cause__, "errno", None)
        detail = str(exc) or repr(exc)
        if isinstance(exc, TimeoutError) and has_deadline:
            status = error_kind = "timeout"
        elif stage == "decode":
            error_kind = "invalid_json"
        elif stage == "validate":
            error_kind = "invalid_result"
        else:
            error_kind = "transport"
    out.writerow([f"{scheduled:.6f}", f"{epoch(sent):.6f}", f"{epoch(loop.time()):.6f}", status, request_id,
                  *(body.get(k) if isinstance(body, dict) else None for k in TELEMETRY),
                  json.dumps(body["measurements"]) if isinstance(body, dict) and "measurements" in body else None,
                  http_status, error_kind, stage if error_kind else None, exception_type, error_number, detail])
    f.flush()


def _result_ok(body: Any, expected: float | Callable[[Any], bool] | None) -> bool:
    if expected is None:
        return True
    return expected(body) if callable(expected) else numeric_result(body, expected)
