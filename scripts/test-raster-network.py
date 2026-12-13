"""Run two independent CLI workers against disposable PostGIS and S3-compatible servers."""

import base64
import os
import secrets
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlsplit

import boto3
import numpy as np
import psycopg
import rasterio
from botocore.config import Config
from botocore.exceptions import ConnectionClosedError, EndpointConnectionError
from postgis_rehearsal import ephemeral_database
from psycopg import sql
from rasterio.transform import from_origin

IMAGE = "rustfs/rustfs@sha256:69bd3c4d8d79b74723bfd68c9fbd9085155d4d4b44a5a136d87502f3075cc68c"


def exercise(uri, endpoint, key, secret, tmp):
    password = secrets.token_hex(32)
    with psycopg.connect(uri, autocommit=True) as owner:
        owner.execute(Path("scripts/raster_authority.sql").read_text())
        for name, group in [("loadjob", "raster_loader"), ("runjob", "raster_worker")]:
            owner.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE {}").format(
                    sql.Identifier(name), sql.Literal(password), sql.Identifier(group)
                )
            )
            owner.execute("INSERT INTO raster.principals VALUES (%s,'test')", (name,))
        s3 = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=key,
            aws_secret_access_key=secret,
            region_name="us-east-1",
            config=Config(retries={"max_attempts": 0}),
        )
        for _ in range(40):
            try:
                s3.list_buckets()
                break
            except (EndpointConnectionError, ConnectionClosedError):
                time.sleep(0.5)
        bucket = "raster-check"
        s3.create_bucket(Bucket=bucket)
        s3.put_bucket_versioning(
            Bucket=bucket, VersioningConfiguration={"Status": "Enabled"}
        )
        env = {
            k: os.environ[k]
            for k in ("PATH", "PYTHONPATH", "TMPDIR")
            if k in os.environ
        }
        env.update(
            PGHOST="127.0.0.1",
            PGPORT=str(urlsplit(uri).port),
            PGDATABASE="postgres",
            PGPASSWORD=password,
            AWS_DEFAULT_REGION="us-east-1",
            AWS_ACCESS_KEY_ID=key,
            AWS_SECRET_ACCESS_KEY=secret,
            AWS_ENDPOINT_URL_S3=endpoint,
        )

        def run(mode, *args):
            subprocess.run(
                [sys.executable, "-B", "scripts/raster_authority.py", mode, *args],
                env={**env, "PGUSER": "runjob" if mode == "worker" else "loadjob"},
                timeout=60,
                check=True,
            )

        for i in range(2):
            tif = Path(tmp) / f"input-{i}.tif"
            with rasterio.open(
                tif,
                "w",
                driver="GTiff",
                width=16,
                height=16,
                count=1,
                dtype="float32",
                transform=from_origin(0, 1, 0.01, 0.01),
                crs="EPSG:4326",
            ) as ds:
                ds.write(np.full((16, 16), 0.25 * (i + 1), dtype="float32"), 1)
            run(
                "enqueue",
                bucket,
                tif,
                "field",
                f"ndvi-{i}",
                f"2026-01-0{i + 1}T12:00:00Z",
            )
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(run, "worker", "--once") for _ in range(2)]
            for job in jobs:
                job.result()
        actual = owner.execute(
            "SELECT state, attempts, mean FROM raster.assets ORDER BY product_id"
        ).fetchall()
        if actual != [("ready", 1, 0.25), ("ready", 1, 0.5)]:
            raise RuntimeError("workers failed to publish expected statistics")
        print(
            "Two independent worker processes verified versioned objects and published both rasters once."
        )


def main():
    key, secret = secrets.token_hex(10), secrets.token_hex(24)
    container = subprocess.check_output(
        [
            "docker",
            "run",
            "-d",
            "--publish",
            "127.0.0.1::9000",
            "-e",
            "RUSTFS_ACCESS_KEY",
            "-e",
            "RUSTFS_SECRET_KEY",
            "-e",
            "RUSTFS_SSE_S3_MASTER_KEY",
            "-e",
            "RUSTFS_CONSOLE_ENABLE=false",
            IMAGE,
        ],
        env={
            **os.environ,
            "RUSTFS_SSE_S3_MASTER_KEY": base64.b64encode(
                secrets.token_bytes(32)
            ).decode(),
            "RUSTFS_ACCESS_KEY": key,
            "RUSTFS_SECRET_KEY": secret,
        },
        text=True,
    ).strip()
    try:
        port = (
            subprocess.check_output(
                ["docker", "port", container, "9000/tcp"], text=True
            )
            .strip()
            .split(":")[-1]
        )
        with (
            ephemeral_database(expose=True) as (_, uri),
            tempfile.TemporaryDirectory() as tmp,
        ):
            exercise(uri, f"http://127.0.0.1:{int(port)}", key, secret, tmp)
    finally:
        subprocess.run(
            ["docker", "rm", "-fv", container], check=True, stdout=subprocess.DEVNULL
        )


if __name__ == "__main__":
    main()
