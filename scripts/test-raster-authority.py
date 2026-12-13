"""Isolated PostGIS, separate logins, actual GeoTIFFs and an in-process S3 boundary."""

import runpy
import secrets
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import boto3
import numpy as np
import psycopg
import raster_authority as ra
import rasterio
from moto import mock_aws
from postgis_rehearsal import ephemeral_database
from psycopg import sql
from rasterio.transform import from_origin


@mock_aws
class Authority(unittest.TestCase):
    def test_worker_rejects_an_internal_mask_that_native_sampling_would_ignore(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "masked.tif"
            with (
                rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True),
                rasterio.open(
                    path,
                    "w",
                    driver="GTiff",
                    width=2,
                    height=2,
                    count=1,
                    dtype="float32",
                    transform=from_origin(0, 1, 0.5, 0.5),
                    crs="EPSG:4326",
                ) as ds,
            ):
                ds.write(np.full((2, 2), 0.5, dtype="float32"), 1)
                ds.write_mask(np.array([[255, 0], [255, 255]], dtype="uint8"))
            with self.assertRaisesRegex(ValueError, "mask"):
                ra.inspect_ndvi(path)

    def test_publication(self):
        with (
            ephemeral_database(expose=True) as (_, uri),
            tempfile.TemporaryDirectory() as tmp,
            psycopg.connect(uri, autocommit=True) as admin,
        ):
            admin.execute(Path("scripts/raster_authority.sql").read_text())
            password = secrets.token_hex(30)
            for role, group in [
                ("loader", "raster_loader"),
                ("worker", "raster_worker"),
                ("api", "agbot_reader"),
                ("edge", "raster_edge"),
                ("west_edge", "raster_edge"),
            ]:
                admin.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE {}").format(
                        sql.Identifier(role),
                        sql.Literal(password),
                        sql.Identifier(group),
                    )
                )
            admin.execute(
                "INSERT INTO raster.principals VALUES ('loader','east'),('worker','east'),('edge','east'),('west_edge','west')"
            )
            s3 = boto3.client("s3", region_name="us-east-1")
            bucket = "test-raster"
            s3.create_bucket(Bucket=bucket)
            path = Path(tmp) / "test.tif"
            with rasterio.open(
                path,
                "w",
                driver="GTiff",
                width=2,
                height=2,
                count=1,
                dtype="float32",
                transform=from_origin(0, 1, 0.5, 0.5),
                nodata=-9999,
                crs="EPSG:4326",
            ) as ds:
                ds.write(np.array([[0.1, 0.3], [0.5, -9999]], dtype="float32"), 1)
            stamp = datetime.now(timezone.utc)

            def connect(user):
                return psycopg.connect(
                    uri,
                    user=user,
                    password=password,
                    autocommit=True,
                    row_factory=psycopg.rows.dict_row,
                )

            with (
                connect("loader") as loader,
                connect("worker") as worker,
                connect("worker") as other,
                connect("edge") as reader,
                connect("west_edge") as west,
            ):
                args = (loader, s3, bucket, path, "field-1", "scene", stamp)
                with self.assertRaises(ValueError):
                    ra.enqueue(*args, source="hls-v2", gsd=30.0)
                s3.put_bucket_versioning(
                    Bucket=bucket, VersioningConfiguration={"Status": "Enabled"}
                )
                ra.enqueue(*args, source="hls-v2", gsd=30.0)
                ra.enqueue(*args, source="hls-v2", gsd=30.0)
                with self.assertRaises(ValueError):
                    ra.enqueue(*args[:-1], datetime(2020, 1, 1, tzinfo=timezone.utc))
                abandoned = ra.claim(worker)
                self.assertIsNone(ra.claim(other))
                admin.execute(
                    "UPDATE raster.assets SET expires=now()-interval '1 second'"
                )
                replacement = ra.claim(other)
                self.assertNotEqual(abandoned["token"], replacement["token"])
                s3.put_object(Bucket=bucket, Key=replacement["object_key"], Body=b"bad")
                with self.assertRaises(ra.LostLease):
                    ra.process(worker, s3, abandoned)
                ra.process(other, s3, replacement)
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    loader.execute("UPDATE raster.assets SET state='ready'")
                row = admin.execute(
                    "SELECT attempts,mean,valid_fraction,ST_Area(footprint) FROM raster.assets WHERE state='ready'"
                ).fetchone()
                self.assertEqual(row[0], 2)
                self.assertAlmostEqual(row[1], 0.3)
                self.assertEqual(row[2:], (0.75, 1.0))
                admin.execute("SET ROLE agbot_reader; SET agbot.org='west'")
                self.assertEqual(
                    admin.execute("SELECT count(*) FROM raster.assets").fetchone()[0], 0
                )
                admin.execute("SET agbot.org='east'")
                self.assertEqual(
                    admin.execute("SELECT count(*) FROM raster.assets").fetchone()[0], 1
                )
                admin.execute("RESET ROLE")
                ra.enqueue(loader, s3, bucket, path, "field-1", "broken", stamp)
                admin.execute(
                    "UPDATE raster.assets SET digest=repeat('0',64) WHERE product_id='broken'"
                )
                with self.assertRaises(ValueError):
                    ra.process(worker, s3, ra.claim(worker))
                self.assertEqual(
                    admin.execute(
                        "SELECT state FROM raster.assets WHERE product_id='broken'"
                    ).fetchone()[0],
                    "dead",
                )
                self.assertIsNone(ra.claim(worker))
                root = Path(tmp)
                (root / "reader").write_text(
                    f"postgresql://api:{password}@127.0.0.1:{urlsplit(uri).port}/postgres"
                )
                run_phase = runpy.run_path("scripts/test-spatial-api.py")["run_phase"]
                run_phase(root, "seed")
                import raster_edge

                edge = root / "initial.db"
                cache = root / "data"
                cache.mkdir(mode=0o700)
                with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                    reader.execute("UPDATE raster.assets SET state='dead'")
                self.assertEqual(
                    reader.execute(
                        "SELECT count(*) AS n FROM raster.assets"
                    ).fetchone()["n"],
                    1,
                )
                with self.assertRaisesRegex(ValueError, "no published"):
                    raster_edge.pull(
                        west,
                        s3,
                        "scene",
                        edge,
                        cache,
                        Path("target/debug/geo_hub").resolve(),
                    )
                self.assertEqual(list(cache.iterdir()), [])
                for _ in range(2):
                    raster_edge.pull(
                        reader,
                        s3,
                        "scene",
                        edge,
                        cache,
                        Path("target/debug/geo_hub").resolve(),
                    )
                run_phase(root, "authority")
                # A worker cannot change a completed measurement.
                self.assertEqual(
                    worker.execute(
                        "UPDATE raster.assets SET mean=0 WHERE state='ready'"
                    ).rowcount,
                    0,
                )
                for key in ["a", "b"]:
                    ra.enqueue(loader, s3, bucket, path, "field-2", key, stamp)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    jobs = list(pool.map(ra.claim, [worker, other]))
                self.assertEqual({job["product_id"] for job in jobs}, {"a", "b"})
                for job in jobs:
                    ra.process(worker, s3, job)
                # Rehearse migration from a standalone edge snapshot without copying
                # accounts, unowned assets, or out-of-root paths.
                snap = root / "snapshot.db"
                with sqlite3.connect(edge) as origin, sqlite3.connect(snap) as copy:
                    origin.backup(copy)
                    copy.execute("PRAGMA journal_mode=DELETE")
                    copy.execute(
                        "UPDATE catalog_products SET product_id='migrated' WHERE product_id='scene'"
                    )
                    copy.execute(
                        "UPDATE catalog_products SET status='failed_qa' WHERE product_id='p'"
                    )
                self.assertEqual(ra.migrate(loader, s3, bucket, snap, cache, False), 1)
                self.assertIsNone(ra.claim(worker))
                self.assertEqual(ra.migrate(loader, s3, bucket, snap, cache, True), 1)
                self.assertEqual(ra.claim(worker)["product_id"], "migrated")
                with self.assertRaises(ValueError):
                    ra.migrate(loader, s3, bucket, snap, root / "empty", True)
                next(cache.glob("*.tif")).write_bytes(b"tampered")
                with self.assertRaisesRegex(ValueError, "cached raster"):
                    raster_edge.pull(
                        reader,
                        s3,
                        "scene",
                        edge,
                        cache,
                        Path("target/debug/geo_hub").resolve(),
                    )


if __name__ == "__main__":
    unittest.main()
