"""HTTP wrapper around the SeBS function (spec section 3). Standard library only.

One process per request, forked from a parent that has already imported the function
and its dependencies, so every invocation is warm. The parent is single-threaded.

POST / on PORT        body: the SeBS event as JSON; response: the handler's return value.
GET  / on HEALTH_PORT answered by the parent without forking (readiness probe).
"""

from __future__ import annotations

import collections
import importlib
import json
import os
import selectors
import signal
import socket
import time
from typing import Any, Callable

# The campaign volume survives container restarts. Other callers log to stdout.
EVENT_FD = (os.open(os.environ["WORKER_EVENT_LOG"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            if "WORKER_EVENT_LOG" in os.environ else 1)

Handler = Callable[[dict[str, Any]], Any]


def _listen(port: int) -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(("0.0.0.0", port))
    s.listen(4096)
    s.setblocking(False)
    return s


def _read_headers(conn: socket.socket) -> tuple[bytes, int, str | None]:
    """Read headers and keep the request ID before receiving the rest of the body."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(65536)
        if not chunk:
            raise ConnectionError("client closed before sending a request")
        data += chunk
    head, body = data.split(b"\r\n\r\n", 1)
    request_id = None
    length = 0
    for line in head.split(b"\r\n")[1:]:
        name, _, value = line.partition(b":")
        if name.strip().lower() == b"x-request-id":
            request_id = value.strip().decode("ascii")
        if name.strip().lower() == b"content-length":
            length = int(value)
    return body, length, request_id


def _respond(conn: socket.socket, status: str, body: bytes) -> None:
    head = f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    conn.sendall(head.encode() + body)


def _serve_one(conn: socket.socket, handler: Handler, accepted: float, active: int, created: int) -> None:
    """Runs in the forked child."""
    conn.setblocking(True)
    request_id = None
    stage = "read_request"

    def record(event: str, **fields: Any) -> None:
        # A single write keeps short JSON records intact across concurrent child processes.
        line = json.dumps({"event": event, "id": request_id, "t": time.time(), **fields}) + "\n"
        os.write(EVENT_FD, line.encode())

    try:
        raw, length, request_id = _read_headers(conn)
        stage = "read_body"
        while len(raw) < length:
            chunk = conn.recv(65536)
            if not chunk:
                raise ConnectionError("client closed mid-body")
            raw += chunk
        stage = "decode"
        event = json.loads(raw)
        record("dispatch", created=created, active=active, dispatch=time.monotonic() - accepted)
        start = time.monotonic()
        cpu = time.process_time()
        kernel_start = time.time()
        stage = "handler"
        result = handler(event)
        kernel_end, kernel_s, cpu_s = time.time(), time.monotonic() - start, time.process_time() - cpu
        record("handler_completed")
        body = json.dumps(dict(result, kernel_start=kernel_start, kernel_end=kernel_end, kernel_s=kernel_s,
                               cpu_s=cpu_s, dispatch_s=start-accepted, active=active, created=created, reused=False)).encode()
        stage = "response_write"
        _respond(conn, "200 OK", body)
        record("response_written", http_status=200)
    except Exception as exc:
        record("error", stage=stage, exception_type=type(exc).__name__, detail=str(exc)[:512],
               errno=getattr(exc, "errno", None))
        if stage != "response_write" and not isinstance(exc, ConnectionError):
            try:
                _respond(conn, "500 Internal Server Error", json.dumps({"error": repr(exc)}).encode())
                record("response_written", http_status=500)
            except OSError as write_error:
                record("error", stage="response_write", exception_type=type(write_error).__name__,
                       errno=write_error.errno, detail=str(write_error))
    finally:
        conn.close()


def _answer_health(conn: socket.socket) -> None:
    try:
        conn.settimeout(1.0)
        conn.recv(65536)
        _respond(conn, "200 OK", b'"ok"')
    except OSError:
        pass
    finally:
        conn.close()


def serve(handler: Handler, port: int, health_port: int) -> None:
    function_sock, health_sock = _listen(port), _listen(health_port)
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    signal.set_wakeup_fd(wake_w)

    sel = selectors.DefaultSelector()
    for fileobj in (function_sock, health_sock, wake_r):
        sel.register(fileobj, selectors.EVENT_READ)

    waiting: collections.deque[tuple[socket.socket, float]] = collections.deque()
    running = created = 0
    while True:
        for key, _ in sel.select(timeout=1.0):
            if key.fileobj is wake_r:
                try:
                    os.read(wake_r, 4096)
                except BlockingIOError:
                    pass
                continue
            listener: socket.socket = key.fileobj  # type: ignore[assignment]
            while True:
                try:
                    conn, _ = listener.accept()
                except BlockingIOError:
                    break
                if listener is health_sock:
                    _answer_health(conn)
                else:
                    waiting.append((conn, time.monotonic()))

        while running:
            try:
                pid, _ = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                running = 0
                break
            if pid == 0:
                break
            running -= 1

        while waiting:
            conn, accepted = waiting.popleft()
            created += 1
            pid = os.fork()
            if pid == 0:
                signal.set_wakeup_fd(-1)
                signal.signal(signal.SIGCHLD, signal.SIG_DFL)
                function_sock.close()
                health_sock.close()
                try:
                    _serve_one(conn, handler, accepted, running + 1, created)
                finally:
                    os._exit(0)
            conn.close()
            running += 1


if __name__ == "__main__":
    module = importlib.import_module(os.environ.get("FUNCTION_MODULE", "function"))
    serve(
        module.handler,
        port=int(os.environ.get("PORT", "8080")),
        health_port=int(os.environ.get("HEALTH_PORT", "8081")),
    )
