"""Populate one authorized Geo Hub edge cache from an immutable PostGIS publication."""

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import tempfile
from contextlib import closing
from datetime import timezone
from pathlib import Path

import boto3
import psycopg
import rasterio
from raster_authority import copy_digest


def fetch(s3, row, cache):
    target = cache / (row["digest"] + ".tif")
    if not target.exists():
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            candidate = Path(tmp) / "data.tif"
            response = s3.get_object(
                Bucket=row["bucket"], Key=row["object_key"], VersionId=row["version"]
            )
            with closing(response["Body"]) as src, candidate.open("xb") as dst:
                digest, size = copy_digest(src, dst, row["bytes"])
                dst.flush()
                os.fsync(dst.fileno())
            if response.get("VersionId") != row["version"] or (
                size,
                digest.hexdigest(),
            ) != (row["bytes"], row["digest"]):
                raise ValueError("object failed verification")
            try:
                os.link(candidate, target)
            except FileExistsError:
                pass
    if target.is_symlink() or not target.is_file():
        raise ValueError("unsafe cache entry")
    with target.open("rb") as src:
        digest, size = copy_digest(src, limit=row["bytes"])
        if (size, digest.hexdigest()) != (row["bytes"], row["digest"]):
            raise ValueError("cached raster failed verification")
    return target


def pull(db, s3, product, edge, cache, binary):
    if (
        not cache.is_dir()
        or cache.is_symlink()
        or cache.stat().st_uid != os.geteuid()
        or cache.stat().st_mode & 0o077
    ):
        raise ValueError("expected a private cache")
    if not edge.is_file() or edge.is_symlink():
        raise ValueError("existing edge database required")
    row = db.execute(
        """SELECT *,ST_XMin(footprint) AS w,ST_YMin(footprint) AS s,
        ST_XMax(footprint) AS e,ST_YMax(footprint) AS n FROM raster.assets
        WHERE state='ready' AND product_id=%s""",
        (product,),
    ).fetchone()
    if not row:
        raise ValueError("no published raster")
    field = row["field_id"]
    acquired = (
        row["acquired_at"].astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    )
    with closing(
        sqlite3.connect(edge.resolve().as_uri() + "?mode=rw", uri=True)
    ) as local:

        def boundary():
            result = local.execute(
                "SELECT boundary_json FROM fields WHERE field_id=? AND owner=?",
                (field, row["org_id"]),
            ).fetchone()
            if not result or not result[0]:
                raise ValueError("no authorized field")
            return result[0]

        original = boundary()
        path = fetch(s3, row, cache.resolve())
        # Online tiles use windows. The shared zonal reducer currently reads a full band.
        with rasterio.open(path, driver="GTiff") as ds:
            if ds.width * ds.height > 25000000:
                raise ValueError("clip raster to field before edge indexing")
        result = json.loads(
            subprocess.check_output(
                [binary, "catalog", "zonal", path, row["source_id"] or "unknown"],
                input=original,
                text=True,
                timeout=180,
            )
        )
        stats = result["metrics"]
        if len(stats) != 5 or "sat.ndvi.mean" not in stats:
            raise ValueError("invalid zonal statistics")
        params = json.dumps(
            {
                "source": row["source_id"],
                "gsd": row["gsd_m_per_px"],
                "product": product,
                "sha256": row["digest"],
                "boundary": hashlib.sha256(original.encode()).hexdigest(),
            },
            sort_keys=True,
        )
        key = hashlib.sha256(params.encode()).hexdigest()
        with local:
            local.execute("BEGIN IMMEDIATE")
            if boundary() != original:
                raise ValueError("field changed during indexing")
            existing = local.execute(
                "SELECT parameters_hash,path,field_id,temporal_start,status FROM catalog_products WHERE product_id=?",
                (product,),
            ).fetchone()
            if existing and existing != (key, str(path), field, acquired, "published"):
                raise ValueError("conflicting local product")
            if not existing:
                local.execute(
                    """INSERT INTO catalog_products(product_id,level,kind,algorithm_id,algorithm_version,parameters_json,
                    parameters_hash,path,format,checksum_sha256,crs,bbox_min_x,bbox_min_y,bbox_max_x,bbox_max_y,
                    temporal_start,field_id,source_id,gsd_m_per_px,status,created_at)
                    VALUES (?,'l2','ndvi','postgis-edge','1',?,?,?,'geotiff',?,'EPSG:4326',?,?,?,?,?,?,?,?,'published',datetime('now'))""",
                    (
                        product,
                        params,
                        key,
                        str(path),
                        row["digest"],
                        row["w"],
                        row["s"],
                        row["e"],
                        row["n"],
                        acquired,
                        field,
                        row["source_id"],
                        row["gsd_m_per_px"],
                    ),
                )
            for metric, value in stats.items():
                local.execute(
                    """INSERT INTO time_series_points(entity_ref,metric,t,value_kind,scalar_value,source_ref,created_at,metadata_json)
                    VALUES(?,?,?,'scalar',?,?,datetime('now'),?)
                    ON CONFLICT(entity_ref,metric,t,source_ref) DO UPDATE SET scalar_value=excluded.scalar_value""",
                    (
                        "field:" + field,
                        metric,
                        acquired,
                        value,
                        "product:" + product,
                        json.dumps({"source": result["source"], "level": "l2"}),
                    ),
                )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("product")
    parser.add_argument("database", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    with psycopg.connect(autocommit=True, row_factory=psycopg.rows.dict_row) as db:
        pull(
            db,
            boto3.client("s3"),
            args.product,
            args.database,
            args.cache,
            args.binary.resolve(),
        )
