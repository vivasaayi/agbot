# GIS delivery and verification

The new database objects and routes supplement the appliance. Keep the SQLite
database, artifact storage and projection in the same environment. Follow the
[recovery procedure](gis-recovery.md) before an upgrade. The first startup
adds the version 4 entity/time/metric/source index, version 5 spatial revision tracking and the version 6 drone session ledger. Allow for its build time and
free space. Run [the PostGIS import and ownership checks](postgis.md) on a
standalone backup. No production image promotion is part of this change.

## Release paths

- For new hosted NDVI products use the [PostGIS publication and worker guide](raster-authority.md). For existing fields and products use the [snapshot projection](postgis.md). These paths have separate schemas and ownership rules.
- Verify the [appliance backup](gis-recovery.md) and [hosted raster archive](raster-recovery.md) before migrating. Both commands rehearse a restore. Complete the staging checks on the intended VPS before promotion.
- The [Atlas inspector](../../geo_hub/atlas/README.md) supports playback, comparison, zone overlays and local scan inspection. The farmer portal supports a selectable 12-month UTC window with prior-year comparison, CSV download, scoped alerts and a scouting activity draft. Missing months remain gaps. Select all history for earlier years.

## Vegetation screening

Geo Hub screens the latest eligible NDVI against the preceding 60 days for
the same selection. It excludes future UTC dates, nonfinite values and values
outside [-1, 1], then takes one median per observed day. A sample older than
21 days is stale. Fewer than three prior days gives insufficient evidence.
Otherwise, the baseline is the median of prior daily values. Flag a decline
or increase only beyond the larger of 0.10 NDVI and three times the median
absolute deviation scaled by 1.4826. These are initial scouting thresholds.
They have no field calibration or causal interpretation.

Sampling support counts distinct days including the latest. Four to five is
limited, six to nine is moderate and ten or more is high. This describes
sample density only. A change can reflect weather, crop stage, harvest or
imagery quality. Inspect the imagery and record field observations.

The field summary screens `sat.ndvi.mean` when there is a single series or
all source alignment fits are available. Use a source filter when sensors
cannot be aligned. Pixel and zone screens require a complete result within
one page. They group known source IDs and native grids separately. Zone means
require 80% valid coverage. Narrow the date range or source for longer histories.
Selecting an older playback frame does not move the screening window end.
Trend charts and exports continue across pages.

## Data access

- The catalog XYZ renderer reads native TIFF chunks containing requested pixel centers. An RGB layer with no explicit stretch scans chunks once to determine the scene-wide range and caches it by product ID. Explicit stretch avoids that scan. Four renders can run at once per process. Writes publish by same-directory rename. A stripe lock coalesces duplicate misses. Use tiled TIFFs with modest chunk sizes because a single-strip file can still require decoding a whole band. Keep product IDs immutable and invalidate the cache if replacing files in place. See the shared cache limits below.
- Use `/api/time-series/points?entity_ref=field:FIELD_ID&limit=250` with the current session. Pass `next_cursor` as the URL-encoded `cursor` on the same query to continue until null. The response contains `items`. A page can include 1–1000 points. Existing requests without either parameter receive the original array up to 10,000 points and HTTP 422 above that threshold. The order is timestamp, metric and source reference. Use consistent UTC timestamps.
- Field observations at `/api/portal/fields/:field_id/observations` return at most 32 products. GET takes latitude and longitude. POST takes a closed zone ring. Prefer `next_cursor` over numeric offsets to avoid shifting older pages when new imagery arrives. Reset the cursor when any filter, location or geometry changes. Pagination is a continuing ordered read, not a frozen snapshot.
- Fusion v1 groups valid observations by sensor, pixel size and grid. Only aligned pairs on three or more independent UTC dates can receive an offset. The fit uses daily medians and leave-one-date-out validation. It requires improvement or identical paired readings. Areas need at least 80% usable pixels. The response identifies contributing products. Atlas uses the server result for one page and recomputes a joint fit for combined pages. Exports distinguish the engine. Keep raw observations for independent verification. [Physical validation](sensor-validation.md) additionally requires calibrated field data.

## Tile cache capacity

Use `GEO_HUB__STORAGE__TILE_CACHE_BYTES` to set the maximum retained payload
size per appliance. The default is 536870912 bytes (512 MiB) and 100,000 files,
whichever is reached first. Zero bypasses the cache and leaves existing files
untouched. Reserve additional space for directory entries, allocation rounding,
temporary files and source rasters. Each instance needs a private data root.

On the first cache lookup, the server inventories existing managed PNGs and
RGB stretch records under `tile_cache/catalog` and `tile_cache/scene`. This can
delay the first response on a large existing volume. It trims the oldest writes
first and evicts before publishing new entries. Reads do not update file times.
The cache never needs to be restored with source data. A failed write or a
tile larger than the budget still permits an in-memory response. Check logs
for scan and write failures if storage does not converge to the target.

Older scene-local caches under `scenes/<id>/tile_cache` are no longer read or
updated. Inventory those separately during maintenance. Automatic eviction
does not descend into source scene directories.

## Workers

Set `GEO_HUB__PIPELINE__ENABLED=true` and `GEO_HUB__PIPELINE__CONCURRENCY=3`
to run one scheduling lane plus two local processing lanes. The default is
one lane and the maximum is eight. Each claim atomically checks for running
jobs on the same field. A job without a field is exclusive. Only the scheduler
claims discovery, backfill and derive jobs and applies provider delays. Local
lanes process rollups and application work. Increase gradually while checking
queue age, active jobs, memory, I/O and upstream throttling. Use one active
worker process per SQLite database on a local filesystem with working locks.
The lock file next to the database may remain after shutdown. Do not remove
it while running. Multi-host leases and distributed scheduling remain outside
this implementation.

Application runs, findings and lineage commit in one transaction. A scoped
run rejects inputs from another field. Alert evaluation and queue status
updates remain separate, so a crash can still cause work to be retried.

The `--worker-recovery` check starts a disposable three-lane Geo Hub in
simulation with 80,000 synthetic observations across four fields. It kills
only the test process after observing three simultaneous claims. On restart
it verifies that two interrupted jobs retry, the exhausted job stays dead,
same-field jobs never overlap and each run retains its own inputs. It also
forces a run insert failure and checks for orphan findings and lineage.
Five consecutive local runs passed, followed by a combined run with history,
drone recovery and live weather checks. This exercises a process crash on
one host. It does not test storage loss or multi-host failover.

## Weather

A field pin offers an explicit hourly forecast request. The server sends the
coordinates to [Open-Meteo](https://open-meteo.com/en/docs) after checking
field ownership and location. No farm ID or session credential is sent to the
provider. The public API is used here. Review [provider plans](https://open-meteo.com/en/pricing)
and arrange the appropriate commercial endpoint and credentials before
commercial use. The current adapter uses the public endpoint only.

POST `/api/weather/forecasts/pull` with `field_id`, `latitude`, `longitude`
and `provider` set to `open-meteo`. Omit timestamps. The adapter requests 24
hourly values, validates UTC and units, and rejects missing readings or stale
responses. A failed fetch records an error and returns 502. Forecast and
time-series writes share a transaction. A forecast is a model estimate for
the surrounding area. It does not certify measured field conditions.

## Local acceptance

Run from the repository root. Keep every test isolated from deployed services.
The browser checks require Playwright Chromium and the Atlas build. The live
weather flag sends a synthetic Iowa point to the provider. Omit it for the
standard simulation run.

```sh
cargo check --locked
cargo test --locked -p geo_hub --lib --tests --no-fail-fast
bash scripts/test ui
bash scripts/test atlas
bash scripts/test recovery
bash scripts/test postgis
# After installing the dependencies in raster-authority.md
bash scripts/test raster
python3 -B scripts/test-spatial-api.py
cargo build --locked -p geo_hub --bin geo_hub
python3 -B scripts/test-gis-services.py --worker-recovery
python3 -B scripts/test-gis-services.py --history-load
python3 -B scripts/test-gis-services.py --live-weather
cargo test --locked -p geo_hub --test management_zones live_forecast_reaches_owned_time_series -- --ignored
AGBOT_LIVE_WEATHER=1 RUNTIME_MODE=SIMULATION bash scripts/verify-e2e.sh
```

Run the [sensor checks](sensor-validation.md) separately with the documented
raster dependencies. Keep test evidence and production measurements separate.

### Local capacity evidence

The workspace browser test applies a 64 KiB tile budget. It checks retained
payload sizes before and after restoring the catalog without its cache, then
compares the regenerated tile bytes. The source data comes from the simulator.

The history load check uses four authenticated HTTP readers against a disposable
Hub and a SQLite writer committing 200 newer points in 50 transactions.
It rejects cross-tenant access and oversized legacy reads, then verifies 100,000
ordered readings on four fields in 400 pages with a fixed end date. Page
boundaries split same-time sensor readings. One local debug run on macOS
recorded 7.04 ms median, 9.89 ms p95 and 31.84 ms maximum for loopback requests
including JSON decoding. Repeat on intended hardware with representative
field counts and concurrent ingestion before setting service targets.
