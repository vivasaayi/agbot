# Field monitoring release review

Reviewed December 12, 2026 against revision `7decc26` plus the local changes.
**Release decision — hold public rollout.** The local web appliance can support
a monitored trial after staging acceptance. The shared Mac integration image
`5aaa991` returned 401 for the public browser configuration endpoint. It predates
the current sign-in flow and cannot establish readiness for this revision.

## What a farmer can do

Sign in at `/portal/`, draw or import a field, and open its detail page. Check
the monitoring status and the date and coverage of the latest accepted layer.
Use the NDVI chart and scouting log for field-wide changes. Tap inside the
field polygon and follow **View pixel history** to inspect a specific location.
The explorer starts with one year of NDVI. Change dates or index and load more
pages before interpreting a long trend. The explorer can work before the
field has a processed layer.

The link carries coordinates in a URL fragment. Opening it sends the selected
location to public mapping and imagery services. The portal does not put farm
identifiers, field names, access codes or notes in the link. The public search
is independent of the field catalog. A public observation is not evidence that
the field worker accepted a product.

## Acceptance by capability

| Capability | Evidence and limits | Required before claiming coverage |
| --- | --- | --- |
| Satellite processing | Live Landsat and Sentinel-2 derivation passed on small areas. The Sentinel reader now uses public HTTPS range requests. | Exercise subscription, discovery, recovery from provider outages and publication on the staging worker. Check against independent reference pixels for each region and sensor. |
| GIS storage and serving | Geo Hub stores catalog and lineage in SQLite and artifacts on disk. The satellite fixture verifies masked NDVI, GeoTIFF output and STAC registration. | Restore both volumes into an isolated server and compare checksums, tiles, lineage and ownership. Measure queue delay, disk growth and tile latency under the intended pilot load. |
| Multispectral drones, later phase | The drone session route registers captures. This establishes ingest only. | Use real calibration targets, band metadata and ground control from the supported camera. Verify alignment, reflectance, mosaics and spatial accuracy before combining drone and satellite readings. |
| GIS clients | Local Chromium verified authenticated workspace and browse requests. The farmer flow opened point history from a mobile field map. | Repeat on staged HTTPS with two accounts. Verify protected tile access, Google linking and logout. Test the native viewer separately on its target hardware. |
| Plant monitoring | The portal connects field imagery, activities, findings, recommendations and reports. A 10–30 m satellite pixel may include many plants or adjacent land. | Link dated scouting evidence, weather, soil measurements and imagery to the same field and season. Validate disagreements and missing observations with growers. Individual plant claims require ground or higher-resolution evidence. |
| Historical sensor fusion | The field series API exposes source observations, merged values and calibration evidence. The point chart plots separate QA-screened observations at native resolutions. | Validate a common spatial footprint and time window, record source IDs, QA and uncertainty, and test paired observations on held-out dates before displaying a fused pixel trend. Preserve gaps and show separate sources if calibration fails. |
| Year-round farmer portal | Mobile acceptance covers onboarding, scouting persistence, point selection and session revocation. | Follow a field across season boundaries, fallow periods and cloudy intervals. Check that delayed or missing observations never produce a healthy-field claim. Confirm recommendations against field references before issuing advice. |

## Verification on the local build

- Rust 1.93.1 matched the deployment Dockerfile. The installed stable compiler
  failed to build locked `sqlx-postgres 0.7.4`. Workspace `cargo check --locked`
  passed with the pinned compiler. The Geo Hub library and selected route,
  worker, product, portal and GIS acceptance tests passed. Credentialed USGS
  verification was excluded.
- Both live tests passed with
  `cargo test --locked -p geo_hub --test satellite_derive --test landsat_remote_derive -- --include-ignored`.
- `bash scripts/test ui`, `python3 scripts/test-release-integrity.py` and
  `bash scripts/test browser` passed. The browser run used a disposable
  loopback server and access-code login. The test checked that the pin and
  NDVI selection reached the explorer. It did not verify a full year of live
  pixel values. The expanded `bash scripts/test integration-smoke` passed on
  that server and failed on the older shared image as described above.
- After the browser run, Geo Hub backed up SQLite and restored it to a fresh
  path. Migration reported schema version 2, SQLite integrity passed, and
  all rows of farms, fields and field activities matched the originals.
  No imagery artifacts were included in this database test.

## Release sequence

1. Build the reviewed revision and run the [deployment checks](../../deploy/README.md)
   on Mac integration and then a target-compatible VPS staging image. Record the
   revision, digest, platform, schema version and previous recovery image.
2. Run the [farmer journey](farmer-day-zero-readiness.md) on a disposable
   installation and perform a restart and a separate restore. Verify that the
   same field, scouting record, product and tile survive. Check that another
   account cannot retrieve them.
3. Review the [Landsat evidence requirements](landsat-production-readiness.md)
   for the pilot region. Keep unvalidated advice out of the pilot. Promote only
   the image that passed staging and keep credentials environment-specific.
