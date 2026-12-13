"""Exercise maintenance using disposable databases and a Docker inspection fixture."""

import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gis_maintenance import staging_report

SCRIPT = Path(__file__).with_name("gis_maintenance.py")


class Backup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        top = Path(tmp.name)
        self.db = top / "hub.db"
        self.data, self.vault, self.records, self.scratch = (
            top / path for path in ["data", "vault", "receipts", "scratch"]
        )
        for path in (self.data, self.vault, self.records, self.scratch):
            path.mkdir(0o700)
        self.file = self.data / "field.tif"
        self.file.write_bytes(b"fixture")
        db = sqlite3.connect(self.db)
        db.executescript("""
            CREATE TABLE fields(field_id TEXT, owner TEXT);
            INSERT INTO fields VALUES('f','secret-company');
            CREATE TABLE catalog_products(path TEXT, parameters_json TEXT, checksum_sha256 TEXT);
            CREATE TABLE time_series_points(t TEXT);
            INSERT INTO time_series_points VALUES ('2026-12-01');
        """)
        db.execute(
            "INSERT INTO catalog_products VALUES(?, '{}', NULL)", (str(self.file),)
        )
        db.commit()
        db.close()
        self.args = [
            "backup",
            self.db,
            self.vault,
            self.records,
            self.scratch,
            self.data,
        ]

    def cli(self, *args, fails=False):
        p = subprocess.run(
            [sys.executable, "-B", SCRIPT, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=12,
        )
        self.assertNotIn("secret-company", p.stdout + p.stderr)
        self.assertNotIn(str(self.data), p.stdout + p.stderr)
        self.assertEqual(not p.returncode, not fails, p.stderr)
        self.assertEqual(list(self.scratch.iterdir()), [])
        if not fails:
            return json.loads(p.stdout)

    def test_repeated_verified_backups_and_independent_drill(self):
        a, b = [self.cli(*self.args, "--offline") for _ in range(2)]
        self.assertNotEqual(a["bundle"], b["bundle"])
        self.assertEqual(
            a["counts"], {"fields": 1, "catalog_products": 1, "time_series_points": 1}
        )
        receipt = self.records / (a["bundle"] + ".json")
        self.assertEqual(json.loads(receipt.read_text()), a)
        self.assertEqual(receipt.stat().st_mode & 0o077, 0)
        self.db.unlink()
        self.file.unlink()
        args = ["drill", self.vault, receipt, self.scratch]
        self.assertEqual(self.cli(*args)["counts"], a["counts"])
        (self.vault / a["bundle"] / "payload/data/field.tif").write_bytes(b"damaged")
        self.cli(*args, fails=True)

    def test_refuses_unconfirmed_or_unsafe_storage(self):
        self.cli(*self.args, fails=True)
        self.cli(
            "backup",
            self.db,
            self.vault,
            self.vault,
            self.scratch,
            self.data,
            "--offline",
            fails=True,
        )
        self.vault.chmod(0o755)
        self.cli(*self.args, "--offline", fails=True)
        self.assertFalse(list(self.vault.iterdir()))

    def test_wal_writer_exclusion_and_persisted_rows(self):
        db = sqlite3.connect(self.db)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO fields VALUES ('two', 'secret-company')")
            self.cli(*self.args, "--offline", fails=True)
            self.assertFalse(list(self.records.iterdir()))
            self.assertFalse(list(self.vault.iterdir()))
            db.commit()
            report = self.cli(*self.args, "--offline")
            self.assertEqual(report["counts"]["fields"], 2)
        finally:
            db.close()

    def test_drill_rejects_tampered_counts_or_out_of_vault_bundle(self):
        report = self.cli(*self.args, "--offline")
        receipt = self.records / (report["bundle"] + ".json")
        for key, value in [("counts", {}), ("bundle", "../escape")]:
            receipt.write_text(json.dumps({**report, key: value}))
            self.cli("drill", self.vault, receipt, self.scratch, fails=True)

    def test_missing_artifact_does_not_publish(self):
        self.file.unlink()
        self.cli(*self.args, "--offline", fails=True)
        self.assertFalse(list(self.records.iterdir()))
        self.assertFalse(list(self.vault.iterdir()))


class Staging(unittest.TestCase):
    def setUp(self):
        self.image = "sha256:" + "a" * 64
        self.revision = "b" * 40
        self.project = "agbot-vps-staging"
        self.info = {
            "Image": self.image,
            "State": {"Running": True, "Health": {"Status": "healthy"}},
            "Config": {
                "Labels": {
                    "com.docker.compose.project": self.project,
                    "com.docker.compose.service": "app",
                },
                "Env": [
                    "GEO_HUB__SECURITY__REQUIRE_SESSION=true",
                    "GEO_HUB__BOOTSTRAP__SEED_DEMO=false",
                ],
            },
            "NetworkSettings": {
                "Ports": {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "20080"}]}
            },
            "Mounts": [
                {
                    "Type": "volume",
                    "Name": self.project + "_" + v,
                    "Destination": "/opt/agbot/" + p,
                    "RW": True,
                }
                for v, p in [("database", "db"), ("artifacts", "data")]
            ],
        }
        self.artifact = {
            "Id": self.image,
            "Os": "linux",
            "Architecture": "amd64",
            "Config": {"Labels": {"org.opencontainers.image.revision": self.revision}},
        }

    def check(self):
        return staging_report(
            self.info, self.artifact, self.image, self.revision, "linux/amd64"
        )

    def test_valid_staging_evidence(self):
        self.assertEqual(self.check()["project"], self.project)

    def test_private_staging_socket(self):
        self.info["Config"]["Env"].append(
            "GEO_HUB__STORAGE__POSTGIS_URL_FILE=/reader.url"
        )
        extra = [
            dict(
                Type="volume",
                Name="agbot-gis-staging_socket",
                Destination="/run/gis",
                RW=False,
            ),
            dict(
                Type="bind",
                Source="/home/dockerapps/.local/share/work-environments/agbot-gis-staging/reader.url",
                Destination="/reader.url",
                RW=False,
            ),
        ]
        self.info["Mounts"].extend(extra)
        self.check()
        for mount in extra:
            mount["RW"] = True
            with self.assertRaises(ValueError):
                self.check()
            mount["RW"] = False
        extra[0]["Name"] = "agbot-gis-production_socket"
        with self.assertRaises(ValueError):
            self.check()

    def test_hosted_cannot_write_to_legacy_volume(self):
        self.artifact["Config"]["Labels"]["com.aruviatlas.gis.features"] = "hosted"
        self.info["Config"]["Env"].extend(
            [
                "GEO_HUB__DATABASE_URL=postgres://private",
                "GEO_HUB__STORAGE__POSTGIS_URL_FILE=/reader.url",
                "AGBOT_APPLIANCE_URL_FILE=/writer.url",
            ]
        )
        old = self.info["Mounts"].pop(0)
        self.info["Mounts"].append(
            dict(
                Type="volume",
                Name="agbot-gis-staging_socket",
                Destination="/run/gis",
                RW=False,
            )
        )
        for url in ("/writer.url", "/reader.url"):
            self.info["Mounts"].append(
                dict(
                    Type="bind",
                    Source="/home/dockerapps/.local/share/work-environments/agbot-gis-staging"
                    + url,
                    Destination=url,
                    RW=False,
                )
            )
        self.check()
        self.info["Mounts"].append(old)
        with self.assertRaises(ValueError):
            self.check()

    def test_rejects_drift(self):
        for key, value in [
            ("Image", "sha256:" + "0" * 64),
            ("State", {}),
            ("Mounts", []),
            ("NetworkSettings", {}),
        ]:
            with self.subTest(key=key):
                old = self.info[key]
                self.info[key] = value
                with self.assertRaises(ValueError):
                    self.check()
                self.info[key] = old
        self.artifact["Architecture"] = "arm64"
        with self.assertRaises(ValueError):
            self.check()

    def test_rejects_wrong_environment_or_extra_access(self):
        for mutate in [
            lambda: self.info["Config"]["Labels"].update(
                {"com.docker.compose.project": "agbot-staging"}
            ),
            lambda: self.info["NetworkSettings"]["Ports"]["8080/tcp"][0].update(
                HostIp="0.0.0.0"
            ),
            lambda: self.info["Mounts"][0].update(Name="agbot-production_database"),
            lambda: self.info["Config"].update(Env=[]),
            lambda: self.artifact["Config"].update(Labels={}),
        ]:
            self.setUp()
            mutate()
            with self.assertRaises(ValueError):
                self.check()


if __name__ == "__main__":
    unittest.main()
