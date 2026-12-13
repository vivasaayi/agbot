"""Run with python3 scripts/test-gis-recovery.py using disposable state."""

import sqlite3
import tempfile
import unittest
from pathlib import Path

from gis_recovery import recover, snapshot


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.db = self.work / "source.db"
        self.root = self.work / "data"
        self.root.mkdir()
        self.raster = self.root / "field.tif"
        self.raster.write_bytes(b"raster evidence")
        db = sqlite3.connect(self.db)
        db.execute("CREATE TABLE fields(field_id TEXT, owner TEXT)")
        db.execute(
            "CREATE TABLE catalog_products(product_id TEXT, path TEXT, parameters_json TEXT, checksum_sha256 TEXT)"
        )
        db.execute(
            "INSERT INTO catalog_products VALUES('p', ?, '{}', NULL)",
            (str(self.raster),),
        )
        db.commit()
        db.close()
        self.bundle = self.work / "bundle"
        self.target = self.work / "recovered"

    def test_recover_and_refuse_overwrite(self):
        digest = snapshot(self.db, [self.root], self.bundle)
        self.raster.unlink()
        recover(self.bundle, digest, self.target)
        self.assertEqual(
            (self.target / "data/field.tif").read_bytes(), b"raster evidence"
        )
        with self.assertRaises(FileExistsError):
            recover(self.bundle, digest, self.target)

    def test_provider_references_are_explicit_and_never_local_artifacts(self):
        from gis_recovery import validate

        with sqlite3.connect(self.db) as db:
            db.execute("ALTER TABLE catalog_products ADD COLUMN kind TEXT")
            db.execute(
                "UPDATE catalog_products SET kind='band_red', path='s3://usgs-landsat/collection02/level-2/scene/B4.TIF'"
            )
            db.commit()
            with self.assertRaises(ValueError):
                validate(self.db, {})
            self.assertEqual(validate(self.db, {}, landsat_references=True), 1)
            for change in [
                "kind='ndvi'",
                "kind='band_red',checksum_sha256='bad'",
                "checksum_sha256=NULL,path='s3://other/band.TIF'",
            ]:
                db.execute("UPDATE catalog_products SET " + change)
                db.commit()
                with self.assertRaises(ValueError):
                    validate(self.db, {}, landsat_references=True)

    def test_damage_fails_before_publication(self):
        digest = snapshot(self.db, [self.root], self.bundle)
        with self.assertRaises(ValueError):
            recover(self.bundle, "0" * 64, self.target)
        (self.bundle / "payload/data/field.tif").write_bytes(b"damaged")
        with self.assertRaises(ValueError):
            recover(self.bundle, digest, self.target)
        self.assertFalse(self.target.exists())

    def test_refuses_external_or_missing_artifacts(self):
        other = self.work / "other"
        other.mkdir()
        with self.assertRaises(ValueError):
            snapshot(self.db, [other], self.bundle)
        self.raster.unlink()
        with self.assertRaises(ValueError):
            snapshot(self.db, [self.root], self.bundle)
        self.assertFalse(self.bundle.exists())

    def test_detects_wrong_catalog_checksum(self):
        db = sqlite3.connect(self.db)
        db.execute("UPDATE catalog_products SET checksum_sha256=?", ("0" * 64,))
        db.commit()
        db.close()
        with self.assertRaises(ValueError):
            snapshot(self.db, [self.root], self.bundle)
        self.assertFalse(self.bundle.exists())

    def test_rejects_links_and_recursion(self):
        with self.assertRaises(ValueError):
            snapshot(self.db, [self.root], self.root / "nested")
        (self.root / "alias").symlink_to(self.raster)
        with self.assertRaises(ValueError):
            snapshot(self.db, [self.root], self.bundle)


if __name__ == "__main__":
    unittest.main()
