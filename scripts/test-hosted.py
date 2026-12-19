"""Exercise PostgreSQL-only Geo Hub with a disposable migrated database."""

import json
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


def check_context(db, base, access):
    field, org = db.execute("SELECT field_id, owner FROM appliance.fields").fetchone()
    stamp = "2026-01-05T10:00:00Z"
    # Keep same-field device IDs distinct across owners. Moved devices
    # must not expose historical samples recorded with another field.
    for device, owner, origin in [
        ("west", org, field),
        ("foreign", "unrelated", field),
        ("moved", org, "previous"),
    ]:
        db.execute(
            """INSERT INTO appliance.soil_iot_devices
        (device_id,org_id,field_id,sensor_type,latitude,longitude,crs,calibration_profile_ref,status,created_at,updated_at)
        VALUES (%s,%s,%s,'soil_moisture',42.03,-93.68,'EPSG:4326','test','active',%s,%s)""",
            (device, owner, field, stamp, stamp),
        )
        metadata = dict(
            field_id=origin,
            device_id=device,
            geolocation_status="located",
            excluded_from_geospatial_products=False,
            qa_flags=[],
        )
        db.execute(
            """INSERT INTO appliance.time_series_points
        (entity_ref,metric,t,value_kind,scalar_value,source_ref,created_at,metadata_json)
        VALUES (%s,'soil_moisture_percent',%s,'scalar',23.5,%s,%s,%s)""",
            (
                "device:" + device,
                stamp,
                "soil-iot:" + device,
                stamp,
                json.dumps(metadata),
            ),
        )
    login = urllib.request.Request(
        base + "/api/portal/login",
        json.dumps({"access_code": access}).encode(),
        {"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(login, timeout=10) as response:
        auth = {"Authorization": "Bearer " + json.load(response)["token"]}
    try:
        path = (
            "/api/portal/fields/" + field + "/context?start=2026-01-01&end=2026-01-31"
        )
        with urllib.request.urlopen(
            urllib.request.Request(base + path, headers=auth), timeout=10
        ) as response:
            body = json.load(response)
        assert not body["truncated"]
        assert [(s["source"], s["value"]) for s in body["samples"]] == [
            ("Device west", 23.5)
        ]
        print("PostgreSQL device context and isolation passed")
    finally:
        urllib.request.urlopen(
            urllib.request.Request(base + "/api/portal/logout", b"{}", auth), timeout=10
        ).close()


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
                check_context(db, base, browser["AGBOT_TEST_ACCESS_CODE"])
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
