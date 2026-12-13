"""Real Geo Hub v6 snapshot and isolated PostGIS. No shared database or app."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

import psycopg

from appliance_migration import MigrationError, migrate
from postgis_rehearsal import ephemeral_database


class Migration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.snapshot = Path(tmp.name) / "v6.db"
        # Only freshly generated anonymous volumes in a new offline container.
        image = (
            os.environ.get("AGBOT_TEST_IMAGE")
            or "agbot:"
            + subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
        )
        with cls.snapshot.open("wb") as output:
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
                    "geo_hub migrate >/dev/null 2>&1; "
                    "geo_hub seed-demo >/dev/null 2>&1; "
                    "geo_hub backup /tmp/v6.db >/dev/null 2>&1; cat /tmp/v6.db",
                ],
                check=True,
                stdout=output,
            )
        with closing(sqlite3.connect(cls.snapshot)) as source:
            with source:
                source.execute(
                    "INSERT INTO scene_ingest_attempts(attempt_id,scene_id,attempt_number,status,started_at) VALUES (42,'old',1,'ok','x')"
                )
                source.execute("DELETE FROM scene_ingest_attempts WHERE scene_id='old'")
                source.execute(
                    "INSERT INTO time_series_points VALUES ('field-demo','height','t','scalar',?, '🛰','x',NULL)",
                    (1.2345678901234567,),
                )
                source.execute(
                    "INSERT INTO portal_google_flows VALUES ('test','verifier',NULL,?,?)",
                    ("a\tb\n'c\\N", 2**62 + 1),
                )
                source.execute(
                    "INSERT INTO management_zones VALUES ('z','field-demo','org','North','[]',1,1,0,'me','now')"
                )
        db = ephemeral_database(expose=True)
        command, uri = db.__enter__()
        cls.container = command[3]
        cls.addClassCleanup(db.__exit__, None, None, None)
        cls.uri = uri
        cls.pg = psycopg.connect(uri, autocommit=True)
        cls.addClassCleanup(cls.pg.close)

    def tearDown(self):
        self.pg.execute("DROP SCHEMA IF EXISTS appliance CASCADE")

    def test_isolated_backup_restore(self):
        pg = self.pg
        migrate(self.snapshot, pg, apply=True)
        pg.execute("CREATE ROLE untrusted_reader NOLOGIN")
        self.assertFalse(
            pg.execute(
                "SELECT has_schema_privilege('untrusted_reader','appliance','usage')"
            ).fetchone()[0]
        )
        cmd = ["docker", "exec", "-i", self.container]
        archive = subprocess.check_output(
            [*cmd, "pg_dump", "-U", "postgres", "-Fc", "--schema=appliance", "postgres"]
        )
        pg.execute("DROP SCHEMA appliance CASCADE")
        subprocess.run(
            [
                *cmd,
                "pg_restore",
                "-U",
                "postgres",
                "--single-transaction",
                "--exit-on-error",
                "-d",
                "postgres",
            ],
            check=True,
            input=archive,
        )
        self.assertEqual(migrate(self.snapshot, pg)["action"], "verified")

    def test_catalog_invalidation_and_ownership(self):
        pg = self.pg
        migrate(self.snapshot, pg, apply=True)
        pg.execute("UPDATE appliance.farms SET owner='other' WHERE farm_id='farm-demo'")
        pg.execute(
            "UPDATE appliance.fields SET owner='org' WHERE field_id='field-demo'"
        )
        revision = "SELECT revision FROM appliance.spatial_revisions WHERE org_id='org' AND layer='products'"
        owner = "SELECT owner FROM appliance.spatial_product_owners WHERE product_id='ndvi-test'"
        previous = pg.execute(revision).fetchone()
        pg.execute(
            """INSERT INTO appliance.catalog_products
            (product_id,level,kind,algorithm_id,algorithm_version,parameters_json,
             parameters_hash,created_at,field_id,farm_id)
            VALUES ('ndvi-test','l2','ndvi','test','1','{}','hash','today','field-demo','farm-demo')"""
        )
        self.assertEqual(pg.execute(owner).fetchone(), ("org",))
        current = pg.execute(revision).fetchone()
        self.assertNotEqual(previous, current)
        pg.execute(
            "UPDATE appliance.catalog_products SET field_id='missing' WHERE product_id='ndvi-test'"
        )
        self.assertEqual(pg.execute(owner).fetchone(), (None,))
        self.assertNotEqual(current, pg.execute(revision).fetchone())
        pg.execute(
            "UPDATE appliance.catalog_products SET field_id=NULL WHERE product_id='ndvi-test'"
        )
        self.assertEqual(pg.execute(owner).fetchone(), ("other",))
        pg.execute(
            "DELETE FROM appliance.catalog_products WHERE product_id='ndvi-test'"
        )
        self.assertIsNone(pg.execute(owner).fetchone())

    def test_stream_cli(self):
        from psycopg.conninfo import conninfo_to_dict

        info = conninfo_to_dict(self.uri)
        env = {
            **os.environ,
            **{"PG" + k.upper(): v for k, v in info.items()},
            "PGDATABASE": "postgres",
        }
        proc = subprocess.run(
            [sys.executable, "-B", "scripts/appliance_migration.py", "-", "--apply"],
            env=env,
            input=self.snapshot.read_bytes(),
            capture_output=True,
            check=True,
        )
        self.assertEqual(json.loads(proc.stdout)["action"], "created")
        self.assertEqual(migrate(self.snapshot, self.pg)["action"], "verified")
        self.assertNotIn(info["password"].encode(), proc.stdout + proc.stderr)

    def test_rehearsal_then_apply_and_verify_without_overwrite(self):
        report = migrate(self.snapshot, self.pg)
        self.assertEqual(report["tables"], 127)
        self.assertEqual(report["action"], "rolled_back")
        self.assertIsNone(
            self.pg.execute("SELECT to_regnamespace('appliance')").fetchone()[0]
        )
        self.assertEqual(
            migrate(self.snapshot, self.pg, apply=True)["action"], "created"
        )
        self.assertEqual(
            migrate(self.snapshot, self.pg, apply=True)["action"], "verified"
        )
        self.assertEqual(
            self.pg.execute(
                "SELECT return_path,expires_at FROM appliance.portal_google_flows WHERE state_hash='test'"
            ).fetchone(),
            ("a\tb\n'c\\N", 2**62 + 1),
        )
        self.pg.execute("UPDATE appliance.portal_google_flows SET expires_at=0")
        with self.assertRaises(MigrationError):
            migrate(self.snapshot, self.pg, apply=True)
        self.assertEqual(
            self.pg.execute(
                "SELECT expires_at FROM appliance.portal_google_flows WHERE state_hash='test'"
            ).fetchone()[0],
            0,
        )

    def test_constraints_sequences_and_spatial_invalidation(self):
        pg = self.pg
        migrate(self.snapshot, pg, apply=True)
        self.assertEqual(
            pg.execute(
                "INSERT INTO appliance.scene_ingest_attempts(scene_id,attempt_number,status,started_at) VALUES ('new',1,'ok','x') RETURNING attempt_id"
            ).fetchone()[0],
            43,
        )
        with self.assertRaises(psycopg.errors.UniqueViolation):
            pg.execute(
                "INSERT INTO appliance.management_zones VALUES ('z2','field-demo','org','NORTH','[]',1,1,0,'me','now')"
            )
        with self.assertRaises(psycopg.errors.CheckViolation):
            pg.execute("UPDATE appliance.management_zones SET area_ha=0")
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            pg.execute("UPDATE appliance.management_zones SET field_id='unknown'")
        revision = "SELECT change_id FROM appliance.spatial_source"
        previous = pg.execute(revision).fetchone()
        pg.execute(
            "UPDATE appliance.fields SET owner='org2' WHERE field_id='field-demo'"
        )
        self.assertNotEqual(pg.execute(revision).fetchone(), previous)
        self.assertEqual(
            pg.execute(
                "SELECT count(*) FROM appliance.spatial_revisions WHERE org_id='org2'"
            ).fetchone()[0],
            2,
        )
        pg.execute("DELETE FROM appliance.fields WHERE field_id='field-demo'")
        self.assertEqual(
            pg.execute("SELECT count(*) FROM appliance.management_zones").fetchone()[0],
            0,
        )

    def test_fails_closed(self):
        pg = self.pg
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "copy.db"
            path.write_bytes(self.snapshot.read_bytes())
            sidecar = Path(str(path) + "-wal")
            sidecar.touch()
            with self.assertRaises(MigrationError):
                migrate(path, pg, apply=True)
            sidecar.unlink()
            with closing(sqlite3.connect(path)) as source:
                with source:
                    source.execute(
                        "UPDATE portal_google_flows SET expires_at='wrong-type'"
                    )
            with self.assertRaises(MigrationError):
                migrate(path, pg, apply=True)
            self.assertIsNone(
                pg.execute("SELECT to_regnamespace('appliance')").fetchone()[0]
            )
            with closing(sqlite3.connect(path)) as source:
                source.execute("CREATE TABLE rogue(x TEXT PRIMARY KEY)")
            with self.assertRaises(MigrationError):
                migrate(path, pg, apply=True)
        pg.execute("CREATE SCHEMA appliance")
        with self.assertRaises(MigrationError):
            migrate(self.snapshot, pg, apply=True)

    def test_rejects_changed_schema_on_retry(self):
        migrate(self.snapshot, self.pg, apply=True)
        self.pg.execute("DROP INDEX appliance.idx_field_observations")
        with self.assertRaises(MigrationError):
            migrate(self.snapshot, self.pg, apply=True)


if __name__ == "__main__":
    unittest.main()
