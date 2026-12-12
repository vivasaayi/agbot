"""Exercise the actual ephemeral PostGIS projection with two overlapping tenants."""

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from postgis_rehearsal import fields, rehearse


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
        db.commit()
        db.close()

    def test_projection(self):
        before = self.db.read_bytes()
        self.assertEqual(rehearse(self.db), (2, 2))
        self.assertTrue(before == self.db.read_bytes())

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
