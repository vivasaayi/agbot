# Hosted NDVI publication and edge indexing

PostGIS owns publication status, lease ownership, geometry, statistics and the
pinned object version for assets ingested through this path. S3 owns the bytes.
Geo Hub uses the local field registry for current access and a local index for
tiles, pixel history and reporting. The existing [snapshot projection](postgis.md)
can be refreshed independently. Existing ingestion routes still write to the
appliance. Enabling this path does not migrate users, farms, legacy products
or local jobs, switch traffic or install a schedule.

## Provision one environment

Use an isolated Python environment on a trusted worker or operations host.
Use supported Python 3.11 and install the direct dependencies with
`python -m pip install -r scripts/requirements-raster.txt`. Local acceptance
used Python 3.9.6, which emitted a boto3 deprecation warning. Capture a reviewed,
platform-specific lock before deploying. Build Geo Hub from the same revision.

Use a private PostGIS database per environment and distinct service logins.
Install once as the database owner in a dedicated cluster. The migration creates
cluster-wide NOLOGIN roles. Reserve the schema and role names, keep untrusted
writers out of public, and grant no schema ownership or BYPASSRLS to runtime users.
Use private libpq service files and passfiles with TLS verification. The examples
use logical service names. Keep credentials and connection URLs out of arguments.

```sh
PGSERVICE=gis_owner psql -X -v ON_ERROR_STOP=1 -f scripts/raster_authority.sql
```

| Membership | Database access | Object storage access |
| --- | --- | --- |
| raster_loader | Enqueue, read own tenant | Check versioning and put encrypted objects |
| raster_worker | Claim and finish own tenant jobs | Get pinned versions |
| raster_edge | Read own tenant's ready assets | Get pinned versions |
| agbot_reader | Geo Hub metadata only, tenant set by authenticated server | None |

Give each loader, worker and edge login one row in `raster.principals(login,org_id)`.
The database uses the session login. Never share a pool between tenants or use
a server login for clients. Geo Hub alone sets the reader's tenant within each
transaction. Configure `GEO_HUB__STORAGE__POSTGIS_URL_FILE` on Geo Hub to point to
a private read-only file containing the reader URI. The shared appliance Compose
files do not supply this secret. Provision it through the environment's private
runtime configuration before enabling hosted search.

Require versioning, encrypted transport, encryption at rest, independent
replication and retention of noncurrent versions. Restrict each writer and
reader to the assigned bucket and `ndvi/<SHA-256 of UTF-8 org_id>/` prefix.
Keep loader, worker and edge object permissions separate. Use the provider's
credential chain and region, and set `AWS_ENDPOINT_URL_S3` for a compatible
service. Never enable public reads.

## Rehearse, publish and verify

Use the [paired backup](gis-recovery.md) and its restored, read-only imagery.
Mount absolute paths exactly as recorded. Only owned L2 NDVI products in
registered or published state qualify. The dry run checks image contents and
any recorded checksums without uploading. Pass the same snapshot with
`--apply` after inventory review. Application is resumable per product.
An existing immutable ID with mismatched data aborts the run. Compare
the final list of IDs and statuses, since a count includes identical replays.

```sh
PGSERVICE=gis_load python3 -B scripts/raster_authority.py migrate "$BUCKET" "$SNAPSHOT" "$DATA_ROOT"
PGSERVICE=gis_load python3 -B scripts/raster_authority.py migrate "$BUCKET" "$SNAPSHOT" "$DATA_ROOT" --apply
PGSERVICE=gis_load python3 -B scripts/raster_authority.py enqueue "$BUCKET" "$TIFF" "$FIELD" "$PRODUCT" "$ACQUIRED_UTC" --source "$SOURCE_ID" --gsd "$METRES_PER_PIXEL"
PGSERVICE=gis_worker python3 -B scripts/raster_authority.py worker --once
```

Use real source and pixel size metadata, or omit the optional flags if unknown.
Input is north-up, single-band, unscaled NDVI in WGS84 geographic or WGS84 UTM.
Use internal nodata, no external masks or sidecars. Supply a timestamp with offset.
The worker limits each input to 4 GiB, 500 million pixels and 4,194,304 samples
per block. Footprints are WGS84 envelopes. Whole-image means are distinct from
the field statistics computed during edge indexing.

Run the worker without `--once` under a supervisor on each host. PostgreSQL
leases expire after 15 minutes. A worker with an expired token cannot publish.
Keep processing within the lease, including network time. Storage failures
retry after one minute. The third failed attempt or invalid input leaves
a dead job. Monitor the oldest queue age, attempts, expired leases and failures.
Investigate dead jobs against provenance and issue corrected data under a new ID.
An object upload interrupted before the database insert can leave an unreferenced
version. Reconcile versions against all retained backups before any deletion.

Check authenticated `GET /api/spatial/search?layer=rasters&field_id=FIELD&bbox=W,S,E,N`.
The response includes IDs, footprint, acquisition, raster mean, valid fraction
and a pagination cursor. It omits object credentials and keys.

To populate a separate edge that already has the owned field, use an owner-only
cache under Geo Hub's data root. Run on the host where the recorded absolute
path is visible to Geo Hub. The edge limit is 25 million pixels because the
shared field reducer reads a full band. Choose field-sized inputs. The importer
rechecks ownership and boundary, then atomically publishes the local product
and five statistics. It refuses conflicting local products. It does not replace
legacy products already on the source appliance or propagate later revocations.
Keep edge data private and remove or quarantine obsolete replicas before
transferring fields.

```sh
umask 077
mkdir -p "$DATA_ROOT/hosted"
PGSERVICE=gis_edge python3 -B scripts/raster_edge.py "$PRODUCT" "$EDGE_DB" "$DATA_ROOT/hosted" "$HUB_BINARY"
```

Verify a known point, a tile and the field summary with the correct organization.
Confirm another organization cannot access them. Rehearse [PostGIS recovery](raster-recovery.md)
and restore the original edge separately. For rollback, stop upload and worker
processes, preserve the object versions and archive, and keep the original
appliance serving until the candidate passes these checks. No live cutover
is part of the rehearsal.

## Repeatable local verification

Install `moto[s3]==5.1.22` only for tests. Docker, Cargo and a test Python
environment are required. From the repository root run `bash scripts/test raster`.
This exercises the Rust HTTP handlers, a versioned S3 test double, two separate
worker processes over loopback with disposable RustFS and PostGIS, interrupted
leases, restricted roles, migration and a dump/restore drill. All database and
object credentials for these tests are temporary. The network test runs on one
host. Validate provider policy, cross-host latency, service restarts, external
replicas and the actual VPS separately.
