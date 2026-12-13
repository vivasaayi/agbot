# Validate drone NDVI and sensor fusion

Use `scripts/sensor_validation.py` to check one drone acquisition against Geo Hub point history and independent field measurements. The tool runs offline. It reports drone and fused NDVI errors separately. It makes no changes to Geo Hub.

## Reproduce the acceptance test

Use an isolated Python environment and a current Geo Hub binary. The following versions were tested with Python 3.9.

```sh
python3 -m venv "$HOME/.venvs/agbot-sensor"
source "$HOME/.venvs/agbot-sensor/bin/activate"
python -m pip install 'numpy==2.0.2' 'rasterio==1.4.3'
cargo build --locked -p geo_hub --bin geo_hub
python -B scripts/test-sensor-validation.py
```

Set `AGBOT_HUB_BINARY` if using a different build location. The suite opens a disposable SQLite database and loopback server with a temporary session. Three synthetic dates of drone and HLS raster products exercise the actual authenticated observation endpoint. Separate red and near-infrared (NIR) GeoTIFFs exercise calibration, masking, grid alignment and NDVI reproduction. The fixture cannot establish physical accuracy.

## Import a completed capture session

1. Use a private staging directory per flight. Close all acquisition files
   before calling `data_collector::export_ingest_manifest`. Pass the collector's
   local directory as `scene.data_path` and supply local file paths in the
   session records. Export now returns a Result. Handle failures before upload.
   It hashes file bytes, expands multispectral stacks into separate capture
   records and retains band names and calibration references. The older record
   checksum is unsuitable for file verification. Regenerate old manifests.
2. Transfer the entire directory beneath Geo Hub's `data_root/scenes` with the
   same basename and relative paths. For example, transfer a local
   `flight-28/red.tif` to `data_root/scenes/flight-28/red.tif`. The manifest
   uses `flight-28` as the scene path and `red.tif` as the capture path.
   Absolute server paths are accepted only within the corresponding roots.
   Avoid symbolic links. Only trusted operators should have write access.
   Keep the staging tree unchanged until the server responds.
3. Submit the manifest to `POST /api/ingest/drone-session` with the operator
   credential on a session-protected server. This is a server-local import.
   It does not upload the files. Use globally unique session and scene IDs.
   Preserve the returned receipt. New captures remain unassigned until an
   authorized workflow binds them to a farm or field.
4. Check the L0 products and lineage before releasing the staging copy.
   Geo Hub streams captures to a private session directory under
   `data_root/drone-captures`, checks sizes and lowercase SHA-256 digests,
   then registers all products, source, scene, lineage and session together.
   Reserve space for both copies and include the private directory in paired
   backups. A rejected manifest or registration failure drops staged copies.
   An interrupted process or ambiguous commit may leave an unreferenced
   directory. Reconcile against both catalog and scene paths before cleanup.
   Never delete a session directory based on age alone.

Schema 6 reserves session IDs from existing drone products to prevent replay
after upgrade. This step does not retroactively verify old bytes. Digests
establish agreement with the supplied manifest. Acquisition provenance and
sensor calibration still require trusted records.

## Check real raw drone files

With the same dependencies run `python -B scripts/test-gis-services.py --drone-capture`.
This opt-in check downloads two TIFFs from the [Bürgewald RedEdge-P sample](https://github.com/OpenDroneMap/odm_data_buergewald/tree/003780e8881269c5f638a9dcb468d4ee13d2fbd8).
It checks pinned SHA-256 values before decoding, verifies the red and NIR band
tags, capture ID, camera time and nonconstant samples, then registers both
files through the protected drone-session endpoint. It checks anonymous
denial, rejection after changing a single byte in the NIR file, successful
registration of the intact pair and duplicate rejection. It deletes the
staging files and verifies both private copies against their pinned hashes.
After stopping the server it restores a paired backup to a new directory and
checks the recovered session and both files again. Session and source IDs
are test values. Camera time is treated as UTC for this fixture only.

These frames have no map transform. A rasterio georeferencing warning is
expected. Do not derive a vegetation index from these unregistered frames.
This check covers raw ingest only. It cannot certify a particular aircraft,
radiometric calibration, registration, or field accuracy.

## Prepare field evidence

1. Choose and record thresholds, sample design, field and acquisition before inspecting outcomes. Retain a copy of the approved protocol independently. Use a representative number of distinct pixels and ensure the instrument footprint, timing and calibration match the intended comparison. The software minimum of three pairs is a structural check only.
2. Prepare north-up single-band red and NIR GeoTIFFs for the same scene with the same CRS, affine transform and dimensions. Use the actual field comparison grid. Apply registration and orthorectification upstream, preserve internal quality masks and record the processing lineage. Keep panel metadata and calibration coefficients. This tool reads pixel samples and applies `DN * gain + offset` once. For already calibrated reflectance, explicitly supply gain 1 and offset 0.
3. Collect held-out NDVI measurements using an independently calibrated instrument. Exclude measurements used in training, calibration and threshold selection. Use UTC or explicit timezone offsets. Store WGS84 points as `[longitude, latitude]`.
4. Obtain each raw JSON response through an authorized session using `GET /api/portal/fields/<field_id>/observations?kind=ndvi&longitude=<lon>&latitude=<lat>`. Use a date range containing the target scene and at least three overlapping days on the same grid in a single response. The daily result must actually include the drone scene and at least one satellite product. A single sensor or an unaccepted statistical fit cannot establish fusion. Keep only response bodies. Exclude headers and credentials.
5. Save the files under one private directory. Bind each file into a manifest with the same `file_path`, `size_bytes` and lowercase `checksum_sha256` convention as the drone capture manifest. Verify checksums against trusted acquisition records. Do not put field data into source control.

Save calibration JSON in this form, replacing the sample data with the scene-specific panel results.

```json
{
  "scene_id": "flight-2",
  "sensor_id": "camera-1",
  "panel_id": "panel-12",
  "red": {"gain": 0.001, "offset": -0.1},
  "nir": {"gain": 0.001, "offset": 0.1}
}
```

The independent reference JSON has one entry per sampled pixel.

```json
{
  "field_id": "plot",
  "instrument_id": "meter-2",
  "calibration_id": "ref-1",
  "held_out": true,
  "measurements": [
    {"id": "p1", "point": [-93.678, 42.03], "measured_at": "2026-09-01T10:00:00Z", "ndvi": 0.52},
    {"id": "p2", "point": [-93.677, 42.03], "measured_at": "2026-09-01T10:02:00Z", "ndvi": 0.47},
    {"id": "p3", "point": [-93.676, 42.03], "measured_at": "2026-09-01T10:05:00Z", "ndvi": 0.41}
  ]
}
```

Example manifest builder, run from the repository root. Replace paths, identifiers and limits with the approved study inputs. Use `physical` only for authentic measurements with reviewed provenance. Leave the example in fixture mode for synthetic data.

```python
import json
import sys
from pathlib import Path

sys.path.insert(0, "scripts")
from gis_recovery import sha256

directory = Path("/private/evidence")

def ref(name):
    path = directory / name
    return {"file_path": name, "size_bytes": path.stat().st_size, "checksum_sha256": sha256(path)}

manifest = {
    "version": 1, "evidence": "fixture",
    "field_id": "plot", "source_id": "drone-1", "scene_id": "flight-2",
    "acquired_at": "2026-09-01T10:00:00Z",
    "red": ref("red.tif"), "nir": ref("nir.tif"),
    "calibration": ref("calibration.json"), "references": ref("controls.json"),
    "responses": {key: ref(key + ".json") for key in ("p1", "p2", "p3")},
    "limits": {"min_pairs": 3, "max_skew_seconds": 600, "max_drone_mae": 0.02, "max_fused_mae": 0.01}
}
(directory / "run.json").write_text(json.dumps(manifest, sort_keys=True))
```

## Evaluate and interpret

```sh
umask 077
python -B scripts/sensor_validation.py /private/evidence/run.json > /private/evidence/result.json
```

Exit 0 means both mean absolute errors met the declared limits. Exit 1 means a measured error exceeded a limit. Exit 2 means the evidence was incomplete or inconsistent. Only `--allow-fixture` permits simulated inputs, and those reports carry `physical: false`.

The validator compares the recalculated drone index to the catalog sample using the [RASTER tolerance](../product-roadmap/tolerance-profiles.md). It verifies the daily fusion value against the contributing products and accepted offsets, and reports signed bias, MAE and RMSE against the field controls. A positive bias means the estimate was higher than the reference. Reports include a manifest digest and individual product IDs. Keep reports and manifests private.

The physical marker and independent sampling declaration are operator attestations. The tool cannot authenticate field provenance, establish sensor calibration or prove sampling independence. Review those records separately. Acceptance applies only to the assessed scene, grid, locations and stated limits. Do not extrapolate a fixture result or a single field run to an entire growing season.
