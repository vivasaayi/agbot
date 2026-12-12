//! Signed per-pixel differences at common Web Mercator centers.
use crate::product_tiler::{
    mercator_to_wgs84, Colormap, GridProjection, MercatorRect, RenderedTile, TileError, TILE_SIZE,
};
use raster_io::{GeoTiffReader, RasterWindow};
use std::{collections::BTreeMap, path::Path};

pub fn change_scale(kind: &str) -> Colormap {
    let span = if kind == "lst" { 10.0 } else { 0.5 };
    Colormap {
        domain: (-span, span),
        stops: &[[184, 54, 25], [255, 247, 224], [19, 96, 167]],
        categorical: false,
    }
}

// Group output samples by native TIFF chunk. Even a zoomed-out request
// never requires two full decoded scenes in memory.
fn sample(path: &Path, centers: &[(f64, f64)]) -> Result<Vec<f32>, TileError> {
    let mut reader = GeoTiffReader::open(path)?;
    let info = reader.info().clone();
    let t = info.geo_transform.ok_or(TileError::MissingGeotransform)?;
    let (cw, ch) = reader.chunk_dimensions();
    if cw == 0 || ch == 0 || t.iter().any(|v| !v.is_finite()) || t[1] <= 0. || t[5] >= 0. {
        return Err(TileError::MissingGeotransform);
    }
    let grid = GridProjection::for_grid(info.epsg.ok_or(TileError::MissingEpsg)?, t)?;
    let mut chunks = BTreeMap::<(u32, u32), Vec<(usize, usize)>>::new();
    for (index, &(lat, lon)) in centers.iter().enumerate() {
        let Some((east, north)) = grid.grid_coords(lat, lon) else {
            continue;
        };
        let (col, row) = ((east - t[0]) / t[1], (north - t[3]) / t[5]);
        if !(0.0..f64::from(info.width)).contains(&col)
            || !(0.0..f64::from(info.height)).contains(&row)
        {
            continue;
        }
        let (col, row) = (col as u32, row as u32);
        let (x, y) = (col / cw * cw, row / ch * ch);
        let stride = cw.min(info.width - x);
        let offset = (row - y) as usize * stride as usize + (col - x) as usize;
        chunks.entry((x, y)).or_default().push((index, offset));
    }
    let mut values = vec![f32::NAN; centers.len()];
    let nodata = info.nodata.map(|v| v as f32);
    for ((x, y), positions) in chunks {
        let block = reader.read_window(RasterWindow {
            x,
            y,
            width: cw.min(info.width - x),
            height: ch.min(info.height - y),
        })?;
        for (index, offset) in positions {
            if let Some(v) = block.value_as_f64(offset) {
                let value = v as f32;
                if Some(value) != nodata {
                    values[index] = value
                }
            }
        }
    }
    Ok(values)
}

pub(crate) fn render(
    selected: &Path,
    reference: &Path,
    kind: &str,
    rect: MercatorRect,
) -> Result<RenderedTile, TileError> {
    let dx = (rect.max_x - rect.min_x) / f64::from(TILE_SIZE);
    let dy = (rect.max_y - rect.min_y) / f64::from(TILE_SIZE);
    let centers: Vec<_> = (0..TILE_SIZE * TILE_SIZE)
        .map(|i| {
            mercator_to_wgs84(
                rect.min_x + (f64::from(i % TILE_SIZE) + 0.5) * dx,
                rect.max_y - (f64::from(i / TILE_SIZE) + 0.5) * dy,
            )
        })
        .collect();
    let current = sample(selected, &centers)?;
    let baseline = sample(reference, &centers)?;
    let scale = change_scale(kind);
    let mut rgba = vec![0; centers.len() * 4];
    let mut opaque_pixels = 0;
    for ((a, b), pixel) in current
        .into_iter()
        .zip(baseline)
        .zip(rgba.chunks_exact_mut(4))
    {
        let delta = a - b;
        if delta.is_finite() {
            pixel[..3].copy_from_slice(&scale.rgb(delta));
            pixel[3] = 255;
            opaque_pixels += 1;
        }
    }
    Ok(RenderedTile {
        rgba,
        opaque_pixels,
        transparent_reasons: BTreeMap::from([(
            "unpaired".to_string(),
            centers.len() - opaque_pixels,
        )]),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::product_tiler::{tile_containing, tile_mercator_rect};
    #[test]
    fn change_preserves_zero_and_masks_missing_reference() {
        let dir = tempfile::tempdir().unwrap();
        let a = dir.path().join("a.tif");
        let b = dir.path().join("b.tif");
        let write = |path: &Path, step: f64, nodata| {
            raster_io::write_geotiff_f32(
                path,
                4,
                4,
                &[0.25; 16],
                &raster_io::GeoTiffTags {
                    epsg: Some(4326),
                    geo_transform: Some([76., step, 0., 11.2, 0., -step]),
                    nodata,
                },
            )
            .unwrap()
        };
        write(&a, 0.05, None);
        write(&b, 0.04, None);
        let (x, y) = tile_containing(11.1, 76.1, 14);
        let rect = tile_mercator_rect(14, x, y).unwrap();
        let equal = render(&a, &b, "ndvi", rect).unwrap();
        assert!(equal.opaque_pixels > 0);
        assert!(equal
            .rgba
            .chunks_exact(4)
            .any(|c| c == [255, 247, 224, 255]));
        write(&b, 0.04, Some(0.25));
        assert_eq!(render(&a, &b, "ndvi", rect).unwrap().opaque_pixels, 0);
    }
}
