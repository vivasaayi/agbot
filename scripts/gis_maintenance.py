"""Offline paired backups, isolated restore drills and read-only VPS staging checks."""

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from gis_recovery import recover, snapshot

PRODUCT = Path(__file__).resolve().parents[1] / "deploy/product.json"


class CheckFailed(ValueError):
    """A safe, operator-facing diagnostic."""


def private(path):
    if (
        path.is_symlink()
        or path.stat().st_uid != os.geteuid()
        or path.stat().st_mode & 0o077
    ):
        raise CheckFailed("expected a private, owned path")


def separate(outputs, sources):
    for path in outputs:
        private(path)
        if not path.is_dir():
            raise CheckFailed("expected private directories")
    paths = [p.resolve() for p in outputs + sources]
    for i, left in enumerate(paths[: len(outputs)]):
        for right in paths[i + 1 :]:
            if left == right or left in right.parents or right in left.parents:
                raise CheckFailed("use separate storage locations")


def counts(db):
    return {
        table: db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for table in ("fields", "catalog_products", "time_series_points")
    }


def drill(bundle, record, scratch):
    start = time.monotonic()
    if bundle.is_symlink():
        raise CheckFailed("unexpected bundle link")
    with tempfile.TemporaryDirectory(dir=scratch) as work:
        restored = Path(work) / "restore"
        recover(bundle, record["sha256"], restored)
        url = (restored / "hub.db").resolve().as_uri() + "?mode=ro&immutable=1"
        with closing(sqlite3.connect(url, uri=True)) as db:
            if (
                db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or counts(db) != record["counts"]
            ):
                raise CheckFailed("restore comparison failed")
    return {
        **record,
        "drilled_at": datetime.now(timezone.utc).isoformat(),
        "restore_seconds": round(time.monotonic() - start, 3),
    }


def backup(args):
    separate([args.vault, args.records, args.scratch], [args.database, *args.roots])
    if args.database.is_symlink() or not args.database.is_file():
        raise CheckFailed("expected an offline database")
    name = uuid.uuid4().hex
    # Publish only after the isolated restore. The SQLite lock excludes
    # overlapping writers during copy, but cannot protect artifact storage.
    with tempfile.TemporaryDirectory(dir=args.vault) as work:
        stage = Path(work) / "candidate"
        url = args.database.resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(url, uri=True, timeout=0)) as db:
            db.execute("BEGIN IMMEDIATE")
            point = datetime.now(timezone.utc).isoformat()
            inventory = counts(db)
            digest = snapshot(args.database, args.roots, stage)
        report = drill(
            stage,
            {
                "version": 1,
                "bundle": name,
                "sha256": digest,
                "counts": inventory,
                "snapshot_at": point,
            },
            args.scratch,
        )
        bundle = args.vault / name
        if bundle.exists() or bundle.is_symlink():
            raise CheckFailed("unexpected backup name collision")
        stage.rename(bundle)
    # An incomplete receipt cannot authorize recovery. Never overwrite an
    # existing receipt, even if the vault was previously moved off site.
    with (args.records / (name + ".json")).open("x") as file:
        json.dump(report, file, sort_keys=True)
        file.flush()
        os.fsync(file.fileno())
    return report


def repeat(args):
    private(args.receipt)
    separate([args.vault, args.scratch, args.receipt.parent], [])
    record = json.loads(args.receipt.read_bytes())
    if record["version"] != 1 or not re.fullmatch("[0-9a-f]{32}", record["bundle"]):
        raise CheckFailed("invalid receipt")
    return drill(args.vault / record["bundle"], record, args.scratch)


def staging_report(container, artifact, image, revision, platform):
    product = json.loads(PRODUCT.read_text())
    project = product["staging_project"]
    if project in (
        product["integration_project"],
        product.get("production_project", "agbot-production"),
    ):
        raise CheckFailed("staging project collision")
    labels = container["Config"]["Labels"]
    if (
        labels.get("com.docker.compose.project") != project
        or labels.get("com.docker.compose.service") != product["app_service"]
    ):
        raise CheckFailed("wrong project or service")
    if (
        not re.fullmatch("sha256:[0-9a-f]{64}", image)
        or not re.fullmatch("[0-9a-f]{40}", revision)
        or container["Image"] != image
        or artifact["Id"] != image
        or artifact["Config"]["Labels"].get("org.opencontainers.image.revision")
        != revision
        or artifact["Os"] + "/" + artifact["Architecture"] != platform
    ):
        raise CheckFailed("immutable build identity mismatch")
    state = container["State"]
    if not state.get("Running") or state.get("Health", {}).get("Status") != "healthy":
        raise CheckFailed("unhealthy staging container")
    expected = {
        str(product["app_port"])
        + "/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(product["staging_port"])}]
    }
    if container["NetworkSettings"].get("Ports") != expected:
        raise CheckFailed("unexpected published ports")
    env = dict(item.split("=", 1) for item in container["Config"]["Env"])
    hosted = artifact["Config"]["Labels"].get("com.aruviatlas.gis.features") == "hosted"
    expected_mounts = {("volume", "/opt/agbot/data", project + "_artifacts", True)}
    if not hosted:
        expected_mounts.add(("volume", "/opt/agbot/db", project + "_database", True))
        if "AGBOT_APPLIANCE_URL_FILE" in env:
            raise CheckFailed("unexpected writer")
    elif (
        env.get("AGBOT_APPLIANCE_URL_FILE") != "/writer.url"
        or env.get("GEO_HUB__DATABASE_URL") != "postgres://private"
    ):
        raise CheckFailed("missing hosted writer")
    if hosted or "GEO_HUB__STORAGE__POSTGIS_URL_FILE" in env:
        if env.get("GEO_HUB__STORAGE__POSTGIS_URL_FILE") != "/reader.url":
            raise CheckFailed("unexpected reader")
        expected_mounts.add(("volume", "/run/gis", "agbot-gis-staging_socket", False))
        root = "/home/dockerapps/.local/share/work-environments/agbot-gis-staging"
        for url in (["/reader.url", "/writer.url"] if hosted else ["/reader.url"]):
            expected_mounts.add(("bind", url, root + url, False))
    mounts = container["Mounts"]
    actual = {
        (
            m["Type"],
            m["Destination"],
            m.get("Name") if m["Type"] == "volume" else m.get("Source"),
            m["RW"],
        )
        for m in mounts
    }
    if len(mounts) != len(expected_mounts) or actual != expected_mounts:
        raise CheckFailed("unexpected storage")
    if (
        env.get("GEO_HUB__SECURITY__REQUIRE_SESSION") != "true"
        or env.get("GEO_HUB__BOOTSTRAP__SEED_DEMO") != "false"
    ):
        raise CheckFailed("unsafe session or demo configuration")
    return {
        "project": project,
        "source_revision": revision,
        "image_id": image,
        "platform": platform,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


def inspect_staging(args):
    product = json.loads(PRODUCT.read_text())

    def docker(*argv):
        return subprocess.check_output(
            ["docker", *argv], text=True, stderr=subprocess.DEVNULL, timeout=30
        )

    ids = docker(
        "ps",
        "-aq",
        "--filter",
        "label=com.docker.compose.project=" + product["staging_project"],
        "--filter",
        "label=com.docker.compose.service=" + product["app_service"],
    ).split()
    if len(ids) != 1:
        raise CheckFailed("expected one staging app")
    info = json.loads(docker("container", "inspect", ids[0]))[0]
    artifact = json.loads(docker("image", "inspect", info["Image"]))[0]
    return staging_report(info, artifact, args.image_id, args.revision, args.platform)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(required=True)
    create = cmds.add_parser("backup")
    for key in ("database", "vault", "records", "scratch"):
        create.add_argument(key, type=Path)
    create.add_argument("roots", type=Path, nargs="+")
    create.add_argument(
        "--offline",
        action="store_true",
        required=True,
        help="confirm all writers stopped",
    )
    create.set_defaults(run=backup)
    verify = cmds.add_parser("drill")
    for key in ("vault", "receipt", "scratch"):
        verify.add_argument(key, type=Path)
    verify.set_defaults(run=repeat)
    check = cmds.add_parser("staging")
    for key in ("image_id", "revision", "platform"):
        check.add_argument(key)
    check.set_defaults(run=inspect_staging)
    args = parser.parse_args()
    try:
        print(json.dumps(args.run(args), sort_keys=True))
    except CheckFailed as error:
        print("GIS maintenance failed:", error, file=sys.stderr)
        return 1
    except (
        OSError,
        ValueError,
        sqlite3.Error,
        KeyError,
        AttributeError,
        TypeError,
        IndexError,
        subprocess.SubprocessError,
    ) as error:
        # Never echo credentials, paths, database errors or Docker inspect data.
        print("GIS maintenance failed:", type(error).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
