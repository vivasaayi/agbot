# geo_hub

Axum service for ingesting scene metadata and serving geospatial products to clients like `geo_viewer`.

See the [GIS runtime guide](../docs/ops/gis-runtime.md) for worker configuration,
raster and history access, [PostGIS migration](../docs/ops/postgis.md) and
[sensor validation](../docs/ops/sensor-validation.md).

## Current status

- ✅ Health endpoints: `/health`, `/ready`
- ✅ Scene listing endpoint: `GET /api/scenes`
- ✅ Product endpoint: `GET /api/scenes/:scene_id/products/:kind`
- ✅ File-backed serving from `data_root/scenes/<scene_id>/products/<kind>/`
- ✅ Fallback generation for supported derived products (currently `ndvi`)

## GIS architecture

See the [architecture review](../docs/reviews/gis-architecture.md) for client
and service boundaries, remaining release gates and the storage transition.

Raw `POST /api/catalog/products` is limited to unlocked local or simulation
servers. Live and session-required deployments reject raw drafts with HTTP 403
after authentication. For new unscoped sidecars, a trusted operator can run
`geo_hub catalog register <dir> --farm-id <existing-farm-id>`.
The importer rejects missing farms, explicit field assignments and conflicting
farm assignments. Content IDs stay unchanged. Reimporting an existing product
cannot move it to a new owner. Audit previously imported unassigned records
separately. The original command without a farm retains the producer scope.
Signed-in users can see products belonging to their fields or farms.

## Running

From the repository root, use Node 24 and the appliance Rust toolchain (1.93.1).
Build the [field workspace](atlas/README.md) once before local use and repeat
after updating frontend sources. The Docker appliance builds it automatically.

```bash
bash scripts/test atlas
cargo run -p geo_hub
```

Useful environment overrides:

- `GEO_HUB__BIND_ADDRESS=127.0.0.1:8080`
- `GEO_HUB__DATA_ROOT=/absolute/path/to/data/geo_hub`
- `GEO_HUB__DATABASE_URL=sqlite://geo_hub.db?mode=rwc`
- `GEO_HUB__TERRAIN__COMPILER_PATH=/absolute/path/to/agbot_terrain_compile`

## Database upgrades and sample data

Startup applies SQLite schema migrations using `PRAGMA user_version`. The current
schema baseline is version 1. Use the configured installation database for CLI
commands as well as the server through `GEO_HUB__DATABASE_URL`.

To apply the schema steps explicitly and print the resulting version:

```bash
cargo run -p geo_hub -- migrate
```

To add a labelled sample farm and California field to an existing local account:

```bash
cargo run -p geo_hub -- seed-demo
```

This uses the organization in `GEO_HUB__BOOTSTRAP__ORG_ID` (default `org-local`).
It can be rerun and preserves existing records. The field ID is `field-demo`.
Its boundary covers longitude -119.425 to -119.415 and latitude 36.775 to 36.785,
matching the live Landsat browsing example. Crop is left unspecified. Satellite
derivation requests can use `field_id: "field-demo"` and `season_id: "2025"` to
make downloaded observations available in the farmer portal.

`GEO_HUB__BOOTSTRAP__SEED_DEMO=true` also adds sample records during first-account
bootstrap. For an existing installation, use the explicit command above.
Sample seeding creates farm and field records. Imagery is populated by the
satellite processing path and retains its actual source acquisition date.

Use `geo_hub backup <file>` for a consistent database snapshot and keep the
configured data directory with that snapshot. Run `geo_hub restore <file>` while
the server is stopped when restoring a database.

## Elevation to simulator terrain

Provider DEM/DSM files enter the same catalog and GIS path as satellite
imagery. List the supported source profiles and ingest a server-local
GeoTIFF/COG:

```bash
curl "http://127.0.0.1:8080/api/ingest/elevation/sources"

curl -X POST "http://127.0.0.1:8080/api/ingest/elevation" \
  -H "content-type: application/json" \
  -d '{
    "profile_id": "copernicus_dem_glo30",
    "scene_id": "cop-dem-example",
    "artifact_path": "/absolute/path/to/cop-dem.tif",
    "acquired_at": "2026-07-01T00:00:00Z"
  }'
```

The ingest response contains the L1 elevation product ID and GIS tile URL.
After building `flight_sim_cpp`, derive the traceable L3 simulator package:

```bash
curl -X POST "http://127.0.0.1:8080/api/terrain/derive" \
  -H "content-type: application/json" \
  -d '{
    "elevation_product_id": "<L1 product ID>",
    "resolution": 256,
    "target_gsd_m": 30,
    "expected_vertical_datum": "EGM2008",
    "seed": 7
  }'
```

The result is a cataloged `sim_terrain_package` backed by `.agbworld`,
`.agbscn`, and validation artifacts. The first bridge accepts EPSG:4326
elevation only and rejects missing, changed, or datum-mismatched source
evidence.

## File-backed contract for quick local testing

Place product files here:

```text
<data_root>/
  scenes/
    <scene_id>/
      products/
        ndvi/
          output.png
```

Then request:

```bash
curl -i "http://127.0.0.1:8080/api/scenes/<scene_id>/products/ndvi"
```

If a local file is missing, `geo_hub` attempts to generate the product from ingested scene metadata when available.

## Boundary import strategy

`geo_hub` uses a native Rust shapefile reader for field-boundary import. The current strategy is deliberate:

- no GDAL/OGR system dependency in the default path
- import from a local `.shp` file path via `POST /api/fields/import/shapefile`
- only polygon shapefiles are accepted
- only single-ring field boundaries are accepted
- coordinates must already be geographic lon/lat in `EPSG:4326`

Example request:

```bash
curl -X POST "http://127.0.0.1:8080/api/fields/import/shapefile" \
  -H "content-type: application/json" \
  -d '{
    "path": "/absolute/path/to/field_boundary.shp",
    "name_prefix": "North 80",
    "crop": "corn",
    "season": "2026"
  }'
```

Current limits:

- multipart polygons and holes are rejected with a `400`
- projected shapefiles are rejected; reproject to `EPSG:4326` first
- DBF attribute mapping is not implemented yet; naming comes from the request or file stem

## KML decision

KML is intentionally deferred. GeoJSON and polygon shapefiles cover the initial advisor workflow, and KML would add another import surface before the farm and recommendation workflows are fully stabilized.

## Protected GIS operations

Live mode requires authentication on private routes even when the session flag
is unset. In live or session-required deployments, use the configured admin
bearer credential for global lineage lists, audit entries, raw ingestion,
terrain compilation and CHIRPS, JRC, Sentinel-1 and landcover registration.
Without a configured administrator credential these operations are disabled.
Never put this credential in a browser client. The public ingestion probe
omits scene error details.

Portal accounts can list sources linked to their own visible products.
Provider configuration is withheld. Product lineage and trace reads return
404 if the requested product or any ancestor lacks visible catalog evidence.
This also hides non-product traces until their own ownership links are defined.
See [offline recovery](../docs/ops/gis-recovery.md) for the paired backup procedure.
