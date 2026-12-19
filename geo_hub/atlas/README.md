# Aruvi Atlas field workspace

Sign in at `/portal/`, open a field and select **Open field workspace**.
The direct path is `/workspace/atlas/?field=<field_id>`. The workspace uses
the existing session, server and data volumes. React and TypeScript handle
the controls. MapLibre draws field boundaries and the server's XYZ rasters
on a grid without sending farm locations to an external basemap provider.

## Field analysis

Choose an index and select a point inside the outline. The acquisition slider
steps between records in chronological order. To compare dates, select one,
choose **Set reference**, then select another and switch between them. The
chart uses elapsed time along its horizontal axis. Select a dot or its row to
view the corresponding raster. Sensor and date filters apply across the
catalog. Use **Load older observations** to extend the chart and slider.

In the farmer portal, tap the field to preview the latest usable local
NDVI reading. **Compare this point in Atlas** opens the same field and
coordinates. **Public archive** remains a separate provider search. The
private link stores the selected coordinates in the URL fragment. Treat
the link as private. Geo Hub checks ownership and field containment when
sampling. Use **Clear** to remove the pin. If a saved point is outside the
current boundary, clear the point and choose another.

## Year-over-year comparison

Select a pixel or draw a zone. **Comparison evidence** lists five annual
30-day windows ending on the calendar anniversary of the newest usable
observation in the filtered history. February 29 clips to February 28 in
non-leap years. Use **Load up to 5 older pages** on a pixel to extend the
sample. A partial history can change the comparison as more pages arrive.

Each annual value is the median of daily medians from the same sensor ID,
grid and resolution. Days are UTC and zone means require 80% usable area.
A window needs two distinct observed days. The change compares the newest
window with the immediately preceding year. Missing years stay empty.
Verify planting dates and crop stage before interpreting a shift.

This workspace uses locally processed products only. It will
have no data until the server has accepted products for that field. A recorded
value describes a sensor footprint, which may extend beyond the boundary.
Product confidence applies to the raster as a whole. The chart preserves
individual observations and does not estimate missing values or calibrate
different sensors to a common spatial footprint.

## Play acquisitions and manage overlays

**Play dates** advances over the currently loaded, filtered acquisitions in
chronological order. Starting on the last acquisition replays from the first.
The interval is the minimum display time after map tiles settle. It does not
represent the elapsed time between observations. Playback stops at the end,
on a map error, when you select a date manually or when the tab is hidden.
Use **Pause** to stop on a particular acquisition.

With **Swipe maps** or **Change map** selected, playback keeps the
reference fixed, skips that acquisition and waits for both maps when
applicable. Comparing a fixed reference requires two other acquisitions to
play. Changing opacity affects imagery on both sides. At zero opacity,
playback is disabled.

**Field outline** toggles the boundary while preserving point selection
inside the field. **Active zones** draws all saved, unarchived zones in blue
on both maps. The current drawing remains independently visible. Select
zones by name in the existing picker. The deck.gl overlay loads on demand.

## Inspect a local LiDAR scan

Choose **Inspect LiDAR** to preview a local `point_cloud.pcd` produced by
`lidar_mapper`. The preview accepts PCD v0.7 ASCII with a single row of XYZ
float triples, up to 8 MiB and 200,000 points. Three.js loads when opening
a supported file. Drag to orbit and zoom with the wheel or a pinch. The
preview uses sensor-local coordinates in metres. Planar scans remain flat.
To place a levelled scan, select a field pin and load **Scan georeference
JSON**. Supply a UTF-8 sidecar of at most 16 KiB. Use the actual SHA-256
of the unmodified PCD file and survey metadata. Example structure

```json
{
  "version": 1, "frame": "local-enu-yaw", "field_id": "plot",
  "acquired_at": "2026-09-01T10:00:00Z", "pcd_sha256": "<64 lowercase hex digits>",
  "origin": [-93.68, 42.03], "ellipsoid_height_m": 120, "yaw_deg": 0
}
```

The origin is WGS84 longitude and latitude. At zero yaw the X, Y and Z
axes point east, north and up. Yaw rotates clockwise in degrees. The
local tangent approximation is limited to 500 m from the origin and
latitudes within 80° of the equator. **Locate scan origin** selects that
point on the map. At an existing pin, the closest eligible horizontal
return within 1 m gives ellipsoidal height. When available, Atlas also
shows the nearest valid drone pixel in the loaded layer within one hour
of the scan. Verify registration and capture times independently.
This comparison cannot establish canopy height or survey accuracy.
Closing the preview releases the scan. Neither file is uploaded.

## Match imagery with weather and soil

Open **Weather and soil correlations** on a sampled pixel or zone. The
authenticated field context endpoint returns up to 366 days ending at the
selected acquisition. It reads stored Open-Meteo forecasts, valid zone
moisture readings and located, unflagged IoT moisture samples. Forecasts
are grouped by request location. A device must belong to the same
organization and field, including the field recorded at ingestion.
If any input scan exceeds 20,000 records, correlation is withheld.

Within the selected imagery sensor, grid and resolution, keep at most
one nearest pair per UTC day per source within one hour. Ignore forecasts
issued after the acquisition or the forecast validity time. Zones need
80% usable coverage. Pearson r is descriptive and requires five paired
days with variation in both series. Review the actual pairs. Field-level
context cannot establish a cause or prove the probe sampled the pixel.

## Prioritize scouting and review the year

Choose **Compare zone health** when no drawing or zone is selected.
Inspect up to eight saved zones at a time. The screen checks the latest
two days of usable NDVI against their respective prior 60-day baselines.
Each needs three earlier days. A decline must exceed the greater of 0.1
and three scaled median absolute deviations. Two declines within 21 days
prioritize scouting. Partial histories over 64 acquisitions are skipped.
Check the evidence before taking action.

On the farmer portal home page choose **Review last 12 months**. Each
group of four fields includes current and previous-year NDVI, field work,
recent alerts and outstanding recommendations. The dashboard labels
missing coverage and limits the activity breakdown to 100 entries.

## Compare acquisitions

Set a reference, then select another record. **Swipe maps** puts the reference
on the left and the selected observation on the right. Drag the divider or use
its arrow keys. Both sides share center, zoom, bearing, pitch and selection.
**Change map** shows selected minus reference, even if the selected date is
earlier. **Clear reference** returns to a single image.

Orange represents decreases, cream zero and blue increases. Colors saturate
at ±0.5 index units or ±10 K for LST. These are display limits. A change
does not establish the cause or severity of a crop problem. The point readout
uses native pixel values. A zone compares two independent means, so check
coverage on both dates. A shift in usable area can affect that difference.

## Sensor fusion

Select a pixel or zone, keep all sources visible and load the desired dates.
**Fused trend** appears only with enough matching evidence. **Daily values**
lists the aligned values and **Raw trend** restores the original chart.
The imagery, change tiles, zone exports and raw readings always retain their
original values. **Geo Hub analysis** uses the server fit for a single
page after checking the fit, daily values and contributor IDs against
the loaded observations. Each fused day lists its contributing sensors. **Browser analysis** recomputes one fit over all loaded observations
when you combine pages or the server lacks a matching version 1 fit.
**Export fusion evidence** saves the calculation engine, method, unit,
geometry, raw products, fit coefficients, errors and daily contributors as
private JSON.

The statistical method `daily_median_offset_v1` works as follows.

1. Keep valid finite readings with known source, positive resolution and a
   GeoTIFF grid identifier. Zones require at least 80% usable coverage.
   Group by source ID, resolution and grid. The grid identifier includes
   EPSG, pixel steps and origin phase to one millionth of a pixel. Cropping
   by whole pixels preserves the grid. A shift of half a pixel changes it.
2. Take one median per UTC day per group. Prefer HLS as reference, then
   Landsat, then other sources. Break ties by day count and source ID.
3. Require the same grid, equal reported resolution and three or more
   distinct overlapping days. Estimate the additive offset as the median of
   reference minus source. Leave out each day in turn, fit the others and
   measure mean absolute prediction error on held-out days. Accept only an
   improvement over raw agreement or exact agreement throughout.
4. Apply accepted offsets to those series and take the daily median across
   them and the reference. No interpolation fills missing days. A day may
   have one contributor. Unmatched sources remain available in raw history.

This is local statistical calibration for trend inspection. Equal grids
cannot prove physical alignment, correct spectral response differences or
validate a sensor against ground truth. This method is separate from the
field-wide series, which uses a wider time window. Excluded drone and
unknown products need validated provenance before joining this workflow.

## Compare a zone

Select **Draw zone**, tap 3 to 64 corners inside one field, and choose
**Analyze zone**. Use **Undo corner** to correct the last vertex. **Edit
zone** reopens the current outline. Canceling an edit restores the previous
selection. **Clear zone** returns to point inspection.

Each date shows the mean, median and 10th–90th percentile range over usable
pixel centers. Coverage is the usable count divided by all native grid centers
inside the zone, including centers beyond a partially overlapping raster.
Missing observations remain gaps. An area smaller than the grid spacing can
contain no centers. Area in hectares uses the field validator's local planar
approximation. Compare resolution and coverage before interpreting changes.

Enter a name and choose **Save zone** to share the outline with your field's
organization. **Saved zones** reopens it with the current imagery and filters.
**Update zone** saves a rename or changed corners. **Clear zone** only clears
the map selection. **Archive zone** retains the outline and name. Select it
in the Archived group and choose **Restore zone** before editing again.

**Download CSV** exports the current filtered,
loaded rows. **Save GeoJSON** also includes the boundary and each row's source
and quality evidence. Load older dates first to include them in either file.
Treat these exports as private farm data.

## Shared web client

`web/gis/client.mjs` supplies the layer registry and observation requests.
The Atlas, Explorer and Leaflet clients share product labels. The portal uses
the same metadata in the field chart. Zone CSV and GeoJSON exports carry
`unit` as `1` for dimensionless indices or `K` for land surface temperature.
The SDK uses WGS84 longitude/latitude pairs. `web/gis/observations.d.ts`
defines the request, page, observations and fusion evidence.

`loadObservations(query, pages, read, previous)` accepts a target page count
and a client-provided, authenticated `read(path, body)` callback. Use GET
when the body is absent and POST with JSON otherwise. Omit `previous` for
a fresh request. The SDK reuses earlier pages only for an identical query.
Pass a cancellation signal to the transport when a selection can change.

## Server contract

`GET /api/portal/fields/:field_id/observations` requires a portal identity.
The server checks ownership and returns 404 for inaccessible fields.

| Parameter | Behavior |
| --- | --- |
| `kind` | Defaults to `ndvi`. Also accepts `ndmi`, `ndwi`, `mndwi`, `ndre`, `evi`, `lst` (kelvin). |
| `latitude`, `longitude` | Both omitted for metadata only, or both supplied in WGS84 degrees. Outside-field points return 422. |
| `start`, `end` | Optional inclusive UTC calendar days, YYYY-MM-DD. |
| `source` | Optional family from `sources`, shared with field-level series. |
| `cursor` | Pass the opaque `next_cursor` from the previous page, keeping the same filters and geometry. Each page returns up to 32 records, newest first. |
| `offset` | Compatibility fallback when no cursor is available. Advance by the number returned while `more` is true. Omit when passing a cursor. |

The response includes the field boundary, legend domain and colors, source
families and dated observations. Only registered or published L2 GeoTIFF
records are eligible. The server samples the containing native pixel on a
north-up WGS84 or UTM grid. It reads one TIFF strip or tile per product,
with four concurrent batches per server process. Only `valid` has a numeric
value. Other states are `unsampled`, `nodata`, `outside_grid` and `unavailable`
(including unsupported grids or files outside the data root). Clients never
need filesystem paths. The server uses its existing catalog XYZ tile route
and disk cache. HTTP tile responses are private and bypass browser caches.

### Change tiles

`GET /api/portal/fields/:field_id/change/:selected/:reference/:z/:x/:y.png`
requires portal authentication. Both product IDs must be accepted L2 rasters
of the same supported kind on the owned field. Only local GeoTIFFs under the
data root qualify. A request reads the intersecting TIFF blocks for each
grid at common XYZ pixel centers, subtracts values before applying color,
and returns a private PNG. Missing or nonfinite samples on either side
produce transparent pixels. Observation pages provide the change scale and
sampled records include `grid_id`.

### Zone request

`POST /api/portal/fields/:field_id/observations` accepts the same layer,
date, source and pagination filters as GET. Send a JSON object with a
`ring` array of WGS84 longitude/latitude pairs, repeating the first pair
at the end. Omit point coordinates from the query. This operation reads
catalog artifacts and does not write farm records.

The server checks the whole polygon against the owned boundary, including
holes. It returns `area_ha` and an observation-level `zone` summary with
`total_pixels`, `valid_pixels`, `valid_fraction`, `mean`, `median`, `p10`
and `p90`. The timeline uses the mean as `value`. The `no_centers` status
means the denominator is zero. The `zone_too_large` status limits a single
raster window to one million grid cells and 32,768 cells along either axis.
Each window is read in native strips or tiles under the point reader's
concurrency limit.

### Saved management zones

Use portal authentication on `/api/portal/fields/:field_id/zones`.
GET returns active and archived zones. POST accepts `name` and a closed
`ring` in longitude, latitude order, with the same geometry checks as the
observation request. Names must be unique within the field including archives
and contain 1–80 characters after trimming. PUT to `/zones/:zone_id` under
the same field with the full outline, name, current `version` and `archived`
flag. Each successful write returns the saved record with its new version.
HTTP 409 indicates a name collision or a concurrent change. Reload and
check the latest outline before retrying a stale edit. Only the latest
outline is retained. Reopening computes history across dates for that outline.

## Development and acceptance

From the repository root with Node 24 and Rust 1.93.1 installed, run

```sh
bash scripts/test atlas
cargo test --locked -p raster_io --features remote,test-util
cargo test --locked -p geo_hub --test landsat_advisor_pipeline
AGBOT_BROWSER_ACCEPTANCE=1 cargo test --locked -p geo_hub --test landsat_advisor_pipeline acceptance_landsat -- --nocapture
```

The last command needs Playwright with Chromium. Set `PLAYWRIGHT_MODULE` to
a local package path if required. It uses a disposable server with a real
derivation from fixture bands plus synthetic earlier records. It exercises
the portal, protected tiles, two pages, sensor selection, comparison, moving
the pin, synchronized panning, signed change, a known offset, zone recovery
and an empty layer on desktop and mobile. Set `AGBOT_ATLAS_PREVIEW`
to a local file prefix to capture the inspector at both widths.

For an isolated browser test of playback, comparison overlays, local scan
preview and mobile layout, install the [sensor test dependencies](../../docs/ops/sensor-validation.md)
and Chromium for Playwright. From the repository root, run

```sh
cargo build --locked -p geo_hub --bin geo_hub
bash scripts/test atlas
python3 -B geo_hub/atlas/tests/browser.py
```

The test uses the disposable sensor fixture, temporary loopback server and
a short-lived local session. Set `PLAYWRIGHT_MODULE` to the Playwright package
path if it is installed outside this project.

## Migration boundaries

Keep `/workspace` for annotations, recommendations and existing advisor
tools, `/browse` for STAC discovery and the native viewer for installed users
until those workflows pass equivalent acceptance. The inspector uses the appliance's authenticated tile and observation routes.
[Hosted NDVI rasters](../../docs/ops/raster-authority.md) become available after
a verified edge import. The [screening rules](../../docs/ops/gis-runtime.md)
describe sampling support, period selection and source separation.
Physical sensor calibration still requires ground control and instrument evidence. Drone and 3D rendering depend on calibrated,
georeferenced data and remain separate from the flight simulator.
