"""Exercise the image entry point with real HTTP requests and the locally compiled kernels."""
import concurrent.futures
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

import pytest

from vpaexp.workload import Workload


def port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextmanager
def serve(module: str, folder: Path, **environment: str) -> Iterator[str]:
    with socket.socket() as reserved:
        reserved.bind(("127.0.0.1", 0))
        request_port = reserved.getsockname()[1]
        health_port = port()
    env = os.environ | environment | {"PORT": str(request_port), "HEALTH_PORT": str(health_port),
                                      "FUNCTION_MODULE": module, "PYTHONPATH": str(folder.resolve())}
    with subprocess.Popen([sys.executable, "function/server.py"], env=env, stderr=subprocess.PIPE,
                          stdout=subprocess.DEVNULL, text=True) as proc:
        try:
            for _ in range(200):
                if proc.poll() is not None:
                    pytest.fail(proc.stderr.read() if proc.stderr else "handler exited")
                try:
                    with urllib.request.urlopen(f"http://127.0.0.1:{health_port}/", timeout=1) as resp:
                        assert json.load(resp) == "ok"
                    break
                except OSError:
                    time.sleep(.025)
            else:
                pytest.fail("readiness endpoint did not respond")
            yield f"http://127.0.0.1:{request_port}/"
        finally:
            proc.terminate()


def invoke(url: str, payload: dict[str, Any]) -> dict[str, Any]:
    with urllib.request.urlopen(url, data=json.dumps(payload).encode(), timeout=10) as resp:
        body: dict[str, Any] = json.load(resp)
        return body


def test_crud_reads_the_fixture_once_per_request_and_checks_its_identity() -> None:
    workload = Workload.load("crud-api")
    item = dict(workload.expected_result[0])
    paths: list[str] = []

    class Database(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            paths.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"_id": "cart:product", "_rev": "1-fixture", **item}).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Database) as db:
        thread = Thread(target=db.serve_forever)
        thread.start()
        try:
            endpoint = f"http://127.0.0.1:{db.server_port}/shopping_cart"
            with serve("crud", Path("function/crud"), CART_DATABASE_URL=endpoint) as url:
                answer = invoke(url, workload.payload)
                assert workload.validate(answer)
                assert answer["measurements"]["db_s"] > 0
                assert answer["calibration_context"]["fixture_revision"] == "1-fixture"
                item["quantity"] += 1
                assert not workload.validate(invoke(url, workload.payload))
        finally:
            db.shutdown()
            thread.join()
    assert paths == [f"/shopping_cart/{item['cart_id']}%3Agame-gothic"] * 2


@pytest.fixture(scope="module")
def native_handlers(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("native")
    source = Path("function/memory")
    for module in source.glob("*.py"):
        shutil.copy(module, folder)
    subprocess.run(["cc", "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-O3", "-shared", "-fPIC",
                    *map(str, source.glob("*.c")), "-o", str(folder / "kernels.so")], check=True)
    return folder


def test_stream_reports_all_four_kernels_and_reference_byte_counts(native_handlers: Path) -> None:
    workload = Workload.load("stream")
    payload = workload.payload | {"array_length": 65536, "iterations": 3}
    with serve("stream", native_handlers, EFFECTIVE_LLC_BYTES="32768") as url:
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            answers = list(pool.map(lambda _: invoke(url, payload), range(2)))
    for answer in answers:
        assert workload.validate(answer)
        m = answer["measurements"]
        assert m["useful_bytes"] == 15728640
        for kernel, width in [("copy", 16), ("scale", 16), ("add", 24), ("triad", 24)]:
            assert m[f"{kernel}_GB_s"] * m[f"{kernel}_s"] * 1e9 == pytest.approx(width * 65536 * 3)


def test_multichase_checks_both_cache_regimes_at_the_same_load_count(native_handlers: Path) -> None:
    workload = Workload.load("multichase")
    payload = workload.payload | {"chain_bytes": 64 * 2048, "dereferences": 2049}
    with serve("multichase", native_handlers, EFFECTIVE_LLC_BYTES="32768") as url:
        for config in [payload, payload | {"chain_bytes": workload.cache_resident_chain_bytes, "cache_resident": True}]:
            answer = invoke(url, config)
            assert workload.validate(answer)
            m = answer["measurements"]
            assert m["final_position"] == m["expected_position"]
            assert m["dereferences"] == 2049
            assert m["ns_per_load"] == pytest.approx(m["chase_s"] * 1e9 / 2049)
        with pytest.raises(urllib.error.HTTPError):
            invoke(url, payload | {"cache_resident": True})
