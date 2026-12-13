"""Exercise the Rust spatial endpoint with an ephemeral, restricted PostGIS login."""

import os
import secrets
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

from postgis_projection import refresh, sync
from postgis_rehearsal import ephemeral_database


def run_phase(root, phase):
    subprocess.run(
        [
            "cargo",
            "test",
            "--locked",
            "-p",
            "geo_hub",
            "--test",
            "management_zones",
            "projected_ids_require_current_ownership",
            "--",
            "--ignored",
        ],
        check=True,
        env={
            **os.environ,
            "AGBOT_TEST_PG_DIR": str(root),
            "AGBOT_TEST_PG_PHASE": phase,
        },
    )


def exercise(root, cmd, uri):
    refresh(root / "initial.db", cmd)
    password = secrets.token_hex(32)
    subprocess.run(
        cmd,
        input=f"CREATE ROLE hub_test LOGIN PASSWORD '{password}' IN ROLE agbot_reader;",
        text=True,
        capture_output=True,
        check=True,
    )
    file = root / "reader"
    file.write_text(
        f"postgresql://hub_test:{password}@127.0.0.1:{urlsplit(uri).port}/postgres"
    )
    run_phase(root, "mutate")
    if not sync(root / "changed.db", cmd):
        raise RuntimeError(
            "expected a changed snapshot after geometry and catalog edits"
        )
    run_phase(root, "refresh")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        run_phase(root, "seed")
        with ephemeral_database(expose=True) as (cmd, uri):
            exercise(root, cmd, uri)
