"""Exercise the real worker pool against an isolated queue, including an abrupt exit."""

import json
import sqlite3
import time
from contextlib import closing


def seed(db):
    db.executescript("""
        CREATE TABLE observed_claims(job_id TEXT, lanes INTEGER, fields INTEGER);
        CREATE TRIGGER observe_workers AFTER UPDATE OF status ON pipeline_jobs
        WHEN NEW.status='running' BEGIN
            INSERT INTO observed_claims SELECT NEW.job_id,count(*),count(DISTINCT field_id)
              FROM pipeline_jobs WHERE status='running';
        END;
        CREATE TRIGGER fail_run BEFORE INSERT ON application_runs
        WHEN NEW.field_id='fault' BEGIN
            SELECT RAISE(ABORT,'test run write failure');
        END;
    """)
    for field in ["north", "east", "west", "fault"]:
        db.execute(
            """INSERT INTO fields(field_id,owner,name,boundary_json,created_at)
            VALUES(?,?,?,'{}',datetime('now'))""",
            (field, field, field),
        )
        db.execute(
            """INSERT INTO catalog_products(product_id,level,kind,algorithm_id,algorithm_version,
            parameters_json,parameters_hash,field_id,crs,bbox_min_x,bbox_min_y,bbox_max_x,bbox_max_y,created_at)
            VALUES(?,'l2','ndvi','worker-fixture','1','{}',?,?,'EPSG:4326',0,0,0.01,0.01,datetime('now'))""",
            (field, field, field),
        )
        db.execute(
            """WITH RECURSIVE seq(i) AS (VALUES(0) UNION ALL SELECT i+1 FROM seq WHERE i<19999)
            INSERT INTO time_series_points(entity_ref,metric,t,value_kind,scalar_value,source_ref,created_at)
            SELECT ?, 'sat.ndvi.mean',strftime('%Y-%m-%dT%H:%M:%SZ','2025-01-01','+'||i||' minutes'),
              'scalar',0.65,?,datetime('now') FROM seq""",
            ("field:" + field, "product:" + field),
        )
    db.commit()


def enqueue(db, job, field, attempts=3):
    payload = json.dumps(
        {"field_id": field, "app_id": "crop_health", "date": "2025-12-31"}
    )
    db.execute(
        """INSERT INTO pipeline_jobs(job_id,job_key,kind,field_id,payload_json,max_attempts,
        run_after,created_at,updated_at)
        VALUES(?,?,'app_run',?,?,?,'2025-01-01','2025-01-01','2025-01-01')""",
        (job, job, field, payload, attempts),
    )


def states(db):
    return {
        job: (status, n)
        for job, status, n in db.execute(
            "SELECT job_id,status,attempts FROM pipeline_jobs"
        )
    }


def wait_for(db, process, condition):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("worker exited unexpectedly")
        result = states(db)
        if condition(result):
            return result
        time.sleep(0.002)
    raise TimeoutError(f"unexpected queue {states(db)}")


def verify_recovery(root, env, server):
    env = {**env, "GEO_HUB__PIPELINE__POLL_INTERVAL_MS": "25"}
    with closing(sqlite3.connect(root / "hub.db", timeout=5)) as db:
        seed(db)
        with server(root, env) as (_, child):
            enqueue(db, "1", "north")
            enqueue(db, "2", "north")
            enqueue(db, "3", "east")
            enqueue(db, "4", "west", 1)
            db.commit()
            wait_for(
                db,
                child,
                lambda jobs: sum(state == "running" for state, _ in jobs.values()) == 3,
            )
            # Freeze status changes while recording the actual crash boundary.
            # Either north job can be running, depending on worker scheduling.
            db.execute("BEGIN IMMEDIATE")
            try:
                before = states(db)
                child.kill()
                child.wait(timeout=10)
            finally:
                db.rollback()
        crashed = states(db)
        if (
            crashed != before
            or crashed["4"] != ("running", 1)
            or crashed["3"] != ("running", 1)
            or (crashed["1"], crashed["2"])
            not in [(("running", 1), ("queued", 0)), (("succeeded", 1), ("running", 1))]
        ):
            raise RuntimeError(f"crash missed in-flight jobs {crashed}")
        with server(root, env) as (_, child):
            recovered = wait_for(
                db,
                child,
                lambda jobs: all(s in ("dead", "succeeded") for s, _ in jobs.values()),
            )
            expected = {
                job: ("succeeded", 2 if state == "running" else 1)
                for job, (state, _) in crashed.items()
            }
            expected["4"] = ("dead", 1)
            if recovered != expected:
                raise RuntimeError(f"unexpected orphan recovery {recovered}")
            if db.execute(
                "SELECT max(lanes),sum(lanes<>fields) FROM observed_claims"
            ).fetchone() != (3, 0):
                raise RuntimeError("worker count or field exclusivity violated")
            runs = db.execute("""SELECT r.field_id,r.input_product_ids_json,p.inputs_json
              FROM application_runs r JOIN application_findings f ON r.run_id=f.run_id
              JOIN provenance_lineage_records p ON p.artifact_id=f.finding_id
              WHERE r.status='completed' ORDER BY r.field_id""").fetchall()
            if [r[0] for r in runs] != ["east", "north"] or any(
                json.loads(inputs) != [f] or json.loads(lineage) != [f]
                for f, inputs, lineage in runs
            ):
                raise RuntimeError(f"unexpected recovered runs and lineage: {runs}")
            print(
                "Three concurrent lanes, same-field exclusion, crash retries and exhausted-job isolation passed"
            )
            enqueue(db, "5", "fault", 1)
            db.commit()
            wait_for(db, child, lambda jobs: jobs["5"] == ("dead", 1))
            err = db.execute(
                "SELECT last_error FROM pipeline_jobs WHERE job_id='5'"
            ).fetchone()[0]
            if "test run write failure" not in err:
                raise RuntimeError(
                    "expected application write failure was not exercised"
                )
            for table in (
                "application_runs",
                "application_findings",
                "provenance_lineage_records",
            ):
                if db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] != 2:
                    raise RuntimeError(
                        f"failed application left partial rows in {table}"
                    )
            print("Rejected application write left no partial findings or lineage")
