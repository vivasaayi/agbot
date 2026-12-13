"""Publish immutable single-band NDVI GeoTIFFs to a tenant-scoped PostGIS catalog."""

import argparse
import base64
import hashlib
import math
import sqlite3
import tempfile
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import boto3
import numpy as np
import psycopg
import rasterio
from rasterio.enums import MaskFlags
from rasterio.warp import transform_bounds


class LostLease(Exception):
    """A replacement worker owns this job, or the lease expired."""


def copy_digest(stream, destination=None, limit=2**32):
    digest = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: stream.read(1024**2), b""):
        size += len(chunk)
        if size > limit:
            raise ValueError("artifact exceeds size limit")
        digest.update(chunk)
        if destination:
            destination.write(chunk)
    return digest, size


def enqueue(
    db, s3, bucket, path, field, product, acquired, source=None, gsd=None, expected=None
):
    if acquired.utcoffset() is None or not product.strip() or not field.strip():
        raise ValueError("require ids and an acquisition timestamp with offset")
    if gsd is not None and (not math.isfinite(gsd) or gsd <= 0):
        raise ValueError("invalid resolution")
    tenant = db.execute(
        "SELECT org_id FROM raster.principals WHERE login=session_user"
    ).fetchone()
    if tenant is None:
        raise ValueError("unmapped tenant")
    org = tenant["org_id"]
    prefix = hashlib.sha256(org.encode()).hexdigest()
    with path.open("rb") as src:
        digest, size = copy_digest(src)
        if expected and expected.lower() != digest.hexdigest():
            raise ValueError("snapshot checksum mismatch")
        if not size:
            raise ValueError("empty raster")
        key = f"ndvi/{prefix}/{digest.hexdigest()}.tif"
        if s3.get_bucket_versioning(Bucket=bucket).get("Status") != "Enabled":
            raise ValueError("versioned bucket required")
        existing = db.execute(
            "SELECT field_id,acquired_at,source_id,gsd_m_per_px,digest,bucket FROM raster.assets WHERE org_id=%s AND product_id=%s",
            (org, product),
        ).fetchone()
        identity = {
            "source_id": source,
            "gsd_m_per_px": gsd,
            "field_id": field,
            "acquired_at": acquired,
            "digest": digest.hexdigest(),
            "bucket": bucket,
        }
        if existing:
            if existing != identity:
                raise ValueError("immutable product conflict")
            return
        src.seek(0)
        result = s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=src,
            ChecksumSHA256=base64.b64encode(digest.digest()).decode(),
            ServerSideEncryption="AES256",
        )
    version = result.get("VersionId")
    if not version or version == "null":
        raise ValueError("missing S3 version")
    db.execute(
        """INSERT INTO raster.assets(org_id,field_id,product_id,acquired_at,source_id,gsd_m_per_px,bucket,object_key,version,digest,bytes)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (
            org,
            field,
            product,
            acquired,
            source,
            gsd,
            bucket,
            key,
            version,
            digest.hexdigest(),
            size,
        ),
    )
    if (
        db.execute(
            "SELECT field_id,acquired_at,source_id,gsd_m_per_px,digest,bucket FROM raster.assets WHERE org_id=%s AND product_id=%s",
            (org, product),
        ).fetchone()
        != identity
    ):
        raise ValueError("concurrent immutable product conflict")


def migrate(db, s3, bucket, snapshot, root, apply):
    """Migrate one tenant from a sealed snapshot. Replay resumes after partial failures."""
    if (
        not snapshot.is_file()
        or not root.is_dir()
        or any(
            Path(str(snapshot) + suffix).exists()
            for suffix in ("-journal", "-wal", "-shm")
        )
    ):
        raise ValueError("use a standalone snapshot and existing imagery root")
    org = db.execute(
        "SELECT org_id FROM raster.principals WHERE login=session_user"
    ).fetchone()
    if not org:
        raise ValueError("unmapped tenant")
    root = root.resolve()
    count = 0
    with closing(
        sqlite3.connect(snapshot.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as src:
        for product, field, raw, t, source, gsd, checksum in src.execute(
            """
            SELECT p.product_id,p.field_id,p.path,p.temporal_start,p.source_id,p.gsd_m_per_px,p.checksum_sha256
            FROM catalog_products p JOIN fields f ON p.field_id=f.field_id
            WHERE f.owner=? AND p.kind='ndvi' AND p.level='l2' AND p.status IN ('registered','published')
            ORDER BY p.product_id""",
            (org["org_id"],),
        ):
            path = root / (raw or "")
            if (
                not path.is_file()
                or path.is_symlink()
                or not path.resolve().is_relative_to(root)
            ):
                raise ValueError("missing or out-of-root raster")
            acquired = datetime.fromisoformat((t or "").replace("Z", "+00:00"))
            if acquired.utcoffset() is None:
                raise ValueError("timestamp needs offset")
            if apply:
                enqueue(
                    db,
                    s3,
                    bucket,
                    path,
                    field,
                    product,
                    acquired,
                    source,
                    gsd,
                    checksum,
                )
            else:
                with path.open("rb") as file:
                    digest, size = copy_digest(file)
                if not size or (checksum and checksum.lower() != digest.hexdigest()):
                    raise ValueError("snapshot checksum mismatch")
                inspect_ndvi(path)
            count += 1
    return count


def claim(db):
    with db.transaction():
        db.execute("""UPDATE raster.assets SET state='dead',failure='lease_exhausted',token=NULL,expires=NULL
            WHERE state='running' AND expires<=now() AND attempts>=3""")
        return db.execute(
            """WITH candidate AS (
            SELECT org_id,product_id FROM raster.assets WHERE attempts<3 AND
            ((state='queued' AND available<=now()) OR (state='running' AND expires<=now()))
            ORDER BY created_at,product_id LIMIT 1 FOR UPDATE SKIP LOCKED)
            UPDATE raster.assets a SET state='running', attempts=attempts+1, token=%s,
            expires=now()+interval '15 minutes' FROM candidate c
            WHERE a.org_id=c.org_id AND a.product_id=c.product_id RETURNING a.*""",
            (uuid4(),),
        ).fetchone()


def inspect_ndvi(path):
    total = 0.0
    count = 0
    with (
        rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_PAM_ENABLED="NO"),
        rasterio.open(path, driver="GTiff") as ds,
    ):
        if (
            ds.count != 1
            or not ds.crs
            or ds.scales != (1.0,)
            or ds.offsets != (0.0,)
            or ds.width * ds.height > 500_000_000
        ):
            raise ValueError("expected georeferenced unscaled single-band index")
        # The native sampler understands numeric nodata but not a separate mask band.
        if set(ds.mask_flag_enums[0]) - {MaskFlags.all_valid, MaskFlags.nodata}:
            raise ValueError(
                "convert the raster mask to numeric nodata before publication"
            )
        if max(h * w for h, w in ds.block_shapes) > 4194304 or ds.dtypes[0].startswith(
            "complex"
        ):
            raise ValueError("unsupported block or sample type")
        epsg = ds.crs.to_epsg()
        t = ds.transform
        if not (
            epsg == 4326 or epsg in range(32601, 32661) or epsg in range(32701, 32761)
        ) or not (t.a > 0 and t.e < 0 and t.b == t.d == 0):
            raise ValueError("require a north-up WGS84 or WGS84/UTM grid")
        bounds = transform_bounds(ds.crs, "EPSG:4326", *ds.bounds)
        w, s, e, n = bounds
        if not (-180 <= w < e <= 180 and -90 <= s < n <= 90 and e - w < 180):
            raise ValueError("invalid or wrapping extent")
        for _, window in ds.block_windows(1):
            values = ds.read(1, window=window, masked=True).compressed()
            if (
                not np.isfinite(values).all()
                or (values < -1).any()
                or (values > 1).any()
            ):
                raise ValueError("invalid NDVI")
            total += values.sum(dtype="float64").item()
            count += values.size
        if not count or not math.isfinite(total):
            raise ValueError("no valid pixels")
        return bounds, total / count, count / (ds.width * ds.height)


FENCE = """ WHERE org_id=%s AND product_id=%s AND token=%s AND state='running' AND expires>clock_timestamp()"""


def process(db, s3, job):
    fence = (job["org_id"], job["product_id"], job["token"])
    try:
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "asset.tif"
            response = s3.get_object(
                Bucket=job["bucket"], Key=job["object_key"], VersionId=job["version"]
            )
            with closing(response["Body"]) as body, path.open("xb") as dst:
                digest, size = copy_digest(body, dst, job["bytes"])
            if (
                response.get("VersionId") != job["version"]
                or digest.hexdigest() != job["digest"]
                or size != job["bytes"]
            ):
                raise ValueError("object checksum mismatch")
            bounds, mean, fraction = inspect_ndvi(path)
    except Exception as exc:
        invalid = isinstance(exc, (ValueError, rasterio.errors.RasterioIOError))
        db.execute(
            """UPDATE raster.assets SET state=CASE WHEN %s OR attempts>=3 THEN 'dead' ELSE 'queued' END,
            failure=%s,available=now()+interval '1 minute',token=NULL,expires=NULL"""
            + FENCE,
            (invalid, "invalid_raster" if invalid else "storage_error", *fence),
        )
        raise
    if (
        db.execute(
            """UPDATE raster.assets SET state='ready',token=NULL,expires=NULL,failure=NULL,
        footprint=ST_MakeEnvelope(%s,%s,%s,%s,4326),mean=%s,valid_fraction=%s"""
            + FENCE,
            (*bounds, mean, fraction, *fence),
        ).rowcount
        != 1
    ):
        raise LostLease()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="mode", required=True)
    add = sub.add_parser("enqueue")
    add.add_argument("--source")
    add.add_argument("--gsd", type=float)
    add.add_argument("bucket")
    add.add_argument("file", type=Path)
    add.add_argument("field")
    add.add_argument("product")
    add.add_argument(
        "acquired", type=lambda v: datetime.fromisoformat(v.replace("Z", "+00:00"))
    )
    migration = sub.add_parser("migrate")
    migration.add_argument("bucket")
    migration.add_argument("snapshot", type=Path)
    migration.add_argument("root", type=Path)
    migration.add_argument("--apply", action="store_true")
    sub.add_parser("worker").add_argument("--once", action="store_true")
    args = parser.parse_args()
    s3 = None if args.mode == "migrate" and not args.apply else boto3.client("s3")
    with psycopg.connect(autocommit=True, row_factory=psycopg.rows.dict_row) as db:
        if args.mode == "migrate":
            print(
                "NDVI products processed",
                migrate(db, s3, args.bucket, args.snapshot, args.root, args.apply),
            )
            return
        if args.mode == "enqueue":
            return enqueue(
                db,
                s3,
                args.bucket,
                args.file,
                args.field,
                args.product,
                args.acquired,
                args.source,
                args.gsd,
            )
        while True:
            job = claim(db)
            if job:
                try:
                    process(db, s3, job)
                except Exception as exc:
                    if args.once:
                        raise
                    print("Job failed:", type(exc).__name__, flush=True)
            if args.once:
                return
            if not job:
                time.sleep(5)


if __name__ == "__main__":
    main()
