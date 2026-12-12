"""Read a standalone Geo Hub snapshot and rehearse a field projection, then roll back."""

import argparse
import base64
import json
import os
import secrets
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path

IMAGE = "postgis/postgis@sha256:01a6a70e41e6c4467c8f55f6063555ed72db2d6662cd0d571040d42eadaeb6f6"


def fields(path):
    if not path.is_file() or any(
        Path(str(path) + suffix).exists() for suffix in ("-wal", "-journal")
    ):
        raise ValueError("use a standalone SQLite snapshot")
    rows = []
    with closing(
        sqlite3.connect(path.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
    ) as db:
        for key, org, raw in db.execute(
            "SELECT field_id,owner,boundary_json FROM fields ORDER BY field_id"
        ):
            if not org or org.strip() in ("", "unassigned") or not key:
                raise ValueError("missing field identity or owner")
            shape = json.loads(raw)
            if shape.get("type") == "Polygon":
                if shape.get("crs", "EPSG:4326") != "EPSG:4326":
                    raise ValueError("unsupported GeoJSON CRS")
                rings = shape["coordinates"]
            elif "type" not in shape and shape.get("crs") == "EPSG:4326":
                ring = [[p["longitude"], p["latitude"]] for p in shape["coordinates"]]
                if ring and ring[0] != ring[-1]:
                    ring.append(ring[0])
                rings = [ring]
            else:
                raise ValueError("expected a WGS84 polygon")
            if not rings:
                raise ValueError("empty geometry")
            for ring in rings:
                if len(ring) < 4 or ring[0] != ring[-1]:
                    raise ValueError("open or incomplete polygon")
                for x, y in ring:
                    if not -180 <= x <= 180 or not -90 <= y <= 90:
                        raise ValueError("coordinate out of range")
            rows.append(
                {
                    "id": key,
                    "org": org,
                    "boundary": {"type": "Polygon", "coordinates": rings},
                }
            )
    if not rows:
        raise ValueError("snapshot contains no fields")
    return rows


def rehearse(path):
    rows = fields(path)
    name = "agbot-postgis-test-" + secrets.token_hex(6)
    # No ports, network, host mounts or persistent database. The image is
    # pinned because the Docker Hub tag can move between rehearsals.
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--platform",
            "linux/amd64",
            "--network",
            "none",
            "--name",
            name,
            "--tmpfs",
            "/var/lib/postgresql/data:rw,size=512m",
            "-e",
            "POSTGRES_PASSWORD",
            IMAGE,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        env={**os.environ, "POSTGRES_PASSWORD": secrets.token_hex(32)},
    )
    try:
        cmd = [
            "docker",
            "exec",
            "-i",
            name,
            "psql",
            "-XqAt",
            "-U",
            "postgres",
            "-d",
            "postgres",
            "-v",
            "ON_ERROR_STOP=1",
        ]
        for _ in range(120):
            # Wait until the final server replaces the init-only socket server.
            probe = subprocess.run(
                [
                    "docker",
                    "exec",
                    name,
                    "pg_isready",
                    "-h",
                    "127.0.0.1",
                    "-U",
                    "postgres",
                ],
                capture_output=True,
                check=False,
            )
            if probe.returncode == 0:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("PostGIS did not start")
        sql = Path(__file__).with_name("postgis_rehearsal.sql").read_text()
        # Encode as data only, never interpolate a field ID into SQL.
        data = "".join(
            base64.b64encode(json.dumps(row, allow_nan=False).encode()).decode() + "\n"
            for row in rows
        )
        result = subprocess.run(
            cmd,
            input=sql.replace("-- INPUT_ROWS", data.rstrip()),
            text=True,
            capture_output=True,
            check=False,
            timeout=180,
        )
        if result.returncode:
            # Database errors may echo farm coordinates. Keep them out of CI logs.
            raise RuntimeError("PostGIS rejected the field projection or parity checks")
        counts = (len(rows), len({row["org"] for row in rows}))
        if result.stdout.strip() != f"{counts[0]}|{counts[1]}":
            raise RuntimeError("projection count mismatch")
        return counts
    finally:
        subprocess.run(
            ["docker", "rm", "-fv", name], check=True, stdout=subprocess.DEVNULL
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    field_count, org_count = rehearse(parser.parse_args().snapshot)
    print(f"Projection rolled back. Fields {field_count}, organizations {org_count}.")
