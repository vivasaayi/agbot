"""Exercise PostgreSQL-only Geo Hub with a disposable migrated database."""

import os
import subprocess
import secrets
import tempfile
import time
import socket
import urllib.request
from pathlib import Path
import psycopg
from postgis_rehearsal import ephemeral_database
from appliance_migration import migrate
from hosted_cutover import cutover


def main():
    binary = Path(os.environ["AGBOT_HOSTED_BINARY"]).resolve(strict=True)
    with tempfile.TemporaryDirectory() as folder, ephemeral_database(expose=True) as (
        _,
        uri,
    ):
        root = Path(folder)
        image = os.environ["AGBOT_TEST_IMAGE"]
        snapshot = root / "snapshot.db"
        with snapshot.open("wb") as out:
            subprocess.run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--entrypoint",
                    "sh",
                    image,
                    "-ec",
                    "geo_hub migrate >/dev/null 2>&1; geo_hub backup /tmp/base.db >/dev/null 2>&1; cat /tmp/base.db",
                ],
                stdout=out,
                check=True,
            )
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        secret = secrets.token_hex(24)
        with psycopg.connect(uri, autocommit=True) as db:
            migrate(snapshot, db, apply=True)
            db.execute(Path("scripts/raster_authority.sql").read_text())
            db.execute("CREATE ROLE gis_sync NOLOGIN")
            for apply in (False, True):
                cutover(db, snapshot, snapshot, secret, apply)
            reader_secret = secrets.token_hex(24)
            db.execute(
                f"CREATE ROLE reader LOGIN PASSWORD '{reader_secret}' IN ROLE agbot_reader"
            )
            reader = root / "reader.url"
            reader.write_text(
                f"postgresql://reader:{reader_secret}@" + uri.split("@")[1]
            )
            url = root / "writer.url"
            url.write_text(f"postgresql://gis_writer:{secret}@" + uri.split("@")[1])
            env = dict(
                os.environ,
                AGBOT_APPLIANCE_URL_FILE=str(url),
                GEO_HUB__STORAGE__POSTGIS_URL_FILE=str(reader),
                GEO_HUB__DATABASE_URL="postgres://private",
                GEO_HUB__BIND_ADDRESS=f"127.0.0.1:{port}",
                GEO_HUB__WORKSPACE_WEB_ROOT=str(Path("geo_hub/web").resolve()),
                GEO_HUB__DATA_ROOT=str(root / "data"),
                GEO_HUB__PIPELINE__ENABLED="false",
                GEO_HUB__BOOTSTRAP__SEED_DEMO="false",
                GEO_HUB__SECURITY__REQUIRE_SESSION="true",
                GEO_HUB__BOOTSTRAP__ACCESS_CODE=secrets.token_hex(24),
                GEO_HUB__SECURITY__RATE_LIMIT_PER_MIN="0",
            )
            base = f"http://127.0.0.1:{port}"
            app = subprocess.Popen([binary], env=env, cwd=root)
            try:
                for _ in range(80):
                    if app.poll() is not None:
                        raise RuntimeError("startup failed")
                    try:
                        with urllib.request.urlopen(base + "/health", timeout=2):
                            break
                    except OSError:
                        time.sleep(0.25)
                else:
                    raise RuntimeError("readiness timeout")
                browser = dict(
                    os.environ,
                    AGBOT_TEST_DISPOSABLE="1",
                    AGBOT_TEST_ACCESS_CODE=env["GEO_HUB__BOOTSTRAP__ACCESS_CODE"],
                    AGBOT_TEST_URL=base,
                )
                subprocess.run(
                    ["node", "scripts/test-farmer-browser.cjs"],
                    env=browser,
                    check=True,
                    timeout=90,
                )
                subprocess.run(
                    [
                        os.sys.executable,
                        "-B",
                        "scripts/check-gis-stack.py",
                        str(port),
                        "0",
                    ],
                    env=browser,
                    check=True,
                )
                for table in (
                    "fields",
                    "farms",
                    "satellite_subscriptions",
                    "pipeline_jobs",
                ):
                    if (
                        db.execute(
                            "SELECT COUNT(*) FROM appliance." + table
                        ).fetchone()[0]
                        < 1
                    ):
                        raise RuntimeError("write missing: " + table)
            finally:
                app.terminate()
                app.wait(timeout=15)


if __name__ == "__main__":
    main()
