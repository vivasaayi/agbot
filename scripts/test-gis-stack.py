import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from gis_stack import provision


class Stack(unittest.TestCase):
    def test_isolated_credentials_and_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "private"
            provision(root, "org/one")
            with self.assertRaises(FileExistsError):
                provision(root, "org/two")
            credentials = []
            for role in ("load", "worker"):
                env = dict(
                    line.split("=", 1)
                    for line in (root / (role + ".env")).read_text().splitlines()
                )
                credentials.extend([env["PGPASSWORD"], env["AWS_SECRET_ACCESS_KEY"]])
                policy = json.loads((root / (role + ".json")).read_text())
                self.assertIn(hashlib.sha256(b"org/one").hexdigest(), str(policy))
                self.assertNotIn("s3:Delete", str(policy))
                if role == "worker":
                    self.assertNotIn("s3:Put", str(policy))
            self.assertEqual(len(set(credentials)), 4)
            self.assertEqual(root.stat().st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()
