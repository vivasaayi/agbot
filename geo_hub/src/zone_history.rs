//! Summaries for user-drawn regions on each acquisition's native grid.
use crate::{field_timeseries::zonal_stats, product_tiler::GridProjection};
use geo::{Contains, LineString, MultiPolygon, Polygon};
use raster_io::{GeoTiffReader, RasterWindow};
use serde::Serialize;
use shared::schemas::{validate_field_boundary, FieldBoundary, GeoPoint};
use shared::timeseries_naming::ZonalStat;

pub(crate) struct Zone {
    ring: Vec<[f64; 2]>,
    pub area_ha: f64,
}

fn polygon(ring: impl Iterator<Item = (f64, f64)>) -> Polygon<f64> {
    Polygon::new(LineString::from_iter(ring), vec![])
}

fn field_shape(raw: &serde_json::Value) -> Option<MultiPolygon<f64>> {
    let raw = raw.get("geometry").unwrap_or(raw);
    if raw.get("type").is_none() {
        let field: FieldBoundary = serde_json::from_value(raw.clone()).ok()?;
        return Some(MultiPolygon(vec![polygon(
            field.coordinates.iter().map(|p| (p.longitude, p.latitude)),
        )]));
    }
    let shape: geojson::Geometry = serde_json::from_value(raw.clone()).ok()?;
    match shape.value {
        geojson::Value::Polygon(_) => {
            Some(MultiPolygon(vec![Polygon::try_from(&shape.value).ok()?]))
        }
        geojson::Value::MultiPolygon(_) => MultiPolygon::try_from(&shape.value).ok(),
        _ => None,
    }
}

impl Zone {
    pub fn new(ring: Vec<[f64; 2]>, field: &serde_json::Value) -> Result<Self, &'static str> {
        if !(4..=65).contains(&ring.len())
            || ring.first() != ring.last()
            || ring.windows(2).any(|w| w[0] == w[1])
        {
            return Err("Draw 3 to 64 distinct corners and close the zone.");
        }
        let validated = validate_field_boundary(&FieldBoundary {
            crs: Some("EPSG:4326".into()),
            coordinates: ring
                .iter()
                .map(|&[longitude, latitude]| GeoPoint {
                    longitude,
                    latitude,
                })
                .collect(),
        })
        .map_err(|_| "Draw a zone with nonzero area and no crossing edges.")?;
        let shape = polygon(ring.iter().map(|&[x, y]| (x, y)));
        if !field_shape(field).is_some_and(|boundary| boundary.contains(&shape)) {
            return Err("Keep the entire zone inside the field and outside any holes.");
        }
        Ok(Self {
            ring,
            area_ha: validated.area_ha,
        })
    }
}

#[derive(Serialize, Debug)]
pub(crate) struct Summary {
    pub total_pixels: usize,
    pub valid_pixels: usize,
    pub valid_fraction: Option<f64>,
    pub mean: Option<f64>,
    median: Option<f64>,
    p10: Option<f64>,
    p90: Option<f64>,
}

impl Summary {
    pub fn status(&self) -> &'static str {
        if self.total_pixels == 0 {
            "no_centers"
        } else if self.valid_pixels == 0 {
            "nodata"
        } else {
            "valid"
        }
    }

    fn from_samples(values: &[f32]) -> Self {
        let stats = zonal_stats(values, None).unwrap_or_default();
        let get = |kind| stats.iter().find(|(k, _)| *k == kind).map(|(_, v)| *v);
        let valid_pixels = values.iter().filter(|v| v.is_finite()).count();
        Self {
            total_pixels: values.len(),
            valid_pixels,
            valid_fraction: (!values.is_empty()).then(|| valid_pixels as f64 / values.len() as f64),
            mean: get(ZonalStat::Mean),
            median: get(ZonalStat::Median),
            p10: get(ZonalStat::P10),
            p90: get(ZonalStat::P90),
        }
    }
}

pub(crate) enum Failure {
    Unavailable,
    TooLarge,
}

// Scan the polygon at cell centers with a half-open edge rule. Keep cells
// beyond the raster extent in the denominator as missing observations.
pub(crate) fn summarize(reader: &mut GeoTiffReader, zone: &Zone) -> Result<Summary, Failure> {
    use Failure::Unavailable;

    let info = reader.info().clone();
    let t = info.geo_transform.ok_or(Unavailable)?;
    if !t.iter().all(|v| v.is_finite()) || t[1] <= 0. || t[5] >= 0. {
        return Err(Unavailable);
    }
    let grid =
        GridProjection::for_grid(info.epsg.ok_or(Unavailable)?, t).map_err(|_| Unavailable)?;
    let mut ring = Vec::new();
    for &[lon, lat] in &zone.ring {
        let (x, y) = grid.grid_coords(lat, lon).ok_or(Unavailable)?;
        let (col, row) = ((x - t[0]) / t[1], (y - t[3]) / t[5]);
        if !col.is_finite() || !row.is_finite() || col.abs() > 1e10 || row.abs() > 1e10 {
            return Err(Unavailable);
        }
        ring.push((col, row));
    }
    let bounds = |axis: fn(&(f64, f64)) -> f64| {
        let lo = ring.iter().map(axis).fold(f64::INFINITY, f64::min).floor() as i64;
        let hi = ring
            .iter()
            .map(axis)
            .fold(f64::NEG_INFINITY, f64::max)
            .ceil() as i64;
        (lo, hi)
    };
    let (left, right) = bounds(|p| p.0);
    let (top, bottom) = bounds(|p| p.1);
    if (right - left).saturating_mul(bottom - top) > 1_000_000
        || bottom - top > 32768
        || right - left > 32768
    {
        return Err(Failure::TooLarge);
    }
    let values = window_with_gaps(reader, [left, top, right, bottom])?;
    let selected = select_centers(
        &ring,
        [left, top, right, bottom],
        &values,
        info.nodata.map(|n| n as f32),
    );
    Ok(Summary::from_samples(&selected))
}

// Off-grid pixels remain missing, even for partially overlapping dates.
fn window_with_gaps(
    reader: &mut GeoTiffReader,
    [left, top, right, bottom]: [i64; 4],
) -> Result<Vec<f32>, Failure> {
    use Failure::Unavailable;
    let info = reader.info().clone();
    let mut values = vec![f32::NAN; ((right - left) * (bottom - top)) as usize];
    let (cw, ch) = reader.chunk_dimensions();
    if cw == 0 || ch == 0 {
        return Err(Unavailable);
    }
    // Split windows at strip/tile boundaries, avoiding a full-scene decode.
    let xmax = right.min(i64::from(info.width));
    let ymax = bottom.min(i64::from(info.height));
    let mut y = top.max(0);
    while y < ymax {
        let h = (ymax - y).min(i64::from(ch) - y % i64::from(ch));
        let mut x = left.max(0);
        while x < xmax {
            let w = (xmax - x).min(i64::from(cw) - x % i64::from(cw));
            let band = reader
                .read_window(RasterWindow {
                    x: x as u32,
                    y: y as u32,
                    width: w as u32,
                    height: h as u32,
                })
                .map_err(|_| Unavailable)?
                .to_f32();
            for (i, row) in band.chunks_exact(w as usize).enumerate() {
                let start = ((y + i as i64 - top) * (right - left) + x - left) as usize;
                values[start..start + row.len()].copy_from_slice(row);
            }
            x += w;
        }
        y += h;
    }
    Ok(values)
}

fn select_centers(
    ring: &[(f64, f64)],
    [left, top, right, bottom]: [i64; 4],
    values: &[f32],
    nodata: Option<f32>,
) -> Vec<f32> {
    let mut selected = Vec::new();
    let mut crossings = Vec::new();
    for row in top..bottom {
        let y = row as f64 + 0.5;
        crossings.clear();
        for edge in ring.windows(2) {
            let ((x0, y0), (x1, y1)) = (edge[0], edge[1]);
            if (y0 > y) != (y1 > y) {
                crossings.push(x0 + (y - y0) * (x1 - x0) / (y1 - y0))
            }
        }
        crossings.sort_by(f64::total_cmp);
        for pair in crossings.chunks_exact(2) {
            let first = ((pair[0] - 0.5).ceil() as i64).max(left);
            let end = ((pair[1] - 0.5).ceil() as i64).min(right);
            for col in first..end {
                let v = values[((row - top) * (right - left) + col - left) as usize];
                selected.push(if Some(v) == nodata { f32::NAN } else { v });
            }
        }
    }
    selected
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn square(x: f64, y: f64, w: f64) -> Vec<[f64; 2]> {
        vec![[x, y], [x + w, y], [x + w, y + w], [x, y + w], [x, y]]
    }

    #[test]
    fn validates_whole_zone_including_holes_and_disconnected_fields() {
        let field = json!({"type":"MultiPolygon","coordinates":[[square(0.,0.,5.),square(2.,2.,1.)],[square(6.,0.,2.)]]});
        assert!(Zone::new(square(0.2, 0.2, 1.), &field).is_ok());
        assert!(Zone::new(square(1., 1., 3.), &field).is_err());
        assert!(Zone::new(vec![[4., 1.], [7., 1.], [7., 1.5], [4., 1.]], &field).is_err());
        assert!(Zone::new(
            vec![[1., 1.], [2., 2.], [1., 2.], [2., 1.], [1., 1.]],
            &field
        )
        .is_err());
    }

    #[test]
    fn coverage_includes_masked_and_off_raster_cells_and_preserves_zero() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("zone.tif");
        raster_io::write_geotiff_f32(
            &path,
            2,
            2,
            &[0., 2., -9999., 4.],
            &raster_io::GeoTiffTags {
                epsg: Some(4326),
                geo_transform: Some([0., 1., 0., 2., 0., -1.]),
                nodata: Some(-9999.),
            },
        )
        .unwrap();
        let run = |ring| {
            summarize(
                &mut GeoTiffReader::open(&path).unwrap(),
                &Zone { ring, area_ha: 1. },
            )
            .ok()
            .unwrap()
        };
        let stats = run(square(0., 0., 3.));
        assert_eq!((stats.total_pixels, stats.valid_pixels), (9, 3));
        assert_eq!(stats.valid_fraction, Some(1. / 3.));
        assert_eq!(stats.mean, Some(2.));
        assert_eq!(stats.median, Some(2.));
        assert_eq!(stats.p10, Some(0.4));
        assert_eq!(stats.p90, Some(3.6));
        let masked = run(square(0., 0., 1.));
        assert_eq!(masked.status(), "nodata");
        assert_eq!(masked.mean, None);
        assert_eq!(masked.valid_fraction, Some(0.));
        let tiny = run(square(0., 0., 0.1));
        assert_eq!(tiny.status(), "no_centers");
        assert_eq!(tiny.valid_fraction, None);
        let triangle = run(vec![[0., 0.], [2., 0.], [0., 1.8], [0., 0.]]);
        assert_eq!(triangle.total_pixels, 1);
        assert_eq!(triangle.valid_pixels, 0);
    }
}
