"""Open-loop load generator (spec section 5)."""

from __future__ import annotations

import asyncio
import csv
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
HEADER = ["scheduled", "sent", "completed", "status", "request_id", *TELEMETRY]  # status is ok, error or timeout; read by records.read_client_log


def run_replay(
    url: str,
    schedule: Floats,
    payload: dict[str, Any],
    timeout_s: float,
    log_path: Path,
    expected_result: float | Callable[[Any], bool] | None = None,
) -> float:
    """Send one request per schedule entry (seconds from now). Returns the epoch time of replay start."""
    return asyncio.run(replay_async(url, schedule, payload, timeout_s, log_path, expected_result))


async def replay_async(
    url: str,
    schedule: Floats,
    payload: dict[str, Any],
    timeout_s: float,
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
    tasks: set[asyncio.Task[None]] = set()
    with open(log_path, "w", newline="") as f:
        out = csv.writer(f)
        out.writerow(HEADER)
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as session:
            for request_id, offset in enumerate(np.sort(schedule).tolist()):
                delay = mono0 + offset - loop.time()
                if delay > 0:
                    await asyncio.sleep(delay)
                task = asyncio.create_task(
                    _send_one(session, url, payload, expected_result, epoch(mono0 + offset), epoch, out, f, request_id,
                              mono0 + duration_s if duration_s is not None else None)
                )
                tasks.add(task)
                task.add_done_callback(tasks.discard)
            if tasks:
                await asyncio.gather(*tasks)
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
) -> None:
    loop = asyncio.get_running_loop()
    sent = loop.time()
    if end is not None and sent >= end:
        out.writerow([f"{scheduled:.6f}", "nan", "nan", "unsent", request_id])
        f.flush()
        return
    body: Any = {}
    try:
        async with session.post(url, json=payload, headers={"X-Request-ID": str(request_id)}) as resp:
            body = await resp.json(content_type=None)
            ok = resp.status == 200 and _result_ok(body, expected_result)
            status = "ok" if ok else "error"
    except TimeoutError:
        status = "timeout"
    except (aiohttp.ClientError, ValueError, OSError):
        status = "error"
    out.writerow([f"{scheduled:.6f}", f"{epoch(sent):.6f}", f"{epoch(loop.time()):.6f}", status, request_id,
                  *(body.get(k) if isinstance(body, dict) else None for k in TELEMETRY)])
    f.flush()


def _result_ok(body: Any, expected: float | Callable[[Any], bool] | None) -> bool:
    if expected is None:
        return True
    return expected(body) if callable(expected) else numeric_result(body, expected)
