//! Chunk-aligned native reads shared by catalog tiles and change maps.
use crate::product_tiler::{
    mercator_to_wgs84, GridProjection, MercatorRect, RgbStretch, TileError, TILE_SIZE,
};
use raster_io::{GeoTiffReader, RasterWindow};
use std::{collections::BTreeMap, path::Path};
// Group output samples by native TIFF chunk. Even a zoomed-out request
// never requires two full decoded scenes in memory.
pub(crate) fn sample(path: &Path, centers: &[(f64, f64)]) -> Result<Vec<f32>, TileError> {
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

pub(crate) fn centers(rect: MercatorRect) -> Vec<(f64, f64)> {
    let dx = (rect.max_x - rect.min_x) / f64::from(TILE_SIZE);
    let dy = (rect.max_y - rect.min_y) / f64::from(TILE_SIZE);
    (0..TILE_SIZE * TILE_SIZE)
        .map(|i| {
            mercator_to_wgs84(
                rect.min_x + (f64::from(i % TILE_SIZE) + 0.5) * dx,
                rect.max_y - (f64::from(i / TILE_SIZE) + 0.5) * dy,
            )
        })
        .collect()
}

/// Preserve the scene-wide contrast range without materializing any full band.
pub(crate) fn stretch(paths: [&Path; 3]) -> Result<RgbStretch, TileError> {
    let mut stretch = RgbStretch::reflectance_default();
    for (i, path) in paths.iter().enumerate() {
        let mut reader = GeoTiffReader::open(path)?;
        let info = reader.info().clone();
        let (w, h) = reader.chunk_dimensions();
        if w == 0 || h == 0 {
            return Err(TileError::MissingGeotransform);
        }
        let (mut lo, mut hi) = (f32::INFINITY, f32::NEG_INFINITY);
        for y in (0..info.height).step_by(h as usize) {
            for x in (0..info.width).step_by(w as usize) {
                let band = reader.read_window(RasterWindow {
                    x,
                    y,
                    width: w.min(info.width - x),
                    height: h.min(info.height - y),
                })?;
                for v in band.to_f32() {
                    if v.is_finite() && Some(v) != info.nodata.map(|n| n as f32) {
                        lo = lo.min(v);
                        hi = hi.max(v);
                    }
                }
            }
        }
        if hi > lo {
            stretch.lo[i] = lo;
            stretch.hi[i] = hi;
        }
    }
    Ok(stretch)
}
