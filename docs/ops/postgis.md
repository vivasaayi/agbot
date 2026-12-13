# Field and catalog projection

SQLite remains authoritative for appliance writes and access decisions. The independent [hosted NDVI catalog](raster-authority.md) owns its own publications. This full-snapshot
import maintains a separate PostGIS read model for spatial searches. It copies
field geometry, product metadata needed to locate hits and random revision
identifiers for each organization and layer. It
excludes raster bytes, paths, accounts, session tokens and provider configuration.

## Prerequisites

- Use a dedicated database per environment with no public port. Run the migration
  from a trusted host with Python 3.9+, PostgreSQL client tools and a private
  libpq service definition. The disposable tests use PostgreSQL 17 and PostGIS 3.5.
- Reserve schema `agbot` and role `agbot_reader`. First use requires an owner
  that can create the schema, install PostGIS in `public` and create the
  NOLOGIN reader role, or a DBA can provision the extension and role in advance.
  The owner must be able to `SET ROLE agbot_reader` to verify tenant parity.
  Keep untrusted writers out of `public`. Later imports use the same schema owner.
- Use an encrypted working directory and temporary storage. Keep the named service
  and passfile outside source control with owner-only permissions and TLS
  verification for remote hosts. Do not put a connection URL or password in
  shell arguments. Use a separate login with only membership in `agbot_reader`
  for Geo Hub. Never grant schema ownership, superuser or BYPASSRLS to this login.
- Upgrade the appliance to SQLite schema 5 with `geo_hub migrate` before
  taking the initial projection backup. The upgrade seeds existing organizations
  and records changes to field geometry, ownership, farm references, product
  bounds and publication state in the same transaction as each write.
- Preserve a verified previous snapshot and a database backup before upgrading.
  A complete, standalone SQLite file from `geo_hub backup` or the
  [paired backup](gis-recovery.md) is required. Keep that file immutable.
  Only the conditional sync command below accepts a running database.

## Refresh and verify

Run the first command for validation and rollback. After comparing field,
product and organization counts to the source inventory, use the second
command to publish to the dedicated target. The service name below is an example.

```sh
python3 scripts/postgis_projection.py /private/snapshot.db --service agbot_worktree_writer
python3 scripts/postgis_projection.py /private/snapshot.db --service agbot_worktree_writer --apply
```

The importer acquires a transaction lock, reconciles the entire projection
including deletions, and checks spatial results for every organization under
the actual reader role. It rejects invalid geometry, unknown field ownership,
empty field inventories and incomplete geographic bounding boxes. Fields accept
WGS84 GeoJSON Polygon or MultiPolygon and the native EPSG:4326 vertex format.
Products follow field ownership first, then farm ownership only when no field
is assigned. Missing or unassigned owners are excluded. Geographic bounds
follow the STAC catalog convention, including unlabeled longitude and latitude.
Absent or projected bounds yield a null footprint and no spatial hits.

A failed SQL check rolls the transaction back. Verify the last committed state as
the migration owner, especially after a transport timeout or interrupted command.

```sql
SELECT generation, refreshed_at, field_count, product_count
FROM agbot.refresh_state;
```

A successful apply increments the generation even for an identical snapshot.
To undo a committed refresh, rerun the verified previous snapshot with
`--apply`. Keep imports serialized in generation order. The transaction lock
prevents simultaneous writes but cannot tell an older snapshot from an intentional
rollback. Budget disk for the complete staged import, MVCC versions and WAL.
Monitor autovacuum, refresh duration and query latency at deployment scale.

## Conditional synchronization

After initializing the target, run one pass from the appliance host with
the dedicated writer credential. Use the absolute path of the live source
for this command only. Keep the writer credential outside the HTTP service.

```sh
python3 scripts/postgis_projection.py /private/geo_hub.db --service agbot_worktree_writer --sync --apply
```

This command is suitable for an external scheduler. It exits after one pass.
No schedule is installed. Choose a cadence based on observed refresh duration
and acceptable spatial search downtime. Log exit status and duration. Alert on
failures and persistent HTTP 409 responses. A change made while a snapshot
is being processed requires another pass.

The probe compares a source identifier and change marker. Unchanged passes
skip snapshot creation. A changed pass opens SQLite read-only and uses
`VACUUM INTO` in a private temporary directory. Budget for a full database
copy, the serialized transfer and WAL growth while the snapshot runs. Use
encrypted temporary storage. The five-minute snapshot deadline is checked
by SQLite's progress handler. The import replaces the full read model,
including final deletions when no fields remain. It rejects a different
source identifier or an intervening committed generation. Retry the sync
after a competing job finishes. Manual imports can deliberately restore an
older state from the same lineage. Stop the scheduler before rollback.

Cloned databases retain the source identifier. Always separate credentials
and target databases by environment. A source restored from before schema 5
needs a fresh dedicated target after migration. To upgrade an older projection,
apply a full schema 5 snapshot before enabling the new API reader.

## Access and freshness

The service must set `agbot.org` transaction-locally from the authenticated
organization using a bound parameter with `set_config('agbot.org', $1, true)`.
Use the restricted reader role. Never give clients direct SQL access because
a database session can set its own custom setting. A missing organization
returns no rows. Recheck hit ownership in SQLite before returning data,
especially after reassignment. The service reads the layer revision and IDs in one
repeatable-read PostgreSQL transaction. It compares the revision and verifies
hit ownership in a single SQLite transaction. Even a page with zero results
must pass. An edit to a boundary alone leaves the product layer available.
A field transfer invalidates both layers for both owners. A failed write or
rollback leaves the matching revision unchanged.

## Local checks

`bash scripts/test postgis` uses disposable, network-isolated Docker databases.
It checks overlapping tenants, read-only access, a repeated refresh, removals,
multipart boundaries, dry-run rollback and recovery after invalid geometry.
`python3 scripts/postgis_rehearsal.py /private/snapshot.db` runs the same
import transaction on a standalone snapshot and rolls back in an ephemeral
container. Neither command points at a deployed environment. The application's
database and artifact volumes remain unchanged.

## Geo Hub query contract

Configure `GEO_HUB__STORAGE__POSTGIS_URL_FILE` with the path of a read-only
secret file containing the restricted PostgreSQL connection URI. Restart the
service to rotate the file. Connections are lazy, with a six-connection pool,
a four-second acquisition timeout and a five-second query timeout. A configured
file alone does not prove the projection is healthy. Verify a known result
with a portal session before directing clients to this route.

`GET /api/spatial/search?layer=fields&bbox=-94,41,-92,43&limit=100` returns
`ids` and `next_after`. Use `layer=products` for the raster footprint index.
Supply the unchanged filters and URL-encode the last cursor as `after`.
Bounds use west, south, east and north in degrees. Split dateline crossings
into two requests. Limits range from 1 to 500. Queries require portal
authentication even on an unlocked development instance.

The importer includes only registered and published products. A product
with no geographic footprint cannot match a spatial search. Authentication
runs before the index query. Geo Hub repeats the ownership and product status
checks against SQLite. HTTP 409 means a stale layer or
a failed visibility check. Synchronize and restart pagination from the first
page. HTTP 503 means the projection is disabled or unavailable. Do not reuse
cursors across refreshes. The other catalog and STAC endpoints still read SQLite.

Run `python3 -B scripts/test-spatial-api.py` with Docker and the Rust toolchain
to exercise a disposable instance using a temporary loopback port. The test
covers a real Geo Hub backup, both layers, two identities, stale empty results,
new products, ownership changes and fresh results after synchronization.
