"""Dump the raster authority, restore to disposable PostGIS and verify pinned objects."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from gis_recovery import sha256
from postgis_rehearsal import ephemeral_database
from raster_authority import copy_digest


def verify_objects(db, s3):
    result = {"bytes": 0, "assets": 0}
    query = """SELECT json_build_array(bucket,object_key,version,digest,bytes)
        FROM raster.assets ORDER BY org_id,product_id"""
    with subprocess.Popen(
        [*db, "-c", query], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        try:
            for line in proc.stdout:
                bucket, key, version, expected, size = json.loads(line)
                response = s3.get_object(Bucket=bucket, Key=key, VersionId=version)
                with closing(response["Body"]) as body:
                    digest, actual = copy_digest(body, limit=size)
                if (
                    response.get("VersionId") != version
                    or actual != size
                    or digest.hexdigest() != expected
                ):
                    raise ValueError("pinned object verification failed")
                result["bytes"] += actual
                result["assets"] += 1
        finally:
            proc.stdout.close()
        if proc.wait() != 0:
            raise ValueError("inventory query failed")
    return result


def drill(archive, digest, s3):
    if archive.is_symlink() or sha256(archive) != digest:
        raise ValueError("archive digest mismatch")
    # The destination is always a newly created, network-isolated tmpfs database.
    with ephemeral_database() as (db, _):

        def query(statement):
            return subprocess.check_output(
                [*db, "-c", statement], stderr=subprocess.DEVNULL, text=True
            ).strip()

        query("""CREATE EXTENSION IF NOT EXISTS postgis;
            CREATE ROLE agbot_reader NOLOGIN;
            CREATE ROLE raster_loader NOLOGIN;
            CREATE ROLE raster_worker NOLOGIN;
            CREATE ROLE raster_edge NOLOGIN;""")
        with archive.open("rb") as src:
            subprocess.run(
                [
                    *db[:4],
                    "pg_restore",
                    "--exit-on-error",
                    "--single-transaction",
                    "--no-owner",
                    "-U",
                    "postgres",
                    "-d",
                    "postgres",
                ],
                stdin=src,
                check=True,
                stderr=subprocess.DEVNULL,
            )
        if (
            query("""SELECT count(*) FROM pg_class WHERE relnamespace='raster'::regnamespace
            AND relname IN ('assets','principals') AND relrowsecurity""")
            != "2"
        ):
            raise ValueError("row security missing")
        principals = int(query("SELECT count(*) FROM raster.principals"))
        count = int(query("SELECT count(*) FROM raster.assets"))
        if (
            query("""SET ROLE agbot_reader; SET agbot.org='';
            SELECT count(*) FROM raster.assets""")
            != "0"
        ):
            raise ValueError("unscoped reader reached data")
        result = verify_objects(db, s3)
        if result["assets"] != count:
            raise ValueError("incomplete restored inventory")
    return {
        **result,
        "principals": principals,
        "sha256": digest,
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }


def backup(archive, s3, command=("pg_dump", "--no-password")):
    if archive.exists() or archive.is_symlink():
        raise FileExistsError(archive)
    with tempfile.TemporaryDirectory(dir=archive.parent) as work:
        path = Path(work) / "raster.dump"
        with path.open("xb") as out:
            subprocess.run(
                [*command, "--schema=raster", "--format=custom"],
                stdout=out,
                stderr=subprocess.DEVNULL,
                check=True,
            )
            out.flush()
            os.fsync(out.fileno())
        report = drill(path, sha256(path), s3)
        os.link(path, archive)
    return report


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(required=True)
    create = cmds.add_parser("backup")
    create.add_argument("archive", type=Path)
    check = cmds.add_parser("drill")
    check.add_argument("archive", type=Path)
    check.add_argument("digest")
    args = parser.parse_args()
    try:
        s3 = boto3.client("s3")
        if hasattr(args, "digest"):
            report = drill(args.archive, args.digest, s3)
        else:
            if not os.environ.get("PGSERVICE"):
                raise ValueError("source service required")
            report = backup(args.archive, s3)
        print(json.dumps(report, sort_keys=True))
    except (
        BotoCoreError,
        ClientError,
        OSError,
        ValueError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as exc:
        print("Raster recovery failed:", type(exc).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
