"""Exercise actual PostgreSQL client tools with a versioned in-memory S3 service."""

import hashlib
import tempfile
import unittest
from pathlib import Path

import boto3
import psycopg
from botocore.exceptions import ClientError
from moto import mock_aws
from postgis_rehearsal import ephemeral_database
from raster_recovery import backup, drill


class Recovery(unittest.TestCase):
    @mock_aws
    def test_recover_after_database_loss(self):
        s3 = boto3.client("s3", region_name="us-east-1")
        bucket = "agbot-recovery-test"
        s3.create_bucket(Bucket=bucket)
        s3.put_bucket_versioning(
            Bucket=bucket, VersioningConfiguration={"Status": "Enabled"}
        )
        body = b"immutable example"
        key = "ndvi/example.tif"
        version = s3.put_object(Bucket=bucket, Key=key, Body=body)["VersionId"]
        s3.put_object(Bucket=bucket, Key=key, Body=b"wrong latest")
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "raster.dump"
            with (
                ephemeral_database(expose=True) as (cmd, uri),
                psycopg.connect(uri, autocommit=True) as db,
            ):
                db.execute(Path(__file__).with_name("raster_authority.sql").read_text())
                db.execute("INSERT INTO raster.principals VALUES ('loader','east')")
                db.execute(
                    """INSERT INTO raster.assets(org_id,product_id,field_id,acquired_at,
                    bucket,object_key,version,digest,bytes,state,footprint,mean,valid_fraction)
                    VALUES('east','p','f',now(),%s,%s,%s,%s,%s,'ready',ST_MakeEnvelope(0,0,1,1,4326),.4,1)""",
                    (
                        bucket,
                        key,
                        version,
                        hashlib.sha256(body).hexdigest(),
                        len(body),
                    ),
                )
                dump = [*cmd[:4], "pg_dump", "-U", "postgres", "-d", "postgres"]
                report = backup(archive, s3, dump)
                self.assertEqual(
                    (report["assets"], report["principals"], report["bytes"]),
                    (1, 1, len(body)),
                )
                with self.assertRaises(FileExistsError):
                    backup(archive, s3, dump)
                db.execute("UPDATE raster.assets SET digest=repeat('0',64)")
                bad = archive.with_name("bad.dump")
                with self.assertRaises(ValueError):
                    backup(bad, s3, dump)
                self.assertFalse(bad.exists())
            digest = report["sha256"]
            self.assertEqual(drill(archive, digest, s3)["assets"], 1)
            with self.assertRaises(ValueError):
                drill(archive, "0" * 64, s3)
            s3.delete_object(Bucket=bucket, Key=key, VersionId=version)
            with self.assertRaises(ClientError):
                drill(archive, digest, s3)


if __name__ == "__main__":
    unittest.main()
