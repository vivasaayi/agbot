"""One-way promotion from an offline, read-only SQLite volume. Keep the initial schema."""

from contextlib import closing
from pathlib import Path
import json
import shutil
import sqlite3
import tempfile
from urllib.parse import urlsplit

import psycopg
from psycopg import sql
from appliance_migration import migrate, MigrationError


def cutover(pg, initial, final, password, apply):
    # The imported baseline must still be pristine. Never replace an active writer.
    report = migrate(initial, pg, apply=False)
    if report["action"] != "verified":
        raise MigrationError("expected a verified initial migration")
    with pg.transaction(force_rollback=not apply):
        pg.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        pg.execute("SET LOCAL lock_timeout='5s'")
        if pg.execute(
            "SELECT EXISTS(SELECT FROM pg_roles WHERE rolname='gis_writer')"
        ).fetchone()[0]:
            raise MigrationError("writer already provisioned")
        pg.execute("ALTER SCHEMA appliance RENAME TO pre_cutover")
        report = migrate(final, pg, apply=True, nested=True)
        orgs = pg.execute(
            "SELECT DISTINCT owner FROM appliance.fields EXCEPT SELECT org_id FROM raster.principals WHERE login='gis_load'"
        ).fetchall()
        if orgs:
            raise MigrationError("unmapped organization at cutover")
        pg.execute("SET LOCAL search_path=pg_catalog,public")
        pg.execute(Path(__file__).with_name("hosted_spatial.sql").read_text())
        pg.execute(
            sql.SQL("CREATE ROLE gis_writer LOGIN PASSWORD {}").format(
                sql.Literal(password)
            )
        )
        pg.execute("GRANT USAGE ON SCHEMA appliance TO gis_writer")
        pg.execute(
            "GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA appliance TO gis_writer"
        )
        pg.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA appliance TO gis_writer")
        pg.execute(
            "REVOKE INSERT,UPDATE,DELETE ON appliance.spatial_product_owners FROM gis_writer"
        )
        pg.execute("ALTER ROLE gis_sync NOLOGIN")
        return dict(report, action="cutover" if apply else "rehearsed")


def main():
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        # Only call after the appliance has stopped. Recover a WAL in scratch
        # without modifying the retained source database or opening it writable.
        source = Path("/offline/geo_hub.db")
        for suffix in ("", "-wal", "-journal"):
            path = source.with_name(source.name + suffix)
            if path.is_symlink():
                raise MigrationError("refusing symlinked database")
            if path.exists():
                shutil.copyfile(path, root / path.name)
        final = root / "final.db"
        with closing(
            sqlite3.connect((root / source.name).as_uri() + "?mode=rw", uri=True)
        ) as db:
            db.execute("VACUUM INTO ?", (str(final),))
        secret = urlsplit(Path("/writer.url").read_text().strip()).password
        if not secret or len(secret) < 40:
            raise MigrationError("missing private credentials")
        with psycopg.connect(autocommit=True) as pg:
            for apply in [False, True]:
                print(
                    json.dumps(cutover(pg, Path("/snapshot.db"), final, secret, apply))
                )


if __name__ == "__main__":
    main()
