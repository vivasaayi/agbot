# Geo Hub v6 database migration

`scripts/appliance_migration.py` imports all 127 application tables from a
closed SQLite backup into the private PostgreSQL schema `appliance`. The
raster and spatial projection schemas remain separate. The importer never
changes Geo Hub's connection settings or the original backup. A successful
copy represents one instant. Geo Hub continues to write SQLite until a
PostgreSQL application build takes ownership. See [hosted operation](gis-stack.md#hosted-operation) for the transition and verification steps.

## Prerequisites

- Use the same revision for the migration scripts, Geo Hub and its schema.
  Check the v6 schema against the pinned fingerprint. If the importer reports
  a different schema, review the actual migration history before proceeding.
- Back up SQLite and its referenced files together, verify recovery and keep
  the previous application image. Use `geo_hub backup` for the standalone
  database. Never stream a live database file. For a cutover, stop writers
  before capturing the final backup and keep them stopped through verification.
- Use a dedicated environment database with PostGIS installed, UTF-8 encoding,
  a trusted owner and space for the data, indexes and WAL. Connect over a
  private Unix socket or authenticated TLS with hostname verification.
  Keep connection details in private libpq service and password files.
  Provision `psycopg[binary]` from `scripts/requirements-raster.txt`.
- The dump includes private session, account and access data. Keep files in
  owner-only directories, encrypt backups and keep administrator credentials
  out of Geo Hub and worker containers. The importer revokes public access
  to the schema. It grants no runtime role access.

## Rehearse, apply and verify

Run from the repository root against the selected environment only. The
first command performs the complete migration in a transaction and rolls it
back. Confirm the source, environment, restore evidence and output counts
before adding `--apply`.

```sh
export PGSERVICE=staging_migration_owner
python3 -B scripts/appliance_migration.py /private/geo_hub.db
python3 -B scripts/appliance_migration.py /private/geo_hub.db --apply
python3 -B scripts/appliance_migration.py /private/geo_hub.db
```

Expect actions `rolled_back`, `created`, then `verified`. With `-` as the
filename the importer stages stdin in a private temporary directory and
removes it on exit. Use private tmpfs with sufficient free space. For
example, `python3 -B scripts/appliance_migration.py - < /private/geo_hub.db`.

The importer checks SQLite integrity, foreign keys, declared storage
classes and schema. It streams rows using PostgreSQL COPY and compares
every column in primary-key order against a server-side cursor. It
reconstructs constraints, indexes, ownership and spatial invalidation
triggers, then records a schema fingerprint. SQLite AUTOINCREMENT high
water marks survive deleted rows via identity sequences. Subsequent
runs against an existing schema only verify owner, schema, sequence
positions and rows. A mismatch aborts. There is no automatic truncate,
overwrite or incremental synchronization. To migrate a newer snapshot,
prepare a fresh isolated target and repeat the checks.

## Runtime and recovery checks

- PostgreSQL uses bigint and double precision. Text uses C collation and
  management zone names have an ASCII case-insensitive unique index.
  The partial observation index uses raw temporal text. A consumer must
  parse timestamp offsets for chronological comparisons.
- Before switching writes, provide a least-privilege server role, test
  tenant access, login, portal mutations, ingest, processing and recovery
  against the PostgreSQL backend. Never point a SQLite-only appliance at a
  PostgreSQL URL. Verify snapshot parity before permitting any new writes.
- Until writes move, SQLite remains the rollback authority. After new
  PostgreSQL writes, restoring an old SQLite backup loses those changes.
  Recover the matching PostgreSQL dump, object versions and artifacts into
  an isolated target before resuming service.
- Run `AGBOT_TEST_IMAGE=agbot:$(git rev-parse HEAD) python3 -B scripts/test-appliance-migration.py`
  with the matching local appliance image and Docker. Tests seed only a
  disposable offline appliance and an isolated loopback PostGIS database.
  They cover dry-run rollback, retry protection, row fidelity, indexes,
  identity high water marks, foreign keys, ownership invalidation, public
  access denial, stdin import and a dump/restore verified against SQLite.
