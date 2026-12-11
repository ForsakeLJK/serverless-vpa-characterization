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
from threading import Barrier, Lock, Thread
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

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
    command = [sys.executable, "function/server.py"]
    if module == "spring":
        jar = Path("function/crud-spring/target/cart-1.jar")
        if not jar.exists():
            pytest.skip("build the Java 21 service with mvn -f function/crud-spring/pom.xml package")
        command = ["java", "-jar", str(jar)]
    with subprocess.Popen(command, env=env, stderr=subprocess.PIPE,
                          stdout=subprocess.DEVNULL, text=True) as proc:
        try:
            for _ in range(800 if module == "spring" else 200):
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
    request = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as resp:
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


@pytest.mark.parametrize(("name", "module"), [("crud-api-large", "crud_large"), ("crud-api-rich", "crud_rich"),
                                              ("crud-api-rich-spring", "spring")])
def test_crud_large_interleaved_carts_and_retry_after_failed_write(name: str, module: str) -> None:
    workload = Workload.load(name)
    documents: dict[str, dict[str, Any]] = {}
    lock, overlap = Lock(), Barrier(2)
    queries: list[int] = []
    fail_write = False

    class Database(BaseHTTPRequestHandler):
        def reply(self, status: int, body: Any) -> None:
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        def do_PUT(self) -> None:
            assert "Authorization" not in self.headers
            item = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            key = f"{item['cart_id']}:{item['product_id']}"
            assert unquote(self.path) == f"/large/{key}"
            with lock:
                if key in documents or (fail_write and item["product_id"] == "new-id-1"):
                    self.reply(409, {"error": "conflict"})
                    return
                documents[key] = item
                first_pair = len(documents) <= 2
            if first_pair:
                overlap.wait(timeout=5)
            self.reply(201, {"ok": True})

        def do_GET(self) -> None:
            url = urlsplit(self.path)
            assert "Authorization" not in self.headers
            assert url.path == "/large/_all_docs"
            query = parse_qs(url.query)
            assert query["include_docs"] == ["true"] and query["inclusive_end"] == ["false"]
            low, high = (json.loads(query[k][0]) for k in ("startkey", "endkey"))
            with lock:
                rows = [{"doc": documents[k]} for k in sorted(documents) if low <= k < high]
                queries.append(len(rows))
            self.reply(200, {"rows": rows})

    with ThreadingHTTPServer(("127.0.0.1", 0), Database) as db:
        thread = Thread(target=db.serve_forever)
        thread.start()
        try:
            endpoint = f"http://127.0.0.1:{db.server_port}/large"
            with serve(module, Path("function/crud"), CART_DATABASE_URL=endpoint) as url:
                with concurrent.futures.ThreadPoolExecutor(2) as pool:
                    answers = list(pool.map(lambda _: invoke(url, workload.payload), range(2)))
                assert sorted(queries) == sorted([1, 2, 3, 4, 5] * 2)
                fail_write = True
                with pytest.raises(urllib.error.HTTPError) as error:
                    invoke(url, workload.payload)
                assert "CouchDB PUT HTTP 409" in json.load(error.value)["error"]
                fail_write = False
                answers.append(invoke(url, workload.payload))
        finally:
            db.shutdown()
            thread.join()
    assert all(workload.validate(answer) for answer in answers)
    assert all(answer["measurements"]["db_s"] > 0 for answer in answers)
    assert all(answer["calibration_context"] == answers[0]["calibration_context"] for answer in answers)
    if name in ("crud-api-rich", "crud-api-rich-spring"):
        assert all(a["measurements"]["query_bytes"] > a["measurements"]["max_query_bytes"] > 0 for a in answers)
        answers[0]["result"][3]["lines"][0]["options"]["size"] = "incorrect"
        assert not workload.validate(answers[0])
    assert len(documents) == 16 and len({doc["cart_id"] for doc in documents.values()}) == 4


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
