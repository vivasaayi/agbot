# Agricultural intelligence platform architecture review

Reviewed December 12, 2026. Baseline `c91ae6d` and the accompanying hardening changes.

**Decision — hold public production rollout.** The existing Rust service and Atlas can support an isolated pilot after staging acceptance. The diagram is a target. A working satellite workflow does not validate the other data sources or the proposed storage architecture.

## What ships and how to close the gaps

| Diagram area | Evidence in this checkout | Remaining acceptance gate |
| --- | --- | --- |
| Farmer Portal | `geo_hub/web/portal` uses Leaflet. Field setup, monitoring, activities, reports, Atlas and an explicit public point handoff exist. | Follow an actual field through season changes, clouds and fallow periods. Distinguish stale, missing and rejected observations. Link ground evidence before making individual plant claims. |
| Professional GIS | React, TypeScript and MapLibre in `geo_hub/atlas` serve pixel and zone history, swipe, change and statistical fusion. The older Leaflet workspace still owns advisor tools. The installed Rust viewer uses Bevy. | Port annotations, recommendations, sharing and report workflows to Atlas with equivalent tests before retiring the older UI. Keep the native viewer separate from the C++ simulator. |
| Public Explorer | `web/explorer` uses Leaflet, public archive search and tiles plus Geo Hub point sampling. `/browse` is a separate STAC client. | Show source and QA distinctions consistently. Keep archive requests free of credentials and private metadata. A public result must never imply a locally accepted product. |
| Shared GIS client SDK | `web/gis/client.mjs` shares coordinate parsing, pin and workspace links, tile template construction and origin-aware authorization across web surfaces. | Centralize typed layer metadata, filters, units, legends and errors. Add deck.gl for a measured dense overlay need and Three.js for a georeferenced 3D use case. Neither is part of the current Atlas renderer. |
| Rust GIS API | Axum routes in `geo_hub/src/server.rs` run together. Session middleware and resource checks cover named farm, field, scene and device paths. | Prove role and ownership enforcement for **every** write, background operation and list, especially local-file ingestion, marketplace, source registry and provenance. Validate logs and revoke sessions on a staged build. |
| Spatial API | Field boundaries, GeoJSON, saved zones, STAC and linked scenes exist. Zone writes validate geometry and versions. | Test large polygons, coordinate transformations, concurrent ownership changes and indexed intersection queries at target volume. |
| Tile server | Native-grid numeric subtraction precedes colorization. XYZ products have different semantics from scene-local image tiles. Private catalog and change responses use no-store. | Bound full-band reads in the regular catalog tiler, verify all artifact paths and RGB bands, and test simultaneous tile requests with large scenes and the configured rate limit. |
| Temporal API | Field metrics, raw points, per-pixel and zone observations, dates, QA gaps and source IDs exist. | Unify date/coverage rules, add stable cursors under concurrent ingest and benchmark multi-season histories. |
| Analytics API | Field harmonization runs in Rust. Local pixel and zone statistical adjustment runs in the Atlas client with matching grids and held-out error checks. | Make the versioned local estimator available in Rust to every client, verify numerical parity, and validate against independent measurements. Physical calibration remains unproven. |
| PostGIS | **Missing.** `geo_hub/src/db.rs` opens SQLx SQLite pools in WAL mode. The deployment credential variable name does not establish a PostgreSQL backend. | Rehearse a separate PostGIS import with SRIDs, GiST indexes and organization isolation. Compare geometry, counts, permissions and query results. Rehearse restore and rollback before switching traffic. |
| Raster storage | Local files, GeoTIFFs, external COG reads, lineage and disk tile cache. Compose persists database and artifact volumes separately. | Test consistent restore of both volumes, missing assets, checksum mismatch and retention. Benchmark remote storage before moving accepted artifacts. |
| Time series storage | SQLite `time_series_points` plus catalog-backed raster sampling. There is no dedicated time-series service. | Measure read/write contention, retention and query latency with the intended farm count. Choose partitioning and rollups from those measurements. |
| Processing and QA workers | A serial in-process worker drains SQLite jobs, recovers orphaned work, schedules subscriptions, derives products and runs downstream applications. | Prove lease recovery, retries, duplicate suppression and backpressure before running multiple replicas. Check confidence and QA on every publication path. |
| Satellites | Landsat, Sentinel-2, HLS and MODIS have distinct ingestion paths. The browser test uses fixture bands. | Repeat credentialed and live provider checks with known ground references, cloud masks and provider outages. |
| Drones | `shared/src/drone_ingest.rs` and `geo_hub/src/ingest_contract.rs` validate manifests and register L0 captures. A nonempty checksum alone cannot prove file integrity. | Bind captures to a verified owner, verify bytes, camera metadata, panels, band alignment, ground control and orthomosaic accuracy on the intended DJI camera. |
| LiDAR | `lidar_mapper` produces maps and catalog sidecars. Trusted farm assignment permits signed-in access to newly imported products. | Compare real scans against surveyed control, include vertical datum and uncertainty, and test point-cloud rendering at field scale. |
| IoT and weather | Soil device registration, calibration references, readings and rejections exist. Weather pulls implement sample and failure fixtures only. | Connect a real forecast provider, verify units, station distance, timestamps and outages. Validate probe calibration and missing data before generating combined advice. |

## Behavior changes for operators

- Assign new unscoped LiDAR sidecars with `geo_hub catalog register <dir> --farm-id <existing-farm-id>`. Signed-in catalog and STAC readers no longer see unassigned records. Reimporting an existing ID cannot transfer it. Preserve the original records until ownership has been verified.
- Move producers that use raw HTTP product registration to a trusted import path before upgrading. Live or session-required servers reject direct drafts because a field login does not authorize references to server files. The same environments reject synthetic weather pulls. An absent forecast is expected until a provider is configured and implemented.
- Treat unlocked development mode as trusted and isolated. Anonymous requests there can access unassigned records. Never expose that mode as a public API.

## Release sequence

1. **P0 — isolation and data integrity.** Enforce ownership at every input and read boundary, including body-supplied IDs and file references. Inventory older unassigned artifacts and verify ownership before exposing them. Exercise two unrelated organizations across all interfaces, including cached and revoked sessions.
2. **P0 — recovery and evidence.** Restore the database and matching artifacts on an isolated host. Compare lineage, coverage, pixel values and alerts. Verify real provider availability and publish explicit unavailable states for missing sources.
3. **P1 — service parity and scale.** Establish shared layer and analytics contracts, record representative latency and resource use, then rehearse PostGIS, raster storage and worker changes independently against the same acceptance corpus.
4. **P1 — new source acceptance.** Validate each sensor against field references before combining it with the accepted time series. Add dense overlays and 3D once a measured workflow requires them.

## Repeatable evidence

Run `bash scripts/test ui`, `bash scripts/test atlas`, `cargo check --locked`,
`cargo test --locked -p geo_hub --lib --tests` and `bash scripts/verify-e2e.sh`.
The end-to-end script uses disposable SQLite and artifacts, C++ simulation,
LiDAR processing, the real Geo Hub process, browser sign-in and restart, and
the Atlas fixture. None of these commands promotes an image. Record a separate
staging result and rollback evidence against the exact release artifact.

### Local acceptance evidence, December 12

- The two-organization regressions in `geo_hub/tests/management_zones.rs` reproduced cross-organization catalog reads, pipeline visibility and raw publication before the fixes. The tests now verify scoped results and denial of raw writes with no record created.
- The isolated end-to-end run passed 22 C++ tests and exported 428 simulated scans. The browser displayed the imported raster before and after restarting Geo Hub. Field and scouting-note persistence, authenticated Landsat fixture access and backup/restore tests passed. This is local evidence only.
- The workspace check, 323 shared tests, 64 native viewer tests, 11 web tests, 8 Atlas tests, Atlas build and 10 release-integrity checks passed. The build warned about large JavaScript chunks. Measure initial load on a farmer's mobile connection before setting a bundle budget.
- Geo Hub completed 735 tests with zero failures. Three opt-in checks were ignored, covering credentialed USGS access, live Landsat derivation and live Earth Search derivation.

## Follow-up verification after `cff6f9c`

**Public rollout remains on hold.** The following changes advance the isolation,
recovery and spatial storage gates above.

- Live mode enforces private API authentication. Global audit and ingestion operations use the administrator credential. Source discovery omits connection settings and requires a visible linked product. The product inspector rejects incomplete or mixed-ownership traces. This policy hides non-product findings and reports from that inspector. Complete the remaining ownership review of body-supplied IDs, marketplace workflows and file references before broad multi-tenant access.
- The [paired recovery procedure](../ops/gis-recovery.md) verifies the database and local artifact files against a separate receipt before publishing an isolated restore. The hardware-free acceptance run restored 428 simulated scan files, regenerated identical tile bytes without the cache and recovered the scouting note. It also exercised desktop and mobile Atlas workflows. Repeat on an isolated staging host with a measured recovery time and independent backup storage.
- `bash scripts/test postgis` tests two tenants with overlapping boundaries using a temporary Docker database. `python3 scripts/postgis_rehearsal.py /path/to/standalone.db` projects a prepared local snapshot. The acceptance snapshot passed with one field. No production data was used. The tool checks EPSG:4326 polygons, creates a GiST index, compares spatial results by organization under a restricted reader role and rolls back. The pinned amd64 image ran under emulation on this Mac.
- The PostGIS test covers fields only. A trusted service must set the organization from authenticated identity inside each transaction. Never grant clients direct SQL access to select their own identity. The application still runs on SQLite. Catalog, raster and time-series migration, live write parity, performance testing and traffic cutover remain open.

The final workspace check and Geo Hub suite passed with 738 successful tests
and three opt-in live-provider tests ignored. Five recovery tests, two PostGIS
checks, eleven UI tests and ten release-integrity checks passed. The changed-file
secret scan reported no findings and the Atlas production dependency audit
reported no advisories. A Rust dependency advisory scan remains outstanding.
