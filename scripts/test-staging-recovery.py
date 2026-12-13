"""Disposable disaster-recovery evidence. Never contact the VPS."""

import base64
import hashlib
import io
import plistlib
import runpy
import secrets
import sqlite3
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

from cryptography.exceptions import InvalidTag
from postgis_rehearsal import ephemeral_database
from staging_recovery import PARTS, collect, decrypt, encrypt, restore, retain, sources
from staging_recovery_drill import object_server, unpack


def archive(path, files):
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))


class Recovery(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.key = secrets.token_bytes(32)

    def test_authenticated_stream(self):
        path = self.root / "stream"
        payload = b"private test " * 100000
        encrypt(io.BytesIO(payload), path, self.key, "backup-A")
        encrypted = path.read_bytes()
        self.assertNotIn(payload[:32], encrypted)
        target = self.root / "plaintext"
        decrypt(path, target, self.key, "backup-A")
        self.assertEqual(payload, target.read_bytes())
        target.unlink()
        for data, identity in [
            (encrypted, "backup-B"),
            (encrypted[:-5], "backup-A"),
            (
                encrypted[:600] + bytes([encrypted[600] ^ 1]) + encrypted[601:],
                "backup-A",
            ),
        ]:
            path.write_bytes(data)
            with self.assertRaises(InvalidTag):
                decrypt(path, target, self.key, identity)
            self.assertFalse(target.exists())

    def test_no_archive_traversal(self):
        src = self.root / "malformed"
        archive(src, {"data/../../escaped": b"private"})
        with self.assertRaises(ValueError):
            unpack(src, self.root / "recover", {"data"})
        self.assertFalse((self.root / "escaped").exists())

    def test_no_partial_release(self):
        with self.assertRaises(subprocess.CalledProcessError):
            collect(self.root, self.key, {"test": ["false"]})
        self.assertEqual(list(self.root.iterdir()), [])

    def test_scheduler(self):
        installer = (
            Path(__file__).resolve().parents[1] / "deploy/recovery/launchagent.py"
        )
        stage = runpy.run_path(str(installer))["prepare"]
        state = self.root / ".local/share/agbot-staging-recovery"
        state.mkdir(parents=True)
        (state / "key").write_bytes(self.key)
        plist = stage(self.root, "/python", "/bin/docker")
        job = plistlib.loads(plist.read_bytes())
        self.assertEqual(job["StartCalendarInterval"], {"Hour": 3, "Minute": 15})
        self.assertEqual(job["ProgramArguments"][-2:], ["backup", "--hosted"])
        self.assertTrue(Path(job["ProgramArguments"][-3]).is_file())
        with self.assertRaises(FileExistsError):
            stage(self.root, "/python", "/bin/docker")

    def test_hosted_backup_uses_dump_instead_of_legacy_database(self):
        commands = sources(True)
        self.assertNotIn("geo_hub.db", commands)
        self.assertIn("pg_dump", commands["postgres.dump"][-1])
        self.assertIn("com.aruviatlas.gis.features", commands["writer"][-1])
        subprocess.run(["sh", "-n", "-c", commands["writer"][-1]], check=True)

    def test_fixed_sources(self):
        commands = sources()
        self.assertEqual(tuple(commands), PARTS)
        for cmd in commands.values():
            self.assertIn("StrictHostKeyChecking=yes", cmd)
            self.assertIn("ForwardAgent=no", cmd)
            self.assertIn("squarebrothers_vps", cmd)
            self.assertNotIn("production", cmd[-1])
            subprocess.run(["sh", "-n", "-c", cmd[-1]], check=True)

    def test_retention_ignores_partial_sets(self):
        ids = [self.root / f"20261213T01020{i}Z-0123456789abcdef" for i in range(3)]
        for p in ids:
            p.mkdir()
            (p / "verified.json").touch()
        for p in ids[:2]:
            for part in PARTS:
                (p / (part + ".gcm")).touch()
        retain(self.root, keep=1)
        self.assertFalse(ids[0].exists())
        self.assertTrue(ids[1].exists())
        self.assertTrue(ids[2].exists())

    def test_complete_drill(self):
        private = {
            "RUSTFS_ACCESS_KEY": secrets.token_hex(10),
            "RUSTFS_SECRET_KEY": secrets.token_hex(24),
            "RUSTFS_SSE_S3_MASTER_KEY": base64.b64encode(
                secrets.token_bytes(32)
            ).decode(),
        }
        config = self.root / "config.tar.gz"
        archive(
            config,
            {
                "agbot-vps-staging/environment.env": b"POSTGRES_PASSWORD=sample",
                "agbot-gis-staging/objects.env": "\n".join(
                    f"{k}={v}" for k, v in private.items()
                ).encode(),
            },
        )
        local = self.root / "geo_hub.db"
        body = b"real versioned object"
        digest = hashlib.sha256(body).hexdigest()
        db = sqlite3.connect(local)
        db.executescript("""
            CREATE TABLE fields(field_id,owner);
            CREATE TABLE catalog_products(path,parameters_json,checksum_sha256);
        """)
        db.execute(
            "INSERT INTO catalog_products VALUES('/opt/agbot/data/asset','{}',?)",
            (digest,),
        )
        db.commit()
        db.close()
        artifacts = self.root / "data.tar.gz"
        archive(artifacts, {"data/asset": body})
        objects = self.root / "objects.tar.gz"
        with object_server(private) as (s3, name):
            bucket = "drill-test"
            s3.create_bucket(Bucket=bucket)
            s3.put_bucket_versioning(
                Bucket=bucket, VersioningConfiguration={"Status": "Enabled"}
            )
            version = s3.put_object(
                Bucket=bucket, Key="asset", Body=body, ServerSideEncryption="AES256"
            )["VersionId"]
            s3.put_object(Bucket=bucket, Key="asset", Body=b"wrong latest")
            with objects.open("wb") as out:
                subprocess.run(
                    ["docker", "exec", name, "tar", "-czf", "-", "-C", "/data", "."],
                    check=True,
                    stdout=out,
                )
        dump = self.root / "postgres.dump"
        with ephemeral_database() as (cmd, _):
            sql = Path(__file__).with_name("raster_authority.sql").read_text()
            sql += f"""
            CREATE SCHEMA appliance;
            CREATE TABLE appliance.fields(id text);
            COMMENT ON SCHEMA appliance IS 'agbot-v6:example';
            INSERT INTO raster.assets(org_id,product_id,field_id,acquired_at,bucket,object_key,version,digest,bytes)
            VALUES ('east','prod','field',now(),'{bucket}','asset','{version}','{digest}',{len(body)});
            """
            subprocess.run(cmd, input=sql.encode(), check=True)
            with dump.open("wb") as out:
                subprocess.run(
                    [*cmd[:4], "pg_dump", "-U", "postgres", "-d", "postgres", "-Fc"],
                    stdout=out,
                    check=True,
                )
        vault = self.root / "backups"
        vault.mkdir()
        backup = collect(
            vault,
            self.key,
            {
                p.name: ["cat", str(p)]
                for p in [config, local, artifacts, objects, dump]
            },
        )
        self.assertEqual(backup["assets"], 1)
        self.assertEqual(backup["appliance_tables"], 1)
        self.assertEqual(backup["bytes"], len(body))
        folder = vault / backup["id"]
        self.assertEqual(len(list(folder.glob("*.gcm"))), 5)
        restore(folder, self.key, self.root / "recovered")
        self.assertEqual((self.root / "recovered/data/asset").read_bytes(), body)
        with self.assertRaises(FileExistsError):
            restore(folder, self.key, self.root / "recovered")
        with self.assertRaises(InvalidTag):
            restore(folder, secrets.token_bytes(32), self.root / "bad-key")
        self.assertFalse((self.root / "bad-key").exists())


if __name__ == "__main__":
    unittest.main()
