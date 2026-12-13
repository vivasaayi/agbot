"""Generate a new, single-tenant GIS stack's private bootstrap files once."""

import argparse
import base64
import hashlib
import json
import os
import secrets
import sqlite3
import subprocess
from pathlib import Path

BUCKET = "agbot-ndvi"


def provision(root, tenant):
    if not tenant.strip() or tenant == "unassigned" or "\0" in tenant:
        raise ValueError("a registered organization is required")
    root.mkdir(mode=0o700)
    prefix = hashlib.sha256(tenant.encode()).hexdigest()
    token = secrets.token_hex

    def write(name, values):
        (root / name).write_text("".join(f"{k}={v}\n" for k, v in values.items()))

    admin = token(32)
    reader = token(32)
    write("db.env", dict(POSTGRES_PASSWORD=admin, PGPASSWORD=admin))
    write(
        "objects.env",
        dict(
            RUSTFS_ACCESS_KEY=token(10),
            RUSTFS_SECRET_KEY=token(24),
            RUSTFS_SSE_S3_MASTER_KEY=base64.b64encode(secrets.token_bytes(32)).decode(),
        ),
    )
    (root / "reader.url").write_text(
        f"postgresql://gis_reader:{reader}@localhost/postgres?host=/run/gis&sslmode=disable\n"
    )
    (root / "writer.url").write_text(
        f"postgresql://gis_writer:{token(32)}@localhost/postgres?host=/run/gis&sslmode=disable\n"
    )
    roles = [f"CREATE ROLE gis_reader LOGIN PASSWORD '{reader}' IN ROLE agbot_reader;"]
    projector = token(32)
    roles.extend(
        [
            f"CREATE ROLE gis_sync LOGIN NOINHERIT PASSWORD '{projector}' IN ROLE agbot_reader;",
            "GRANT CREATE ON DATABASE postgres TO gis_sync;",
        ]
    )
    write(
        "sync.env",
        dict(
            PGUSER="gis_sync",
            PGPASSWORD=projector,
            PGDATABASE="postgres",
            PGHOST="/run/gis",
        ),
    )
    for role, action in [("worker", "GetObjectVersion"), ("load", "PutObject")]:
        group = "raster_loader" if role == "load" else "raster_worker"
        password = token(32)
        roles.extend(
            [
                f"CREATE ROLE gis_{role} LOGIN PASSWORD '{password}' IN ROLE {group};",
                f"INSERT INTO raster.principals VALUES ('gis_{role}',convert_from(decode('{tenant.encode().hex()}','hex'),'UTF8'));",
            ]
        )
        write(
            role + ".env",
            dict(
                PGUSER="gis_" + role,
                PGPASSWORD=password,
                PGDATABASE="postgres",
                PGHOST="/run/gis",
                AWS_ACCESS_KEY_ID=token(10),
                AWS_SECRET_ACCESS_KEY=token(24),
                AWS_DEFAULT_REGION="us-east-1",
                AWS_ENDPOINT_URL_S3="https://objects:9000",
                AWS_CA_BUNDLE="/ca.crt",
            ),
        )
        arn = "arn:aws:s3:::" + BUCKET
        statements = [
            dict(
                Effect="Allow",
                Action=["s3:" + action],
                Resource=[f"{arn}/ndvi/{prefix}/*"],
            )
        ]
        if role == "load":
            statements.append(
                dict(Effect="Allow", Action=["s3:GetBucketVersioning"], Resource=[arn])
            )
        (root / (role + ".json")).write_text(
            json.dumps(dict(Version="2012-10-17", Statement=statements))
        )
    (root / "roles.sql").write_text("BEGIN;\n" + "\n".join(roles) + "\nCOMMIT;\n")
    subprocess.run(
        [
            "openssl",
            "req",
            "-new",
            "-newkey",
            "rsa:3072",
            "-nodes",
            "-x509",
            "-days",
            "365",
            "-subj",
            "/CN=objects",
            "-addext",
            "subjectAltName=DNS:objects,DNS:localhost,IP:127.0.0.1",
            "-keyout",
            str(root / "rustfs.key"),
            "-out",
            str(root / "rustfs.crt"),
        ],
        check=True,
        stderr=subprocess.PIPE,
    )
    # Only bind-mounted files need subordinate UID access inside rootless Docker.
    for name in ("rustfs.key", "rustfs.crt", "reader.url", "writer.url"):
        (root / name).chmod(0o444)


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    with sqlite3.connect(
        args.snapshot.resolve(strict=True).as_uri() + "?mode=ro", uri=True
    ) as db:
        owners = db.execute("SELECT DISTINCT owner FROM fields").fetchall()
        [(tenant,)] = (
            owners
            or db.execute("SELECT DISTINCT org_id FROM marketplace_accounts").fetchall()
        )
    provision(args.directory, tenant)
