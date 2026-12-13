"""Check authenticated hosted search only through a local or forwarded staging port."""

import http.client
import json
import os
import sys
from urllib.parse import quote


def check(port, expected):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Content-Type": "application/json"}

    def request(path, payload=None, status=200):
        conn.request(
            "GET" if payload is None else "POST",
            path,
            None if payload is None else json.dumps(payload),
            headers,
        )
        response = conn.getresponse()
        raw = response.read()
        if response.status != status:
            raise RuntimeError(f"{path.split('?')[0]} returned {response.status}")
        if status == 200 and raw:
            return json.loads(raw)

    search = "/api/spatial/search?bbox=-180,-90,180,90&layer="
    request(search + "fields", status=401)
    token = request(
        "/api/portal/login", {"access_code": os.environ["AGBOT_TEST_ACCESS_CODE"]}
    )["token"]
    try:
        headers["Authorization"] = "Bearer " + token
        fields = request(search + "fields&limit=500")["ids"]
        products = request(search + "products&limit=500")["ids"]
        count = 0
        for field in fields:
            rows = request(
                search + "rasters&limit=500&field_id=" + quote(field, safe="")
            )["items"]
            count += len(rows)
        print(
            f"Hosted search: {len(fields)} fields, {len(products)} geographic products, {count} ready rasters"
        )
        if count != expected:
            raise RuntimeError("unexpected visibility or raster count")
    finally:
        request("/api/portal/logout", {})
        conn.close()


if __name__ == "__main__":
    check(int(sys.argv[1]), int(sys.argv[2]))
