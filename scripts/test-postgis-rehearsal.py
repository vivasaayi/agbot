"""Exercise the actual ephemeral PostGIS projection with two overlapping tenants."""

import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

from postgis_projection import fields, refresh
from postgis_rehearsal import ephemeral_database, rehearse


class Projection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.db"
        db = sqlite3.connect(self.db)
        db.execute("CREATE TABLE fields(field_id TEXT, owner TEXT, boundary_json TEXT)")
        self.boundary = {
            "coordinates": [
                {"longitude": x, "latitude": y}
                for x, y in [(0, 0), (1, 0), (1, 1), (0, 1)]
            ],
            "crs": "EPSG:4326",
        }
        db.execute(
            "INSERT INTO fields VALUES('north','org-a',?)", (json.dumps(self.boundary),)
        )
        db.execute(
            "INSERT INTO fields VALUES('south','org-b',?)",
            (
                json.dumps(
                    {
                        "type": "Polygon",
                        "coordinates": [[[0, 0], [1, 0], [1, 1], [0, 1], [0, 0]]],
                    }
                ),
            ),
        )
        db.execute("CREATE TABLE farms(farm_id TEXT PRIMARY KEY, owner TEXT)")
        db.execute("INSERT INTO farms VALUES('farm','org-b')")
        db.execute("""CREATE TABLE catalog_products(
            product_id TEXT PRIMARY KEY, field_id TEXT, farm_id TEXT, kind TEXT,
            crs TEXT, bbox_min_x REAL,bbox_min_y REAL,bbox_max_x REAL,bbox_max_y REAL,status TEXT
        )""")
        db.executemany(
            "INSERT INTO catalog_products VALUES (?,?,?,'ndvi',?,0,0,1,1,'registered')",
            [
                ("a", "north", "farm", "EPSG:4326"),
                ("b", None, "farm", None),
                ("projected", "south", None, "EPSG:32615"),
                ("unassigned", None, None, None),
                ("dangling", "missing", "farm", None),
            ],
        )
        db.execute(
            "INSERT INTO catalog_products VALUES ('bad','north',NULL,'ndvi',NULL,0,0,1,1,'failed_qa')"
        )
        db.executescript(Path("geo_hub/src/spatial_revisions.sql").read_text())
        db.commit()
        db.close()

    def test_multipart_boundary_and_invalid_product_bbox(self):
        db = sqlite3.connect(self.db)
        self.addCleanup(db.close)
        shape = {
            "type": "MultiPolygon",
            "coordinates": [
                [[[0, 0], [1, 0], [0, 1], [0, 0]]],
                [[[2, 2], [3, 2], [2, 3], [2, 2]]],
            ],
        }
        db.execute(
            "UPDATE fields SET boundary_json=? WHERE field_id='north'",
            (json.dumps(shape),),
        )
        db.commit()
        self.assertEqual(fields(self.db)[0]["boundary"], shape)
        db.execute("UPDATE catalog_products SET bbox_max_x=181 WHERE product_id='a'")
        db.commit()
        with self.assertRaisesRegex(ValueError, "geographic product bbox"):
            refresh(self.db, ["unexpected-database-invocation"])

    def test_projection(self):
        before = self.db.read_bytes()
        self.assertEqual(rehearse(self.db), (2, 2))
        self.assertTrue(before == self.db.read_bytes())

    def test_persistent_refresh_is_atomic_and_reconciles_deletions(self):
        with ephemeral_database() as (cmd, _):

            def query(sql):
                return subprocess.run(
                    cmd, input=sql, capture_output=True, text=True, check=True
                ).stdout.strip()

            def visible(org):
                return query(
                    "BEGIN; SET LOCAL ROLE agbot_reader; SET LOCAL agbot.org = '"
                    + org
                    + "'; SELECT product_id FROM agbot.products ORDER BY product_id; ROLLBACK;"
                )

            for _ in range(2):
                self.assertEqual(refresh(self.db, cmd), (2, 3, 2))
            self.assertEqual(
                query(
                    "SELECT generation,field_count,product_count FROM agbot.refresh_state;"
                ),
                "2|2|3",
            )
            self.assertEqual(visible("org-a"), "a")
            self.assertEqual(visible("org-b"), "b\nprojected")
            self.assertEqual(visible("unknown"), "")
            self.assertEqual(
                query("SET ROLE agbot_reader; SELECT count(*) FROM agbot.products;"),
                "0",
            )
            self.assertEqual(
                query("SELECT product_id FROM agbot.products WHERE footprint IS NULL;"),
                "projected",
            )
            self.assertEqual(
                query(
                    "SELECT count(*) FROM agbot.products WHERE ST_Intersects(footprint,ST_SetSRID(ST_Point(0.5,0.5),4326));"
                ),
                "2",
            )
            with self.assertRaises(subprocess.CalledProcessError):
                query("SET ROLE agbot_reader; DELETE FROM agbot.products;")
            db = sqlite3.connect(self.db)
            self.addCleanup(db.close)
            db.execute("DELETE FROM fields WHERE field_id='north'")
            db.execute(
                "UPDATE fields SET boundary_json=?",
                (
                    json.dumps(
                        {
                            "type": "MultiPolygon",
                            "coordinates": [
                                [[[0, 0], [1, 0], [0, 1], [0, 0]]],
                                [[[2, 2], [3, 2], [2, 3], [2, 2]]],
                            ],
                        }
                    ),
                ),
            )
            db.execute("UPDATE catalog_products SET kind='ndmi' WHERE product_id='b'")
            db.commit()
            self.assertEqual(refresh(self.db, cmd, rollback=True), (1, 2, 1))
            self.assertEqual(visible("org-a"), "a")
            self.assertEqual(refresh(self.db, cmd), (1, 2, 1))
            self.assertEqual(visible("org-a"), "")
            self.assertEqual(
                query("SELECT ST_NumGeometries(boundary) FROM agbot.fields"), "2"
            )
            self.assertEqual(
                query("SELECT kind FROM agbot.products WHERE product_id='b';"), "ndmi"
            )
            db.execute("DELETE FROM catalog_products")
            db.execute(
                "UPDATE fields SET boundary_json=?",
                (
                    json.dumps(
                        {
                            "type": "Polygon",
                            "coordinates": [[[0, 0], [1, 1], [0, 1], [1, 0], [0, 0]]],
                        }
                    ),
                ),
            )
            db.commit()
            with self.assertRaises(RuntimeError):
                refresh(self.db, cmd)
            self.assertEqual(visible("org-b"), "b\nprojected")
            self.assertEqual(query("SELECT count(*) FROM agbot.fields;"), "1")
            self.assertEqual(
                query(
                    "SELECT generation,field_count,product_count FROM agbot.refresh_state;"
                ),
                "3|1|2",
            )

    def test_sync_skips_unchanged_data_and_rejects_foreign_or_racing_refresh(self):
        from postgis_projection import sync

        with ephemeral_database() as (cmd, _):
            refresh(self.db, cmd)
            self.assertFalse(sync(self.db, cmd))
            db = sqlite3.connect(self.db)
            self.addCleanup(db.close)
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("UPDATE fields SET boundary_json=boundary_json")
            db.commit()
            self.assertFalse(sync(self.db, cmd))
            db.execute("UPDATE catalog_products SET bbox_max_x=3 WHERE product_id='a'")
            db.commit()
            self.assertTrue(sync(self.db, cmd))
            self.assertFalse(sync(self.db, cmd))
            with tempfile.TemporaryDirectory() as d:
                copy = Path(d) / "snap.db"
                db.execute("VACUUM INTO ?", (str(copy),))
                with self.assertRaises(RuntimeError):
                    refresh(copy, cmd, expected_generation=1)
            db.execute("DELETE FROM fields")
            db.execute("DELETE FROM catalog_products")
            db.commit()
            self.assertTrue(sync(self.db, cmd))
            inventory = subprocess.run(
                cmd,
                input="SELECT field_count,product_count FROM agbot.refresh_state;",
                text=True,
                capture_output=True,
                check=True,
            )
            self.assertEqual(inventory.stdout.strip(), "0|0")
            db.execute("UPDATE spatial_source SET source_id=hex(randomblob(16))")
            db.commit()
            with self.assertRaisesRegex(ValueError, "different"):
                sync(self.db, cmd)

    def test_no_guessed_crs_or_owner(self):
        for owner, crs in [("org-a", "EPSG:3857"), ("unassigned", "EPSG:4326")]:
            db = sqlite3.connect(self.db)
            self.boundary["crs"] = crs
            db.execute(
                "UPDATE fields SET owner=?, boundary_json=?",
                (owner, json.dumps(self.boundary)),
            )
            db.commit()
            db.close()
            with self.assertRaises(ValueError):
                fields(self.db)


if __name__ == "__main__":
    unittest.main()
