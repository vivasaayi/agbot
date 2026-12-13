"""Exercise the real appliance and a disposable PostGIS projection on synthetic farms."""

import argparse
import hashlib
import json
import math
import os
import secrets
import sqlite3
import subprocess
import tempfile
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone, timedelta
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from threading import Barrier
from urllib.parse import urlencode

from postgis_projection import refresh
from postgis_rehearsal import IMAGE, ephemeral_database

ORGS = 16
FIELDS = 64
POINTS = 1024
CLIENTS = 32
MIX = (
    "history",
    "spatial",
    "history",
    "write",
    "history",
    "spatial",
    "history",
    "denied",
)
MIN_RATE, MAX_P95, MAX_P99 = 100, 500, 1000


def field(org, n):
    return f"load-{org:02}-{n:02}"


def seed(snapshot, tokens):
    with closing(sqlite3.connect(snapshot)) as db:
        for i, token in enumerate(tokens):
            org, user = f"org-{i % ORGS}", f"user-{i}"
            db.execute(
                """INSERT INTO marketplace_accounts
                (account_id,org_id,party_type,role_refs_json,status,created_at,updated_at)
                VALUES (?,?,'farmer','[]','active',datetime('now'),datetime('now'))""",
                (user, org),
            )
            db.execute(
                """INSERT INTO portal_sessions
                (session_id,token_hash,account_id,org_id,created_at,expires_at,last_seen_at)
                VALUES(?,?,?,?,datetime('now'),strftime('%Y-%m-%dT%H:%M:%SZ','now','+1 day'),datetime('now'))""",
                (user, hashlib.sha256(token.encode()).hexdigest(), user, org),
            )
        # Overlap each tenant's fields so a missing scope filter changes the expected set.
        for org in range(ORGS):
            for n in range(FIELDS):
                x, y = 77 + n % 8 / 100, 12 + n // 8 / 100
                shape = {
                    "type": "Polygon",
                    "coordinates": [
                        [
                            [x, y],
                            [x + 0.005, y],
                            [x + 0.005, y + 0.005],
                            [x, y + 0.005],
                            [x, y],
                        ]
                    ],
                }
                key = field(org, n)
                db.execute(
                    """INSERT INTO fields(field_id,owner,name,boundary_json,created_at)
                    VALUES(?,?,?,?,datetime('now'))""",
                    (key, f"org-{org}", key, json.dumps(shape)),
                )
        db.execute(
            """WITH RECURSIVE seq(i) AS (VALUES(0) UNION ALL SELECT i+1 FROM seq WHERE i+1<?)
            INSERT INTO time_series_points(entity_ref,metric,t,value_kind,scalar_value,source_ref,created_at)
            SELECT 'field:'||field_id, 'ndvi',strftime('%Y-%m-%dT%H:%M:%SZ','2023-01-01','+'||(i/4*4)||' days'),
              'scalar',0.2+(i%60)/100.0,printf('sensor-%d',i%4),datetime('now')
            FROM fields CROSS JOIN seq ORDER BY field_id,i""",
            (POINTS,),
        )
        if (
            db.execute("SELECT count(*) FROM time_series_points").fetchone()[0]
            != ORGS * FIELDS * POINTS
        ):
            raise ValueError("unexpected seed size")
        db.commit()
        db.execute("VACUUM INTO ?", (str(snapshot.with_name("load.db")),))


def docker(*args, **options):
    return subprocess.check_output(["docker", *args], text=True, **options).strip()


@contextmanager
def appliance(image, snapshot, tokens, baseline=None):
    """Create anonymous storage and a short-lived network for this test only."""
    name = "gis-load-" + secrets.token_hex(8)
    reader = secrets.token_hex(32)
    with ExitStack() as scope:
        cmd, uri = scope.enter_context(
            ephemeral_database(expose=True, memory_mib=2048 if baseline else 512)
        )
        network = docker("network", "create", name)
        scope.callback(docker, "network", "rm", network)
        db_container = cmd[3]
        docker("network", "connect", "--alias", "projection", network, db_container)
        scope.callback(docker, "network", "disconnect", network, db_container)
        app = docker(
            "create",
            "--network",
            network,
            "--publish",
            "127.0.0.1::8080",
            "--cpus",
            "4",
            "--memory",
            "4g",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--read-only",
            "--tmpfs",
            "/tmp",
            "-e",
            "RUNTIME_MODE=SIMULATION",
            "-e",
            "GEO_HUB__BOOTSTRAP__ACCESS_CODE",
            "-e",
            "GEO_HUB__BOOTSTRAP__SEED_DEMO=false",
            "-e",
            "GEO_HUB__SECURITY__REQUIRE_SESSION=true",
            "-e",
            "GEO_HUB__SECURITY__RATE_LIMIT_PER_MIN=0",
            "-e",
            "GEO_HUB__PIPELINE__ENABLED=false",
            "-e",
            (
                "GEO_HUB__DATABASE_URL=postgres://private"
                if baseline
                else "GEO_HUB__DATABASE_URL=sqlite:///opt/agbot/db/load.db"
            ),
            "-e",
            "AGBOT_APPLIANCE_URL_FILE=/opt/agbot/db/writer",
            "-e",
            "GEO_HUB__STORAGE__POSTGIS_URL_FILE=/opt/agbot/data/reader",
            image,
            env={
                **os.environ,
                "GEO_HUB__BOOTSTRAP__ACCESS_CODE": secrets.token_hex(32),
            },
        )
        scope.callback(docker, "rm", "-fv", app)
        helper = ["run", "--rm", "--network", "none", "--volumes-from", app]
        docker(*helper, baseline or image, "geo_hub", "migrate")
        docker(*helper, baseline or image, "geo_hub", "backup", "/opt/agbot/db/seed.db")
        docker("cp", app + ":/opt/agbot/db/seed.db", str(snapshot))
        seed(snapshot, tokens)
        snapshot = snapshot.with_name("load.db")
        if baseline:
            import psycopg
            from appliance_migration import migrate

            password = secrets.token_hex(32)
            db = scope.enter_context(psycopg.connect(uri, autocommit=True))
            db.execute(Path("scripts/raster_authority.sql").read_text())
            db.execute("CREATE ROLE gis_sync NOLOGIN")
            for org in range(ORGS):
                db.execute(
                    "INSERT INTO raster.principals VALUES (%s,%s)",
                    (f"loader{org}", f"org-{org}"),
                )
            # A fixture can contain several organizations, unlike the
            # single-organization deployment helper. Apply the same schema directly.
            migrate(snapshot, db, apply=True)
            db.execute(Path("scripts/hosted_spatial.sql").read_text())
            db.execute(f"CREATE ROLE gis_writer LOGIN PASSWORD '{password}'")
            db.execute(
                "GRANT USAGE ON SCHEMA appliance TO gis_writer; GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA appliance TO gis_writer; GRANT USAGE ON ALL SEQUENCES IN SCHEMA appliance TO gis_writer"
            )
            db.execute("ANALYZE appliance.time_series_points")
            docker(
                *helper,
                "-i",
                image,
                "sh",
                "-c",
                "umask 077; cat >db/writer",
                input=f"postgresql://gis_writer:{password}@projection/postgres",
            )
        elif refresh(snapshot, cmd) != (ORGS * FIELDS, 0, ORGS):
            raise ValueError("unexpected spatial projection")
        subprocess.run(
            cmd,
            input=f"CREATE ROLE load_reader LOGIN PASSWORD '{reader}' IN ROLE agbot_reader;",
            text=True,
            check=True,
            capture_output=True,
        )
        docker(
            *helper,
            "-i",
            image,
            "sh",
            "-c",
            "umask 077; cat >data/reader",
            input=f"postgresql://load_reader:{reader}@projection/postgres",
        )
        if not baseline:
            with snapshot.open("rb") as src:
                docker(*helper, "-i", image, "sh", "-c", "cat >db/load.db", stdin=src)
        docker("start", app)
        port = int(docker("port", app, "8080/tcp").split(":")[-1])
        for _ in range(100):
            try:
                with closing(HTTPConnection("127.0.0.1", port, timeout=2)) as client:
                    client.request("GET", "/health")
                    if client.getresponse().status == 200:
                        break
            except (HTTPException, OSError):
                pass
            time.sleep(0.2)
        else:
            raise RuntimeError("Geo Hub startup failed")
        yield port, app, db if baseline else None


DATES = [
    (datetime(2023, 1, 1) + timedelta(days=i * 4)).strftime("%Y-%m-%dT00:00:00Z")
    for i in range(POINTS // 4)
]


def validate(kind, org, key, status, data, offset=0):
    if status != (404 if kind == "denied" else 200):
        raise ValueError("http_" + str(status))
    if kind == "denied":
        return
    if kind == "spatial":
        valid = (
            data["ids"] == [field(org, n) for n in range(FIELDS)]
            and data["next_after"] is None
        )
    elif kind == "history":
        rows = data["items"]
        valid = (
            len(rows) == 128
            and json.loads(data["next_cursor"])
            == [DATES[offset + 31], "ndvi", "sensor-3"]
            and all(
                row["entity_ref"] == "field:" + key
                and row["metric"] == "ndvi"
                and row["source_ref"] == f"sensor-{i % 4}"
                and row["t"] == DATES[offset + i // 4]
                for i, row in enumerate(rows)
            )
        )
    elif kind == "write":
        valid = (
            data["field_id"] == key
            and data["org_id"] == f"org-{org}"
            and data["activity_id"]
        )
    else:
        raise ValueError("unknown operation")
    if not valid:
        raise ValueError("wrong_result")


def measure(port, tokens, cycles):
    ready = Barrier(len(tokens) + 1, timeout=30)

    def worker(i):
        org = i % ORGS
        headers = {
            "Authorization": "Bearer " + tokens[i],
            "Content-Type": "application/json",
        }
        samples = []
        with closing(HTTPConnection("127.0.0.1", port, timeout=8)) as client:
            ready.wait()
            for j in range(cycles * len(MIX)):
                kind = MIX[(i + j) % len(MIX)]
                key = field(org, (j * 7 + i * 17 + j // len(MIX)) % FIELDS)
                offset = (j * 5 + i * 13) % (len(DATES) - 32)
                body = None
                if kind == "spatial":
                    path = "/api/spatial/search?layer=fields&bbox=76,11,78,13&limit=100"
                elif kind == "write":
                    path = f"/api/portal/fields/{key}/activities"
                    body = json.dumps(
                        {
                            "activity_type": "scouting",
                            "occurred_at": "2025-07-01T00:00:00Z",
                            "note": f"visit-{i}-{j}",
                        }
                    )
                else:
                    target = field((org + 1) % ORGS, 0) if kind == "denied" else key
                    path = "/api/time-series/points?" + urlencode(
                        {
                            "entity_ref": "field:" + target,
                            "limit": 128,
                            "start": DATES[offset],
                        }
                    )
                error = ""
                start = time.perf_counter()
                try:
                    client.request(
                        "POST" if body else "GET", path, body=body, headers=headers
                    )
                    response = client.getresponse()
                    raw = response.read()
                    data = json.loads(raw) if response.status == 200 else None
                    validate(kind, org, key, response.status, data, offset)
                except (HTTPException, OSError, ValueError, KeyError, TypeError) as exc:
                    client.close()
                    error = str(exc) if type(exc) is ValueError else type(exc).__name__
                samples.append((kind, (time.perf_counter() - start) * 1000, error))
        return samples

    with ThreadPoolExecutor(len(tokens)) as pool:
        jobs = [pool.submit(worker, i) for i in range(len(tokens))]
        start = time.perf_counter()
        ready.wait()
        samples = [sample for job in jobs for sample in job.result()]
        return summarize(samples, time.perf_counter() - start)


def statistics(values):
    ordered = sorted(values)
    return {
        "requests": len(values),
        **{
            f"p{p}_ms": ordered[math.ceil(len(values) * p / 100) - 1]
            for p in (50, 95, 99)
        },
    }


def summarize(samples, seconds):
    stats = {
        kind: statistics([ms for op, ms, _ in samples if op == kind])
        for kind in sorted({s[0] for s in samples})
    }
    errors = Counter(e for _, _, e in samples if e)
    rate = (len(samples) - sum(errors.values())) / seconds
    passed = (
        not errors
        and rate >= MIN_RATE
        and all(
            row["p95_ms"] <= MAX_P95 and row["p99_ms"] <= MAX_P99
            for row in stats.values()
        )
    )
    return {
        "routes": stats,
        "all": statistics([ms for _, ms, _ in samples]),
        "seconds": seconds,
        "successful_rps": rate,
        "errors": errors,
        "passed": passed,
        "limits": {
            "min_successful_rps": MIN_RATE,
            "max_p95_ms": MAX_P95,
            "max_p99_ms": MAX_P99,
            "max_errors": 0,
        },
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("image", help="Locally built appliance image")
    parser.add_argument("--cycles", type=int, default=512)
    parser.add_argument(
        "--sqlite-image",
        help="Create the v6 source for a hosted run using this legacy appliance",
    )
    args = parser.parse_args()
    if args.cycles < 1:
        parser.error("cycles must be positive")
    endpoint = os.getenv("DOCKER_HOST") or docker(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"
    )
    if not endpoint.startswith("unix:///") or (
        os.getenv("DOCKER_CONTEXT") and os.getenv("DOCKER_HOST")
    ):
        parser.error("select a single local Docker Unix socket")
    info = json.loads(docker("image", "inspect", "--", args.image))[0]
    tokens = [secrets.token_hex(32) for _ in range(CLIENTS)]
    with tempfile.TemporaryDirectory() as folder:
        with appliance(
            info["Id"], Path(folder) / "seed.db", tokens, args.sqlite_image
        ) as (port, app, hosted):
            report = measure(port, tokens, args.cycles)
            if hosted:
                writes, distinct = hosted.execute(
                    "SELECT count(*),count(DISTINCT note) FROM appliance.field_activities"
                ).fetchone()
            else:
                docker("exec", app, "geo_hub", "backup", "/opt/agbot/db/check.db")
                check = Path(folder) / "check.db"
                docker("cp", app + ":/opt/agbot/db/check.db", str(check))
                with closing(sqlite3.connect(check)) as db:
                    writes, distinct = db.execute(
                        "SELECT count(*),count(DISTINCT note) FROM field_activities"
                    ).fetchone()
            report["persisted_writes"] = writes
            report["passed"] &= writes == distinct == CLIENTS * args.cycles
    report.update(
        backend="postgres" if args.sqlite_image else "sqlite",
        image=info["Id"],
        revision=info["Config"]["Labels"]["org.opencontainers.image.revision"],
        architecture=info["Architecture"],
        postgis=IMAGE,
        clients=CLIENTS,
        organizations=ORGS,
        fields=FIELDS * ORGS,
        points=FIELDS * ORGS * POINTS,
        at=datetime.now(timezone.utc).isoformat(),
    )
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["passed"] else 1)
