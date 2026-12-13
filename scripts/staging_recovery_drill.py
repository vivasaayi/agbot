"""Validate a decrypted AGBot backup against disposable PostGIS and RustFS."""

import json
import os
import secrets
import subprocess
import tarfile
import time
from contextlib import contextmanager
from pathlib import Path

import boto3
from botocore.config import Config
from botocore.exceptions import ConnectionClosedError, EndpointConnectionError
from gis_recovery import sha256, tree, validate, validate_artifacts
from postgis_rehearsal import ephemeral_database
from raster_recovery import verify_objects

IMAGE = "rustfs/rustfs@sha256:69bd3c4d8d79b74723bfd68c9fbd9085155d4d4b44a5a136d87502f3075cc68c"
APP = "agbot-vps-staging"
GIS = "agbot-gis-staging"
CREDENTIALS = ("RUSTFS_ACCESS_KEY", "RUSTFS_SECRET_KEY", "RUSTFS_SSE_S3_MASTER_KEY")


def unpack(source, dest, roots):
    """Extract regular files only. Never trust remote paths, ownership or modes."""
    import shutil

    with tarfile.open(source, "r|gz") as archive:
        for item in archive:
            path = Path(item.name)
            if not path.parts or path.parts[0] not in roots or ".." in path.parts:
                raise ValueError("invalid archive root")
            target = dest / path
            if item.isdir():
                target.mkdir(mode=0o700, parents=True, exist_ok=True)
            elif item.isfile():
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with archive.extractfile(item) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
            else:
                raise ValueError("unexpected archive member")


@contextmanager
def object_server(credentials, archive=None):
    """Use fresh ephemeral storage and only a random loopback port."""
    name = "agbot-drill-" + secrets.token_hex(10)
    cmd = [
        "docker",
        "run",
        "--name",
        name,
        "--publish",
        "127.0.0.1::9000",
        "--tmpfs",
        "/data:rw,uid=10001,gid=10001,size=2g",
        "--cap-drop",
        "ALL",
        "--security-opt=no-new-privileges",
        "-e",
        "RUSTFS_CONSOLE_ENABLE=false",
        *[arg for key in CREDENTIALS for arg in ("-e", key)],
        "--entrypoint",
        "/bin/sh",
        "-i",
        IMAGE,
        "-ec",
        ("tar -xzf - -C /data && " if archive else "")
        + "exec /etc/rustfs/entrypoint.sh rustfs",
    ]
    with (
        (archive or Path(os.devnull)).open("rb") as source,
        subprocess.Popen(
            cmd,
            stdin=source,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env={**os.environ, **{k: credentials[k] for k in CREDENTIALS}},
        ) as proc,
    ):
        try:
            for _ in range(240):
                if proc.poll() is not None:
                    raise RuntimeError("RustFS exited during recovery")
                result = subprocess.run(
                    ["docker", "port", name, "9000/tcp"],
                    check=False,
                    text=True,
                    capture_output=True,
                )
                if not result.returncode and result.stdout.startswith("127.0.0.1:"):
                    s3 = boto3.client(
                        "s3",
                        endpoint_url="http://" + result.stdout.strip(),
                        aws_access_key_id=credentials["RUSTFS_ACCESS_KEY"],
                        aws_secret_access_key=credentials["RUSTFS_SECRET_KEY"],
                        region_name="us-east-1",
                        config=Config(retries={"max_attempts": 0}, proxies={}),
                    )
                    try:
                        s3.list_buckets()
                        break
                    except (EndpointConnectionError, ConnectionClosedError):
                        pass
                time.sleep(0.5)
            else:
                raise RuntimeError("RustFS unavailable")
            yield s3, name
        finally:
            subprocess.run(
                ["docker", "rm", "-fv", name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=proc.poll() is None,
            )


def drill(work):
    artifacts = {
        "/opt/agbot/" + path.relative_to(work).as_posix(): sha256(path)
        for path in tree(work / "data")
    }
    hosted = (work / "writer").is_file()
    if hosted:
        if (work / "writer").read_bytes() != b"postgres":
            raise ValueError("unexpected backup engine")
    else:
        external = validate(work / "geo_hub.db", artifacts, landsat_references=True)
    if "POSTGRES_PASSWORD=" not in (work / APP / "environment.env").read_text():
        raise ValueError("missing appliance configuration")
    envfiles = list((work / GIS).rglob("objects.env"))
    if len(envfiles) != 1:
        raise ValueError("expected one RustFS configuration")
    credentials = dict(
        line.split("=", 1)
        for line in envfiles[0].read_text().splitlines()
        if "=" in line
    )
    with ephemeral_database() as (cmd, _):

        def query(statement):
            return subprocess.check_output(
                [*cmd, "-c", statement], stderr=subprocess.DEVNULL, text=True
            ).strip()

        query("CREATE DATABASE recovered TEMPLATE template0")
        cmd[cmd.index("-d") + 1] = "recovered"
        # Restore policy and ACL references, never enable logins in the drill.
        for role in (
            "gis_load",
            "gis_worker",
            "gis_reader",
            "gis_writer",
            "gis_sync",
            "raster_loader",
            "raster_worker",
            "raster_edge",
            "agbot_reader",
        ):
            query(f"CREATE ROLE {role} NOLOGIN")
        with (work / "postgres.dump").open("rb") as src:
            subprocess.run(
                [
                    *cmd[:4],
                    "pg_restore",
                    "--exit-on-error",
                    "--single-transaction",
                    "--no-owner",
                    "-U",
                    "postgres",
                    "-d",
                    "recovered",
                ],
                stdin=src,
                check=True,
                stderr=subprocess.DEVNULL,
            )
        tables = int(
            query("SELECT count(*) FROM pg_tables WHERE schemaname='appliance'")
        )
        if tables and not query(
            "SELECT obj_description('appliance'::regnamespace,'pg_namespace')"
        ).startswith("agbot-v6:"):
            raise ValueError("missing migration stamp")
        if hosted:
            if (
                tables != 127
                or query("SELECT to_regclass('hosted.fields') IS NOT NULL") != "t"
            ):
                raise ValueError("incomplete hosted database")
            rows = query(
                "SELECT json_build_array(path,parameters_json,checksum_sha256,kind) FROM appliance.catalog_products"
            )
            external = validate_artifacts(
                (json.loads(line) for line in rows.splitlines()), artifacts
            )
            if (
                query(
                    "SET ROLE agbot_reader; SET agbot.org=''; SELECT count(*) FROM hosted.fields"
                )
                != "0"
            ):
                raise ValueError("unscoped farm access")
        count = int(query("SELECT count(*) FROM raster.assets"))
        if (
            query(
                """SELECT count(*) FROM pg_class WHERE relnamespace='raster'::regnamespace
            AND relname IN ('assets','principals') AND relrowsecurity"""
            )
            != "2"
        ):
            raise ValueError("tenant policies absent")
        if (
            query(
                "SET ROLE agbot_reader; SET agbot.org=''; SELECT count(*) FROM raster.assets"
            )
            != "0"
        ):
            raise ValueError("tenant scope failure")
        with object_server(credentials, work / "objects.tar.gz") as (s3, _):
            report = verify_objects(cmd, s3)
            if report["assets"] != count or not s3.list_buckets()["Buckets"]:
                raise ValueError("incomplete object inventory")
    return {
        **report,
        "provider_references": external,
        "artifacts": len(artifacts),
        "appliance_tables": tables,
    }
