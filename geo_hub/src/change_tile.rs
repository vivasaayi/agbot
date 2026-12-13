//! Signed per-pixel differences at common Web Mercator centers.
use crate::product_tiler::{Colormap, MercatorRect, RenderedTile, TileError};
use crate::tile_sampling::{centers, sample};
use std::{collections::BTreeMap, path::Path};

pub fn change_scale(kind: &str) -> Colormap {
    let span = if kind == "lst" { 10.0 } else { 0.5 };
    Colormap {
        domain: (-span, span),
        stops: &[[184, 54, 25], [255, 247, 224], [19, 96, 167]],
        categorical: false,
    }
}

pub(crate) fn render(
    selected: &Path,
    reference: &Path,
    kind: &str,
    rect: MercatorRect,
) -> Result<RenderedTile, TileError> {
    let centers = centers(rect);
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
