//! Native resolution point samples. Missing data never becomes a numerical zero.
use crate::product_tiler::GridProjection;
use raster_io::{GeoTiffReader, RasterWindow};

pub(crate) fn sample(
    reader: &mut GeoTiffReader,
    lat: f64,
    lon: f64,
) -> Option<(&'static str, Option<f64>)> {
    let info = reader.info();
    let t = info.geo_transform?;
    if !t.iter().all(|v| v.is_finite()) || t[1] <= 0. || t[5] >= 0. {
        return None;
    }
    let grid = GridProjection::for_grid(info.epsg?, t).ok()?;
    let (x, y) = grid.grid_coords(lat, lon)?;
    let (col, row) = (((x - t[0]) / t[1]).floor(), ((y - t[3]) / t[5]).floor());
    if !(0.0..f64::from(info.width)).contains(&col) || !(0.0..f64::from(info.height)).contains(&row)
    {
        return Some(("outside_grid", None));
    }
    let nodata = info.nodata;
    let v = reader
        .read_window(RasterWindow {
            x: col as u32,
            y: row as u32,
            width: 1,
            height: 1,
        })
        .ok()?
        .value_as_f64(0)?;
    Some(
        if !v.is_finite() || nodata.is_some_and(|n| n as f32 == v as f32) {
            ("nodata", None)
        } else {
            ("valid", Some(v))
        },
    )
}

// Whole-cell crops preserve the lattice. Ignore sub-millionth pixel
// rounding noise while distinguishing shifted, rotated and rescaled grids.
pub(crate) fn grid_id(epsg: u32, t: [f64; 6]) -> Option<String> {
    if t.iter().any(|v| !v.is_finite()) || t[1] <= 0. || t[5] >= 0. || t[2] != 0. || t[4] != 0. {
        return None;
    }
    let phase = |origin: f64, step: f64| {
        ((origin / step).rem_euclid(1.) * 1_000_000.).round() as u32 % 1_000_000
    };
    Some(format!(
        "{epsg}:{}:{}:{}:{}",
        t[1],
        t[5],
        phase(t[0], t[1]),
        phase(t[3], t[5])
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn grid_alignment_allows_crops_but_rejects_half_cell_shifts() {
        let grid = |x| grid_id(32614, [x, 30., 0., 100., 0., -30.]);
        assert_eq!(grid(100.), grid(160.));
        assert_ne!(grid(100.), grid(115.));
    }
    #[test]
    fn zero_mask_and_outside_are_distinct() {
        let tmp = tempfile::tempdir().unwrap();
        let path = tmp.path().join("tiny.tif");
        raster_io::write_geotiff_f32(
            &path,
            2,
            1,
            &[0., -9999.],
            &raster_io::GeoTiffTags {
                epsg: Some(4326),
                geo_transform: Some([10., 0.1, 0., 20., 0., -0.1]),
                nodata: Some(-9999.),
            },
        )
        .unwrap();
        let sample = |p: &std::path::Path, lat, lon| {
            super::sample(&mut GeoTiffReader::open(p).ok()?, lat, lon)
        };
        assert_eq!(sample(&path, 19.95, 10.05), Some(("valid", Some(0.))));
        assert_eq!(sample(&path, 19.95, 10.15), Some(("nodata", None)));
        assert_eq!(sample(&path, 19.95, 10.25), Some(("outside_grid", None)));
        assert_eq!(sample(&tmp.path().join("missing.tif"), 19.95, 10.05), None);
    }
}
