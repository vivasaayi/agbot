"""Advance only the projection for the configured source, then load owned NDVI."""

import sqlite3
import tempfile
import time
from contextlib import closing
from pathlib import Path

from postgis_projection import refresh, sync

COMMAND = ["psql", "-XqAt", "-w", "-v", "ON_ERROR_STOP=1"]
SOURCE = Path("/opt/agbot/db/geo_hub.db")


def publish():
    import boto3
    import psycopg
    from raster_authority import migrate

    with tempfile.TemporaryDirectory() as folder:
        target = Path(folder) / "closed.db"
        with closing(sqlite3.connect(SOURCE.as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("VACUUM INTO ?", (str(target),))
        with psycopg.connect(autocommit=True, row_factory=psycopg.rows.dict_row) as db:
            return migrate(
                db,
                boto3.client("s3"),
                "agbot-ndvi",
                target,
                Path("/opt/agbot/data"),
                True,
            )


def publish_hosted():
    from datetime import datetime
    import boto3
    import psycopg
    from raster_authority import enqueue

    root = Path("/opt/agbot/data")
    s3 = boto3.client("s3")
    with psycopg.connect(autocommit=True, row_factory=psycopg.rows.dict_row) as db:
        pending = db.execute(
            "SELECT * FROM hosted.pending_ndvi ORDER BY product_id LIMIT 100"
        ).fetchall()
        for row in pending:
            path = (root / row["path"]).resolve(strict=True)
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("invalid ingest path")
            enqueue(
                db,
                s3,
                "agbot-ndvi",
                path,
                row["field_id"],
                row["product_id"],
                datetime.fromisoformat(row["temporal_start"].replace("Z", "+00:00")),
                row["source_id"],
                row["gsd_m_per_px"],
                row["checksum_sha256"],
            )
        return len(pending)


def main(mode):
    if mode == "initialize":
        return refresh(Path("/snapshot.db"), COMMAND, initialize_empty=True)
    if mode not in ("project", "publish", "hosted"):
        raise ValueError("unknown mode")
    while True:
        try:
            result = (
                sync(SOURCE, COMMAND)
                if mode == "project"
                else (publish_hosted() if mode == "hosted" else publish())
            )
            print(mode, result, flush=True)
            Path("/tmp/success").touch()
        except Exception as exc:
            print(mode, type(exc).__name__, flush=True)
        time.sleep(60 if mode == "project" else 600)


if __name__ == "__main__":
    import sys

    main(sys.argv[1])
