# PostGIS raster authority recovery drill

Use a dedicated recovery host with Docker and the same Python dependencies
as `scripts/raster_authority.py`. Install PostgreSQL 17 client tools for
the PostgreSQL 17 source. A private libpq service file and passfile should
select the intended environment with TLS verification. Use a backup identity
that can read the entire `raster` schema across row policies. Use separate
short-lived S3 credentials limited to reading the required object versions.

Keep the archive in an encrypted private directory that supports hard links.
Supply a fresh path for each backup. Configure the job to capture stdout in
a separate protected record only on success.

```sh
umask 077
PGSERVICE=agbot_staging_backup python3 -B scripts/raster_recovery.py backup "$ARCHIVE"
```

The job runs `pg_dump` for the raster schema in a consistent snapshot,
restores to a new network-isolated PostGIS container and checks row security
and the empty-tenant reader. It streams all object versions referenced by
the restored database, including pending and failed jobs, and checks the
version, size and SHA-256 of each. An unavailable or damaged version fails
the drill even if a newer version exists. Only a verified archive is
published. Compare the returned inventory with the expected scale of the
source, especially for an empty catalog. Keep the JSON receipt independently
of the archive.

To rehearse after loss of the source database, use the trusted receipt's
`sha256` value. This operation needs no source database access.

```sh
python3 -B scripts/raster_recovery.py drill "$ARCHIVE" "$RECEIPT_SHA256"
```

Only restore trusted archives. The temporary database has a 512 MiB tmpfs
limit including indexes and system tables. Larger catalogs require a larger
isolated target. Account for S3 egress on every full verification. Preserve
previous archives and alert on a nonzero exit. Neither command modifies the
source catalog, starts workers or writes to S3.

This drill verifies pinned bytes against **existing** object versions.
Preserve all referenced versions independently with retention and replication
covering the backup window. Object loss, bucket remapping, login credentials,
group memberships, projected layers and local SQLite data need separate
recovery procedures. See [paired local recovery](gis-recovery.md). Rehearse
login mapping and lease expiry before resuming workers.

Run `python3 -B scripts/test-raster-recovery.py` with Moto installed for a
disposable PostgreSQL dump and restore and a simulated versioned S3 service.
The test removes the source database before the second restore and checks
failure on catalog digest mismatch, archive tampering and deleted versions.
