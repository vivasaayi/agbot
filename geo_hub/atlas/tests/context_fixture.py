"""Read-only context API contract against the actual disposable Geo Hub."""

import json
from urllib.request import Request, urlopen
from urllib.error import HTTPError


def seed(db):
    for n in range(3):
        stamp = f"2026-08-{29+n}T10:00:00Z"
        forecast = {
            key: dict(
                value=value,
                unit=unit,
                source="open-meteo",
                valid_time=stamp,
                fetched_at=stamp,
            )
            for key, value, unit in [
                ("temperature_celsius", 27 + n, "deg_c"),
                ("precipitation_mm", n, "mm"),
            ]
        }
        db.execute(
            """INSERT INTO weather_forecasts
        (forecast_id,field_id,field_ref,valid_time,vars_json,source,fetched_at,latitude,longitude,created_at)
        VALUES (?,'plot','field:plot',?,?,'open-meteo',?,0.00005,0.00025,?)""",
            (str(n), stamp, json.dumps(forecast), stamp, stamp),
        )
        for flag in ["valid", "suspect"]:
            db.execute(
                """INSERT INTO water_moisture_readings
            (reading_id,field_id,zone_ref,value,source,captured_at,qa_flag,ingested_at)
            VALUES (?,'plot','west',?,'probe',?,?,?)""",
                (flag + str(n), 21 + n, stamp, flag, stamp),
            )
    db.execute(
        """INSERT INTO fields(field_id,owner,name,boundary_json,created_at)
                  SELECT 'other','another','Other',boundary_json,created_at FROM fields WHERE field_id='plot'"""
    )


def verify(url, token):
    def fetch(field, span, expected):
        path = f"{url}/api/portal/fields/{field}/context?start=2026-08-29&end={span}"
        try:
            response = urlopen(
                Request(path, headers={"Authorization": "Bearer " + token}), timeout=5
            )
        except HTTPError as exc:
            assert exc.code == expected, (exc.code, expected)
            return
        with response:
            assert response.status == expected
            assert "no-store" in response.headers["Cache-Control"]
            return json.load(response)

    rows = fetch("plot", "2026-08-31", 200)["samples"]
    assert len(rows) == 9, rows
    assert sorted(s["value"] for s in rows if s["metric"] == "soil") == [21, 22, 23]
    fetch("other", "2026-08-31", 404)
    fetch("plot", "2028-01-01", 400)


def seed_decline(db, root):
    """A separate field with two new declines and five distinct paired days."""
    from datetime import datetime, timedelta, timezone
    import numpy as np
    import rasterio
    from rasterio.transform import Affine

    db.execute(
        """INSERT INTO fields(field_id,owner,name,boundary_json,created_at)
        SELECT 'scout',owner,'Scout',boundary_json,created_at FROM fields WHERE field_id='plot'"""
    )
    today = datetime.now(timezone.utc).replace(
        hour=10, minute=0, second=0, microsecond=0
    )
    for i, value in enumerate([0.8, 0.8, 0.8, 0.4, 0.3]):
        stamp = (today - timedelta(days=5 - i)).isoformat()
        path = root / f"scout-{i}.tif"
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=30,
            height=10,
            count=1,
            dtype="float32",
            crs="EPSG:4326",
            nodata=-9999,
            transform=Affine(0.00001, 0, 0, 0, -0.00001, 0.0001),
        ) as dst:
            dst.write(np.full((10, 30), value, dtype="float32"), 1)
        key = f"scout-{i}"
        db.execute(
            """INSERT INTO catalog_products(product_id,level,kind,algorithm_id,algorithm_version,
                  parameters_json,parameters_hash,field_id,source_id,scene_id,path,gsd_m_per_px,temporal_start,temporal_end,created_at)
                  VALUES (?,'l2','ndvi','fixture','1','{}',?,'scout','drone-1',?,?,1,?,?,datetime('now'))""",
            (key, key, key, str(path), stamp, stamp),
        )
        db.execute(
            """INSERT INTO water_moisture_readings
            (reading_id,field_id,zone_ref,value,source,captured_at,qa_flag,ingested_at)
            VALUES (?,'scout','center',?,'probe',?,'valid',?)""",
            (key, 50 * value, stamp, stamp),
        )
