"""Offline comparison of co-registered drone bands, Geo Hub NDVI and field controls."""

import argparse
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from statistics import fmean, median

import rasterio
from gis_recovery import sha256
from rasterio.warp import transform
from rasterio.windows import Window

# docs/product-roadmap/tolerance-profiles.md, RASTER. This is a pixel
# reproduction tolerance. Acceptance against instruments has separate limits.
RASTER = 0.005


def require(valid, reason):
    if not valid:
        raise ValueError(reason)


def identifier(value):
    require(isinstance(value, str) and value.strip(), "missing evidence identifier")
    return value


def number(value, lower, upper):
    require(
        type(value) in (int, float)
        and math.isfinite(value)
        and lower <= value <= upper,
        "measurement or limit outside range",
    )
    return value


def utc(text):
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    require(value.tzinfo is not None, "timezone required")
    return value.astimezone(timezone.utc)


def verified(root, ref):
    path = (root / ref["file_path"]).resolve(strict=True)
    require(
        path.is_relative_to(root) and path.is_file(),
        "artifact outside evidence directory",
    )
    require(
        path.stat().st_size == ref["size_bytes"]
        and sha256(path) == ref["checksum_sha256"],
        "artifact integrity failure",
    )
    return path


def grid_matches(grid, band):
    # Same lattice identity as geo_hub/src/pixel_history.rs, even for cropped bands.
    crs, dx, dy, xphase, yphase = grid.split(":")
    affine = band.transform

    def phase(origin, step):
        return math.floor((origin / step % 1) * 1_000_000 + 0.5) % 1_000_000

    return (int(crs), float(dx), float(dy), int(xphase), int(yphase)) == (
        band.crs.to_epsg(),
        affine.a,
        affine.e,
        phase(affine.c, affine.a),
        phase(affine.f, affine.e),
    )


def reflectance(band, row, col, coefficients):
    sample = band.read(1, window=Window(col, row, 1, 1), masked=True)
    require(sample.count() == 1, "masked drone sample")
    gain = number(coefficients["gain"], 0, math.inf)
    require(gain > 0, "non-positive calibration gain")
    offset = number(coefficients["offset"], -math.inf, math.inf)
    return number(float(sample[0, 0]) * gain + offset, 0, 1)


def paired_fusion(run, page, point, captured, drone_ndvi, red):
    require(
        page["field_id"] == run["field_id"]
        and page["kind"] == "ndvi"
        and page["point"] == point,
        "field, index or point mismatch",
    )
    fusion = page["fusion"]
    require(
        fusion["version"] == 1 and number(fusion["resolution"], 0, math.inf) > 0,
        "fusion version or resolution",
    )
    require(grid_matches(fusion["grid"], red), "fusion grid differs from drone grid")
    days = [d for d in fusion["daily"] if d["day"] == captured.date().isoformat()]
    require(len(days) == 1, "no unique fusion result for capture date")
    daily = days[0]
    products = daily["products"]
    observations = {o["product_id"]: o for o in page["observations"]}
    require(
        len(set(products)) == len(products)
        and len(observations) == len(page["observations"]),
        "duplicate product evidence",
    )
    sources = {identifier(fusion["reference"]): 0.0}
    readings = {}
    for fit in fusion["fits"]:
        if (
            fit["accepted"] is True
            and fit["grid"] == fusion["grid"]
            and fit["resolution"] == fusion["resolution"]
        ):
            raw = number(fit["rawError"], 0, 2)
            held = number(fit["heldOutError"], 0, 4)
            require(
                fit["pairs"] >= 3 and (held < raw or raw == held == 0),
                "unsupported fusion fit",
            )
            sources[identifier(fit["source"])] = number(fit["offset"], -2, 2)
    drone = False
    satellite = False
    for product in products:
        obs = observations[product]
        acquired = utc(obs["acquired_at"])
        require(
            obs["status"] == "valid"
            and not obs.get("zone")
            and obs["source_id"] in sources
            and obs["grid_id"] == fusion["grid"]
            and obs["gsd_m_per_px"] == fusion["resolution"]
            and acquired.date() == captured.date(),
            "invalid fusion input",
        )
        value = number(obs["value"], -1, 1)
        readings.setdefault(obs["source_id"], []).append(value)
        if (
            obs["source"] == "drone"
            and obs["source_id"] == run["source_id"]
            and obs["scene_id"] == run["scene_id"]
        ):
            require(acquired == captured, "drone acquisition time mismatch")
            require(
                abs(value - drone_ndvi) <= RASTER, "drone NDVI outside RASTER tolerance"
            )
            drone = True
        if (
            obs["source"] in ("hls", "landsat", "sentinel2", "modis")
            and obs["source_id"] != run["source_id"]
        ):
            satellite = True
    require(drone and satellite, "missing drone or satellite contribution")
    value = number(daily["value"], -1, 1)
    expected = median(median(values) + sources[key] for key, values in readings.items())
    require(
        math.isclose(value, expected, abs_tol=1e-12),
        "fusion value disagrees with contributing products",
    )
    return value, products


def metrics(pairs, key):
    residuals = [p[key] - p["reference"] for p in pairs]
    return {
        "mae": fmean(map(abs, residuals)),
        "bias": fmean(residuals),
        "rmse": math.sqrt(fmean(r * r for r in residuals)),
    }


def validate(manifest, *, allow_fixture=False):
    root = manifest.resolve().parent
    run = json.loads(manifest.read_bytes())
    require(run["version"] == 1, "unsupported evidence version")
    require(
        run["evidence"] == "physical"
        or (allow_fixture and run["evidence"] == "fixture"),
        "physical evidence required, fixture only supported in test mode",
    )
    for key in ("field_id", "source_id", "scene_id"):
        identifier(run[key])
    captured = utc(run["acquired_at"])
    limits = run["limits"]
    minimum = limits["min_pairs"]
    require(
        type(minimum) is int and minimum >= 3,
        "require at least three independent pairs",
    )
    skew = number(limits["max_skew_seconds"], 0, 86400)
    require("calibration" in run, "missing calibration")
    calibration = json.loads(verified(root, run["calibration"]).read_bytes())
    require(calibration["scene_id"] == run["scene_id"], "calibration scene mismatch")
    identifier(calibration["panel_id"])
    controls = json.loads(verified(root, run["references"]).read_bytes())
    identifier(controls["calibration_id"])
    require(
        controls["field_id"] == run["field_id"]
        and controls["held_out"] is True
        and identifier(controls["instrument_id"])
        not in (identifier(calibration["sensor_id"]), run["source_id"]),
        "independent held-out field controls required",
    )
    samples = controls["measurements"]
    require(len(samples) >= minimum, "insufficient pairs")
    ids = {identifier(m["id"]) for m in samples}
    require(
        len(ids) == len(samples) and ids == set(run["responses"]),
        "duplicate or unmatched sample",
    )
    pairs = []
    pixels = set()
    require(
        run["red"]["checksum_sha256"] != run["nir"]["checksum_sha256"],
        "duplicate bands",
    )
    with (
        rasterio.Env(GDAL_PAM_ENABLED="NO", GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR"),
        rasterio.open(verified(root, run["red"]), driver="GTiff") as red,
        rasterio.open(verified(root, run["nir"]), driver="GTiff") as nir,
    ):
        require(
            red.crs
            and red.crs == nir.crs
            and red.shape == nir.shape
            and red.transform == nir.transform
            and red.transform.a > 0
            and red.transform.e < 0
            and red.transform.b == red.transform.d == 0
            and red.count == nir.count == 1,
            "missing or mismatched GeoTIFF grid",
        )
        for m in samples:
            require(
                abs((utc(m["measured_at"]) - captured).total_seconds()) <= skew,
                "control time skew",
            )
            lon, lat = m["point"]
            xs, ys = transform(
                "EPSG:4326", red.crs, [number(lon, -180, 180)], [number(lat, -90, 90)]
            )
            row, col = red.index(xs[0], ys[0])
            require(
                0 <= row < red.height and 0 <= col < red.width, "control outside raster"
            )
            require((row, col) not in pixels, "duplicate control pixel")
            pixels.add((row, col))
            r = reflectance(red, row, col, calibration["red"])
            n = reflectance(nir, row, col, calibration["nir"])
            require(n + r > 2**-23, "undefined NDVI")
            ndvi = (n - r) / (n + r)
            page = json.loads(verified(root, run["responses"][m["id"]]).read_bytes())
            fused, products = paired_fusion(run, page, m["point"], captured, ndvi, red)
            pairs.append(
                {
                    "id": m["id"],
                    "drone": ndvi,
                    "fused": fused,
                    "reference": number(m["ndvi"], -1, 1),
                    "products": products,
                }
            )
    drone = metrics(pairs, "drone")
    fused = metrics(pairs, "fused")
    drone_limit = number(limits["max_drone_mae"], 0, 2)
    fused_limit = number(limits["max_fused_mae"], 0, 2)
    accepted = drone["mae"] <= drone_limit and fused["mae"] <= fused_limit
    return {
        "version": 1,
        "manifest_sha256": sha256(manifest),
        "field_id": run["field_id"],
        "scene_id": run["scene_id"],
        "physical": run["evidence"] == "physical",
        "limits": limits,
        "pairs": len(pairs),
        "samples": pairs,
        "drone": drone,
        "fused": fused,
        "within_limits": accepted,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    parser.add_argument(
        "--allow-fixture", action="store_true", help="permit synthetic test evidence"
    )
    args = parser.parse_args()
    try:
        result = validate(args.manifest, allow_fixture=args.allow_fixture)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        ArithmeticError,
        rasterio.errors.RasterioError,
    ) as error:
        print(f"Evidence rejected: {error}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(result, sort_keys=True, allow_nan=False))
    sys.exit(0 if result["within_limits"] else 1)
