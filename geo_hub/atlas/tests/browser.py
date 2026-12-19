"""Run Atlas interactions against the same disposable data as sensor validation."""

import hashlib
import context_fixture
import os
import runpy
import secrets
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

scripts = Path("scripts").resolve()
sys.path.insert(0, str(scripts))
server = runpy.run_path(str(scripts / "test-gis-services.py"))["server"]
simulate = runpy.run_path(str(scripts / "test-sensor-validation.py"))[
    "simulated_responses"
]

with tempfile.TemporaryDirectory() as folder:
    root = Path(folder)
    simulate(root)
    token = secrets.token_hex(32)
    with closing(sqlite3.connect(root / "fixture.db")) as db:
        db.execute(
            "UPDATE portal_sessions SET token_hash=? WHERE session_id='session'",
            (hashlib.sha256(token.encode()).hexdigest(),),
        )
        db.execute(
            """UPDATE fields SET boundary_json='{"type":"Polygon","coordinates":[[[0,0],[0.0003,0],[0.0003,0.0001],[0,0.0001],[0,0]]]}' WHERE field_id='plot'"""
        )
        context_fixture.seed(db)
        context_fixture.seed_decline(db, root)
        db.commit()
    env = {
        "RUST_LOG": "geo_hub=info",
        "RUNTIME_MODE": "SIMULATION",
        "GEO_HUB__RUNTIME_MODE": "simulation",
        "GEO_HUB__DATABASE_URL": f"sqlite://{root}/fixture.db?mode=rwc",
        "GEO_HUB__DATA_ROOT": folder,
        "GEO_HUB__SECURITY__REQUIRE_SESSION": "true",
        "GEO_HUB__BIND_ADDRESS": "127.0.0.1:0",
        "GEO_HUB__BOOTSTRAP__ENABLED": "false",
        "GEO_HUB__BOOTSTRAP__ACCESS_CODE": secrets.token_hex(24),
        "GEO_HUB__PIPELINE__ENABLED": "false",
        "GEO_HUB__WORKSPACE_WEB_ROOT": str(Path("geo_hub/web").resolve()),
    }
    with server(root, env) as (url, _):
        context_fixture.verify(url, token)
        subprocess.run(
            ["node", Path(__file__).with_name("browser.cjs")],
            env={**os.environ, "ATLAS_SESSION": token, "ATLAS_URL": url},
            check=True,
            timeout=120,
        )
    assert token not in (root / "server.log").read_text()
