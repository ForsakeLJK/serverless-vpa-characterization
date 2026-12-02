"""SeBS 130.crud-api test route, with the shopping cart stored in a remote CouchDB."""
import http.client
import json
import os
import time
from urllib.parse import quote, urlsplit

DATABASE = urlsplit(os.environ["CART_DATABASE_URL"])
if DATABASE.scheme not in ("http", "https") or not DATABASE.hostname or DATABASE.username or DATABASE.query:
    raise ValueError("CART_DATABASE_URL must be an HTTP(S) database URL without credentials or a query")


def handler(event):
    request, = event["requests"]
    if event["size"] != "test" or request["route"] != "GET /cart/{id}":
        raise ValueError("expected the SeBS single-item test request")
    cart, product = request["body"]["cart"], request["path"]["id"]
    document = quote(f"{cart}:{product}", safe="")
    connection = (http.client.HTTPSConnection if DATABASE.scheme == "https" else http.client.HTTPConnection)(
        DATABASE.hostname, DATABASE.port)
    start = time.perf_counter()
    try:
        connection.request("GET", f"{DATABASE.path.rstrip('/')}/{document}")
        response = connection.getresponse()
        raw = response.read()
        elapsed = time.perf_counter() - start
        if response.status != 200:
            raise RuntimeError(f"CouchDB HTTP {response.status}, retry-after={response.getheader('Retry-After')}, "
                               f"db_s={elapsed:.9f}: {raw[:160]!r}")
    except (OSError, http.client.HTTPException) as exc:
        raise RuntimeError(f"CouchDB {type(exc).__name__} after {time.perf_counter() - start:.9f}s: {exc}") from exc
    finally:
        connection.close()
    item = json.loads(raw)
    item.pop("_id")
    revision = item.pop("_rev")
    return {"result": [item], "calibration_context": {"fixture_revision": revision,
                                                       "backend_server": response.getheader("Server")},
            "measurements": {"db_s": elapsed, "backend_status": response.status}}
