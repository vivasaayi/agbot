"""Synthetic calibrated GeoTIFF and independent-control contract tests."""

import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path

import numpy as np
import rasterio
from rasterio.transform import Affine
from sensor_validation import validate

DATE = "2026-09-01T10:00:00Z"
POINTS = [[(i + 0.5) * 0.0001, 0.00005] for i in range(3)]


def simulated_responses(root):
    """Read genuine HTTP evidence from an isolated, fixture-backed Hub."""
    binary = Path(os.environ.get("AGBOT_HUB_BINARY", "target/debug/geo_hub")).resolve(
        strict=True
    )
    db = root / "fixture.db"
    env = {
        "RUST_LOG": "geo_hub=info",
        "RUNTIME_MODE": "SIMULATION",
        "GEO_HUB__RUNTIME_MODE": "simulation",
        "GEO_HUB__DATABASE_URL": f"sqlite://{db}?mode=rwc",
        "GEO_HUB__DATA_ROOT": str(root),
        "GEO_HUB__SECURITY__REQUIRE_SESSION": "true",
        "GEO_HUB__BIND_ADDRESS": "127.0.0.1:0",
        "GEO_HUB__BOOTSTRAP__ENABLED": "false",
        "GEO_HUB__PIPELINE__ENABLED": "false",
    }
    subprocess.run(
        [binary, "migrate"],
        env=env,
        cwd=root,
        capture_output=True,
        check=True,
        timeout=20,
    )
    token = secrets.token_hex(32)
    boundary = {
        "type": "Polygon",
        "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
    }
    with closing(sqlite3.connect(db)) as con:
        con.execute("""INSERT INTO marketplace_accounts(account_id,org_id,party_type,role_refs_json,status,created_at,updated_at)
          VALUES ('field-test','team','farmer','[]','active',datetime('now'),datetime('now'))""")
        con.execute(
            """INSERT INTO portal_sessions(session_id,token_hash,account_id,org_id,created_at,expires_at,last_seen_at)
          VALUES('session',?,'field-test','team',datetime('now'),strftime('%Y-%m-%dT%H:%M:%SZ','now','+1 day'),datetime('now'))""",
            (hashlib.sha256(token.encode()).hexdigest(),),
        )
        con.execute(
            "INSERT INTO fields(field_id,owner,name,boundary_json,created_at) VALUES('plot','team','Plot',?,datetime('now'))",
            (json.dumps(boundary),),
        )
        for source, delta, scene in [
            ("drone-1", 0.0, "flight-2"),
            ("hls-1", 0.005, "sat"),
        ]:
            path = root / f"{source}.tif"
            with rasterio.open(
                path,
                "w",
                driver="GTiff",
                width=3,
                height=1,
                count=1,
                dtype="float32",
                crs="EPSG:4326",
                nodata=-9999,
                transform=Affine(0.0001, 0, 0, 0, -0.0001, 0.0001),
            ) as dst:
                dst.write(np.array([[0.5, 0.4, 1 / 3]], dtype="float32") + delta, 1)
            for date in [DATE, "2026-08-31T10:00:00Z", "2026-08-30T10:00:00Z"]:
                key = source + "-" + date
                con.execute(
                    """INSERT INTO catalog_products(product_id,level,kind,algorithm_id,algorithm_version,
                  parameters_json,parameters_hash,field_id,source_id,scene_id,path,gsd_m_per_px,temporal_start,temporal_end,created_at)
                  VALUES (?,'l2','ndvi','fixture','1','{}',?,'plot',?,?,?,10,?,?,datetime('now'))""",
                    (key, key, source, scene, str(path), date, date),
                )
        con.commit()
    log = root / "hub.log"
    with (
        log.open("w") as stream,
        subprocess.Popen(
            [binary], env=env, cwd=root, stdout=stream, stderr=stream
        ) as child,
    ):
        try:
            for _ in range(200):
                match = re.search(
                    r"geo_hub listening.*?127\.0\.0\.1:(\d+)", log.read_text()
                )
                if match:
                    break
                if child.poll() is not None:
                    raise RuntimeError("server exited")
                time.sleep(0.1)
            else:
                raise TimeoutError("server startup timed out")
            pages = []
            for lon, lat in POINTS:
                with closing(
                    HTTPConnection("127.0.0.1", int(match[1]), timeout=10)
                ) as client:
                    client.request(
                        "GET",
                        f"/api/portal/fields/plot/observations?kind=ndvi&longitude={lon}&latitude={lat}",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    response = client.getresponse()
                    if response.status != 200:
                        raise RuntimeError(f"hub returned {response.status}")
                    pages.append(json.loads(response.read()))
            if token in log.read_text():
                raise RuntimeError("session appeared in logs")
            return pages
        finally:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()


class Validation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.pages = simulated_responses(Path(tmp))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.manifest = self.root / "run.json"
        self.case = {
            "version": 1,
            "evidence": "fixture",
            "field_id": "plot",
            "source_id": "drone-1",
            "scene_id": "flight-2",
            "acquired_at": DATE,
            "calibration": self.write(
                "calibration.json",
                {
                    "sensor_id": "camera-1",
                    "panel_id": "panel-12",
                    "scene_id": "flight-2",
                    "red": {"gain": 0.001, "offset": -0.1},
                    "nir": {"gain": 0.001, "offset": 0.1},
                },
            ),
            "red": self.band("red", [300, 400, 500]),
            "nir": self.band("nir", [500, 600, 700]),
            "limits": {
                "min_pairs": 3,
                "max_skew_seconds": 600,
                "max_drone_mae": 0.02,
                "max_fused_mae": 0.01,
            },
            "responses": {},
        }
        self.control = {
            "instrument_id": "meter-2",
            "calibration_id": "ref-1",
            "field_id": "plot",
            "held_out": True,
            "measurements": [],
        }
        for i, ndvi in enumerate([0.5, 0.4, 1 / 3]):
            key = f"sample-{i}"
            point = POINTS[i]
            self.control["measurements"].append(
                {"id": key, "point": point, "measured_at": DATE, "ndvi": ndvi}
            )
            self.case["responses"][key] = self.write(f"{key}.json", self.pages[i])

    def file_ref(self, name):
        data = (self.root / name).read_bytes()
        return {
            "file_path": name,
            "checksum_sha256": hashlib.sha256(data).hexdigest(),
            "size_bytes": len(data),
        }

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value))
        return self.file_ref(name)

    def band(self, name, samples, origin=0):
        path = self.root / f"{name}.tif"
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=3,
            height=1,
            count=1,
            dtype="uint16",
            crs="EPSG:4326",
            nodata=0,
            transform=Affine(0.0001, 0, origin, 0, -0.0001, 0.0001),
        ) as dst:
            dst.write(np.array([samples], dtype="uint16"), 1)
        return self.file_ref(path.name)

    def run_case(self, fixture=True):
        self.case["references"] = self.write("references.json", self.control)
        self.manifest.write_text(json.dumps(self.case))
        return validate(self.manifest, allow_fixture=fixture)

    def test_real_calculation_on_fixture_never_claims_physical_validation(self):
        result = self.run_case()
        self.assertEqual(result["pairs"], 3)
        self.assertAlmostEqual(result["drone"]["mae"], 0)
        self.assertAlmostEqual(result["fused"]["rmse"], 0.005)
        self.assertAlmostEqual(result["fused"]["bias"], 0.005)
        self.assertTrue(result["within_limits"])
        self.assertFalse(result["physical"])
        with self.assertRaisesRegex(ValueError, "fixture"):
            self.run_case(fixture=False)

    def test_cli_exit_codes(self):
        command = [
            sys.executable,
            "-B",
            str(Path(__file__).with_name("sensor_validation.py")),
            str(self.manifest),
        ]
        self.run_case()
        for flags, expected in [
            ([], 2),
            (["--allow-fixture"], 0),
            (["--allow-fixture"], 1),
        ]:
            if expected == 1:
                self.control["measurements"][0]["ndvi"] = 0.9
                self.run_case()
            res = subprocess.run(
                command + flags, capture_output=True, text=True, check=False, timeout=20
            )
            self.assertEqual(res.returncode, expected, res.stderr)
            if flags:
                report = json.loads(res.stdout)
                self.assertFalse(report["physical"])
                self.assertEqual(report["within_limits"], expected == 0)
            else:
                self.assertIn("physical evidence required", res.stderr)

    def test_missing_calibration_and_tamper(self):
        ref = self.case.pop("calibration")
        with self.assertRaisesRegex(ValueError, "calibration"):
            self.run_case()
        self.case["calibration"] = ref
        (self.root / "red.tif").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.run_case()

    def test_duplicate_missing_or_training_measurements(self):
        self.control["held_out"] = False
        with self.assertRaisesRegex(ValueError, "held"):
            self.run_case()
        self.control["held_out"] = True
        self.control["measurements"].append(self.control["measurements"][0])
        with self.assertRaisesRegex(ValueError, "duplicate"):
            self.run_case()
        self.control["measurements"] = []
        with self.assertRaisesRegex(ValueError, "pairs"):
            self.run_case()

    def test_incompatible_or_masked_bands(self):
        self.case["nir"] = self.band("nir", [500, 600, 700], origin=0.00005)
        with self.assertRaisesRegex(ValueError, "grid"):
            self.run_case()
        self.case["nir"] = self.band("nir", [500, 0, 700])
        with self.assertRaisesRegex(ValueError, "masked"):
            self.run_case()

    def test_wrong_point_or_time(self):
        sample = self.control["measurements"][0]
        sample["measured_at"] = "2026-09-01T11:00:00Z"
        with self.assertRaisesRegex(ValueError, "time"):
            self.run_case()
        sample["measured_at"] = DATE
        sample["point"] = [0.00007, 0.00005]
        with self.assertRaisesRegex(ValueError, "point"):
            self.run_case()

    def test_rejects_unsupported_fusion_and_drone_values(self):
        name = "sample-0.json"
        response = json.loads((self.root / name).read_bytes())
        day = response["fusion"]["daily"][-1]
        products = day["products"]
        day["products"] = [p for p in products if p.startswith("hls")]
        self.case["responses"]["sample-0"] = self.write(name, response)
        with self.assertRaisesRegex(ValueError, "drone"):
            self.run_case()
        day["products"] = products
        drone = next(
            r
            for r in response["observations"]
            if r["source"] == "drone" and r["acquired_at"] == DATE
        )
        drone["value"] = 0.7
        self.case["responses"]["sample-0"] = self.write(name, response)
        with self.assertRaisesRegex(ValueError, "RASTER"):
            self.run_case()

    def test_rejects_inconsistent_fusion_evidence(self):
        name = "sample-0.json"
        page = json.loads((self.root / name).read_bytes())
        page["fusion"]["daily"][-1]["value"] = 0.44
        self.case["responses"]["sample-0"] = self.write(name, page)
        with self.assertRaisesRegex(ValueError, "fusion value"):
            self.run_case()
        page["fusion"]["fits"][0]["pairs"] = 2
        self.case["responses"]["sample-0"] = self.write(name, page)
        with self.assertRaisesRegex(ValueError, "fit"):
            self.run_case()

    def test_rejects_nonfinite_and_duplicate_pixels(self):
        self.control["measurements"][0]["ndvi"] = float("nan")
        with self.assertRaisesRegex(ValueError, "range"):
            self.run_case()
        self.control["measurements"][0]["ndvi"] = 0.5
        self.control["measurements"][1]["point"] = [0.00005, 0.00005]
        with self.assertRaisesRegex(ValueError, "pixel"):
            self.run_case()

    def test_reference_disagreement_is_reported(self):
        self.control["measurements"][0]["ndvi"] = 0.9
        result = self.run_case()
        self.assertFalse(result["within_limits"])
        self.assertAlmostEqual(result["drone"]["mae"], 0.4 / 3)


if __name__ == "__main__":
    unittest.main()
