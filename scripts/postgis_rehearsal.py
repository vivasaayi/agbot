"""Read a standalone Geo Hub snapshot and rehearse the field and catalog projection, then roll back."""

import argparse
import os
import secrets
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from postgis_projection import refresh

IMAGE = "postgis/postgis@sha256:01a6a70e41e6c4467c8f55f6063555ed72db2d6662cd0d571040d42eadaeb6f6"


@contextmanager
def ephemeral_database(*, expose=False, memory_mib=512):
    """Optional random loopback port for native API tests. Never print the DSN."""
    password = secrets.token_hex(32)
    name = "agbot-postgis-test-" + secrets.token_hex(6)
    # No host mounts or persistent database. The image is
    # pinned because the Docker Hub tag can move between rehearsals.
    subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--platform",
            "linux/amd64",
            *(["--publish", "127.0.0.1::5432"] if expose else ["--network", "none"]),
            "--name",
            name,
            "--tmpfs",
            f"/var/lib/postgresql/data:rw,size={int(memory_mib)}m",
            "-e",
            "POSTGRES_PASSWORD",
            IMAGE,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        env={**os.environ, "POSTGRES_PASSWORD": password},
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
        uri = None
        if expose:
            port = (
                subprocess.check_output(["docker", "port", name, "5432/tcp"], text=True)
                .strip()
                .split(":")[-1]
            )
            uri = f"postgresql://postgres:{password}@127.0.0.1:{int(port)}/postgres"
        yield cmd, uri
    finally:
        subprocess.run(
            ["docker", "rm", "-fv", name], check=True, stdout=subprocess.DEVNULL
        )


def rehearse(path):
    with ephemeral_database() as (cmd, _):
        nfields, _, orgs = refresh(path, cmd, rollback=True)
        return nfields, orgs


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    field_count, org_count = rehearse(parser.parse_args().snapshot)
    print(f"Projection rolled back. Fields {field_count}, organizations {org_count}.")
