"""Five configured workwear lines, each followed by a cart read from CouchDB."""
import http.client
import json
import uuid
from urllib.parse import quote, urlencode

from crud_large import DATABASE, DB_PATH, db_call


def summarize(rows):
    lines = []
    total = 0
    for row in rows:
        item = row["doc"]
        quantity = item["quantity"]
        if sum(part["quantity"] for part in item["deliveries"]) != quantity:
            raise ValueError(f"delivery quantities differ from ordered quantity for {item['sku']}")
        discount = sum(entry["amount_cents"] for entry in item["discounts"])
        line_total = quantity * item["unit_price_cents"] - discount
        total += line_total
        lines.append({"sku": item["sku"], "options": item["options"], "deliveries": item["deliveries"],
                      "quantity": quantity, "discount_cents": discount, "line_total_cents": line_total})
    return {"lines": lines, "total_cents": total}


def handler(event):
    items = event["lines"]
    if len(items) != 5:
        raise ValueError("expected five workwear lines")
    cart = uuid.uuid4().hex
    query = urlencode({"startkey": json.dumps(cart + ":"), "endkey": json.dumps(cart + ";"),
                       "inclusive_end": "false", "include_docs": "true"})
    connection_type = http.client.HTTPSConnection if DATABASE.scheme == "https" else http.client.HTTPConnection
    connection = connection_type(DATABASE.hostname, DATABASE.port)
    results = []
    db_s = query_bytes = max_query_bytes = 0
    try:
        for item in items:
            document = quote(f"{cart}:{item['product_id']}", safe="")
            body = json.dumps(dict(item, cart_id=cart)).encode()
            _, _, elapsed = db_call(connection, "PUT", f"{DB_PATH}/{document}", 201, body)
            db_s += elapsed
            results.append({})
            response, raw, elapsed = db_call(connection, "GET", f"{DB_PATH}/_all_docs?{query}", 200)
            db_s += elapsed
            query_bytes += len(raw)
            max_query_bytes = max(max_query_bytes, len(raw))
            results.append(summarize(json.loads(raw)["rows"]))
    finally:
        connection.close()
    return {"result": results, "calibration_context": {"backend_server": response.getheader("Server")},
            "measurements": {"db_s": db_s, "backend_status": response.status,
                             "query_bytes": query_bytes, "max_query_bytes": max_query_bytes}}
