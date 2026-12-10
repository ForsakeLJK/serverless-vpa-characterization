"""SeBS 130.crud-api large on CouchDB, with a private write cart per invocation."""
import http.client
import json
import os
import time
import uuid
from urllib.parse import quote, urlencode, urlsplit


DATABASE = urlsplit(os.environ["CART_DATABASE_URL"])
if (DATABASE.scheme not in ("http", "https") or not DATABASE.hostname or DATABASE.username is not None
        or DATABASE.query or DATABASE.fragment or not DATABASE.path.strip("/")):
    raise ValueError("CART_DATABASE_URL must identify an HTTP(S) database without credentials or a query")
DB_PATH = DATABASE.path.rstrip("/")


def db_call(connection, method, path, expected_status, body=None):
    start = time.perf_counter()
    try:
        connection.request(method, path, body=body, headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        raw = response.read()
    except (OSError, http.client.HTTPException) as exc:
        raise RuntimeError(f"CouchDB {method} {type(exc).__name__} after {time.perf_counter() - start:.9f}s") from exc
    elapsed = time.perf_counter() - start
    if response.status != expected_status:
        raise RuntimeError(f"CouchDB {method} HTTP {response.status}, retry-after={response.getheader('Retry-After')}, "
                           f"db_s={elapsed:.9f}: {raw[:160]!r}")
    return response, raw, elapsed


def cart_summary(rows):
    products = [row["doc"] for row in rows]
    cost = sum(product["price"] * product["quantity"] for product in products)
    quantity = sum(product["quantity"] for product in products)
    return {"products": [product["name"] for product in products],
            "total_cost": cost, "avg_price": cost / quantity if quantity else 0.0}


def handler(event):
    if event["size"] != "large" or len(event["requests"]) != 10:
        raise ValueError("expected the ten operations of the SeBS large input")
    # All operations in this event refer to one logical cart. Allocate its physical ID after the fork.
    cart = uuid.uuid4().hex
    # CouchDB orders document IDs by key. This range contains exactly the cart's "cart:product" IDs.
    query = urlencode({"startkey": json.dumps(cart + ":"), "endkey": json.dumps(cart + ";"),
                       "inclusive_end": "false", "include_docs": "true"})
    connection_type = http.client.HTTPSConnection if DATABASE.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(DATABASE.hostname, DATABASE.port)
    results = []
    db_s = 0.0
    try:
        for request in event["requests"]:
            if request["route"] == "PUT /cart":
                body = request["body"]
                product = {key: body[key] for key in ("product_id", "name", "price", "quantity")}
                product["cart_id"] = cart
                document = quote(f"{cart}:{product['product_id']}", safe="")
                response, _, elapsed = db_call(connection, "PUT", f"{DB_PATH}/{document}", 201,
                                               json.dumps(product).encode())
                results.append({})
            elif request["route"] == "GET /cart":
                response, raw, elapsed = db_call(connection, "GET", f"{DB_PATH}/_all_docs?{query}", 200)
                results.append(cart_summary(json.loads(raw)["rows"]))
            else:
                raise ValueError(f"unknown cart route: {request['route']}")
            db_s += elapsed
    finally:
        connection.close()
    return {"result": results, "calibration_context": {"backend_server": response.getheader("Server")},
            "measurements": {"db_s": db_s, "backend_status": response.status}}
