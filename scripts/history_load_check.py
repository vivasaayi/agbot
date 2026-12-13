"""Exercise authenticated cursor reads under competing writes on the disposable test hub."""

import hashlib
import json
import secrets
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from threading import Barrier
from urllib.parse import urlencode, urlsplit

READERS = 4
ROWS = 25000
PAGE = 251  # Split timestamps containing multiple sensors across pages.
INSERT = """INSERT INTO time_series_points(entity_ref,metric,t,value_kind,scalar_value,source_ref,created_at)
VALUES(?, 'ndvi', ?, 'scalar', 0.5, ?, datetime('now'))"""


def seed(db, token):
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("""INSERT INTO marketplace_accounts(account_id,org_id,party_type,role_refs_json,status,created_at,updated_at)
          VALUES ('load-test','load-org','farmer','[]','active',datetime('now'),datetime('now'))""")
        conn.execute(
            """INSERT INTO portal_sessions(session_id,token_hash,account_id,org_id,created_at,expires_at,last_seen_at)
          VALUES('load-session',?,'load-test','load-org',datetime('now'),strftime('%Y-%m-%dT%H:%M:%SZ','now','+1 day'),datetime('now'))""",
            (hashlib.sha256(token.encode()).hexdigest(),),
        )
        for i in range(READERS + 1):
            field = f"load-{i}"
            conn.execute(
                "INSERT INTO fields(field_id,owner,name,boundary_json,created_at) VALUES(?,?,?,'{}',datetime('now'))",
                (field, "load-org" if i < READERS else "foreign-org", field),
            )
            conn.execute(
                """WITH RECURSIVE seq(i) AS (VALUES(0) UNION ALL SELECT i+1 FROM seq WHERE i+1<?)
             INSERT INTO time_series_points(entity_ref,metric,t,value_kind,scalar_value,source_ref,created_at)
             SELECT ?, 'ndvi',strftime('%Y-%m-%dT%H:%M:%SZ','2025-01-01', '+' || (i/4) || ' hours'), 'scalar',0.5,printf('sensor-%d',i%4),datetime('now') FROM seq""",
                (ROWS if i < READERS else 1, "field:" + field),
            )
        conn.commit()


def check_history(url, root):
    db = root / "hub.db"
    token = secrets.token_hex(32)
    seed(db, token)
    barrier = Barrier(READERS + 1, timeout=15)
    port = urlsplit(url).port

    def request(client, params, status=200):
        client.request(
            "GET",
            "/api/time-series/points?" + urlencode(params),
            headers={"Authorization": f"Bearer {token}"},
        )
        response = client.getresponse()
        body = response.read()
        if response.status != status:
            raise RuntimeError(f"expected {status}, received {response.status}")
        if status == 200:
            return json.loads(body)

    with closing(HTTPConnection("127.0.0.1", port, timeout=15)) as client:
        request(client, {"entity_ref": f"field:load-{READERS}", "limit": 1}, 404)
        request(client, {"entity_ref": "field:load-0"}, 422)

    def read(i):
        entity = f"field:load-{i}"
        params = {"entity_ref": entity, "end": "2025-12-31T23:59:59Z", "limit": PAGE}
        times = []
        previous = None
        count = 0
        with closing(HTTPConnection("127.0.0.1", port, timeout=15)) as client:
            barrier.wait()
            while True:
                start = time.perf_counter()
                result = request(client, params)
                times.append((time.perf_counter() - start) * 1000)
                if len(result["items"]) != min(PAGE, ROWS - count) or count >= ROWS:
                    raise ValueError("unexpected cursor page length")
                for row in result["items"]:
                    key = (row["t"], row["metric"], row["source_ref"])
                    if (
                        row["entity_ref"] != entity
                        or (previous and previous >= key)
                        or key[2] != f"sensor-{count % 4}"
                    ):
                        raise ValueError("out-of-order, duplicate or cross-field row")
                    previous = key
                    count += 1
                if result["next_cursor"] is None:
                    break
                params["cursor"] = result["next_cursor"]
            if count != ROWS:
                raise ValueError("missing history rows")
        return times

    def write():
        with closing(sqlite3.connect(db, timeout=15)) as conn:
            barrier.wait()
            for n in range(50):
                conn.executemany(
                    INSERT,
                    [
                        (f"field:load-{i}", f"2026-01-01T00:00:{n:02d}Z", "sensor-0")
                        for i in range(READERS)
                    ],
                )
                conn.commit()
                time.sleep(0.005)
            for i in range(READERS):
                if (
                    conn.execute(
                        "SELECT count(*) FROM time_series_points WHERE entity_ref=?",
                        (f"field:load-{i}",),
                    ).fetchone()[0]
                    != ROWS + 50
                ):
                    raise ValueError("missing writes")

    with ThreadPoolExecutor(READERS + 1) as pool:
        writer = pool.submit(write)
        times = sorted(t for group in pool.map(read, range(READERS)) for t in group)
        writer.result()
    print(
        json.dumps(
            {
                "rows": ROWS * READERS,
                "readers": READERS,
                "pages": len(times),
                "commits": 50,
                "p50_ms": round(times[len(times) // 2], 2),
                "p95_ms": round(times[len(times) * 95 // 100], 2),
                "max_ms": round(times[-1], 2),
            }
        )
    )
