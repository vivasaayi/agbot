//! Paginated, field-owned catalog history. Omitting the point lists layers
//! without opening any rasters. GET samples a point, POST summarizes a
//! user-drawn zone, both using native-grid values and the same QA filters.
mod fusion;
use super::portal::PortalIdentity;
use crate::{
    error::{AppError, AppResult},
    field_timeseries::{geometry_contains, source_family},
    pixel_history::sample,
    state::AppState,
    zone_history::{self, Summary, Zone},
};
use axum::{
    extract::{Path, Query, State},
    http::header,
    response::IntoResponse,
    Json,
};

use serde::{Deserialize, Serialize};
use sqlx::Row;
use std::path::PathBuf;

const PAGE: i64 = 32;
static READERS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(4);

#[derive(Deserialize)]
pub struct Filters {
    latitude: Option<f64>,
    longitude: Option<f64>,
    kind: Option<String>,
    source: Option<String>,
    start: Option<chrono::NaiveDate>,
    end: Option<chrono::NaiveDate>,
    #[serde(default)]
    offset: u32,
    cursor: Option<String>,
}

#[derive(Serialize)]
struct Observation {
    product_id: String,
    acquired_at: String,
    source: &'static str,
    source_id: Option<String>,
    scene_id: Option<String>,
    season_id: Option<String>,
    gsd_m_per_px: Option<f64>,
    grid_id: Option<String>,
    confidence: Option<f64>,
    status: &'static str,
    value: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    zone: Option<Summary>,
    #[serde(skip)]
    path: PathBuf,
}

pub async fn list(
    identity: PortalIdentity,
    State(state): State<AppState>,
    Path(field): Path<String>,
    Query(q): Query<Filters>,
) -> AppResult<impl IntoResponse> {
    query(identity, state, field, q, None).await
}

#[derive(Deserialize)]
pub struct ZoneRequest {
    ring: Vec<[f64; 2]>,
}

pub async fn zone(
    identity: PortalIdentity,
    State(state): State<AppState>,
    Path(field): Path<String>,
    Query(q): Query<Filters>,
    Json(body): Json<ZoneRequest>,
) -> AppResult<impl IntoResponse> {
    if q.latitude.is_some() || q.longitude.is_some() {
        return Err(AppError::BadRequest(
            "Choose either a zone or a point".into(),
        ));
    }
    query(identity, state, field, q, Some(body)).await
}

async fn query(
    identity: PortalIdentity,
    state: AppState,
    field: String,
    q: Filters,
    request: Option<ZoneRequest>,
) -> AppResult<impl IntoResponse> {
    let kind = q.kind.as_deref().unwrap_or("ndvi");
    if !supported(kind) {
        return Err(AppError::BadRequest("Unsupported observation kind".into()));
    }
    let raw: Option<String> =
        sqlx::query_scalar("SELECT boundary_json FROM fields WHERE field_id=$1 AND owner=$2")
            .bind(&field)
            .bind(&identity.org_id)
            .fetch_optional(&state.pool)
            .await
            .map_err(anyhow::Error::from)?
            .ok_or(AppError::NotFound)?;
    let boundary: serde_json::Value =
        serde_json::from_str(raw.as_deref().unwrap_or("null")).map_err(anyhow::Error::from)?;
    let zone = request
        .map(|r| Zone::new(r.ring, &boundary))
        .transpose()
        .map_err(|e| AppError::UnprocessableEntity(e.into()))?;
    let area_ha = zone.as_ref().map(|z| z.area_ha);
    let point = match (q.latitude, q.longitude) {
        (Some(lat), Some(lon)) => {
            super::validate_lat_lon(lat, lon)?;
            if !geometry_contains(&boundary, (lon, lat)).unwrap_or(false) {
                return Err(AppError::UnprocessableEntity(
                    "Select a point inside the field".into(),
                ));
            }
            Some((lat, lon))
        }
        (None, None) => None,
        _ => {
            return Err(AppError::BadRequest(
                "Supply both latitude and longitude".into(),
            ))
        }
    };
    if matches!((q.start,q.end),(Some(start),Some(end)) if start>end) {
        return Err(AppError::BadRequest(
            "Start must be on or before end".into(),
        ));
    }

    // Discover the source families across the field's entire layer, before
    // applying filters or pagination. Keep the mapping shared with zonal stats.
    const SCOPE: &str = " FROM catalog_products
        WHERE field_id=? AND level='l2' AND kind=? AND status IN ('registered','published')
        AND julianday(temporal_start) IS NOT NULL
        AND (lower(path) LIKE '%.tif' OR lower(path) LIKE '%.tiff')";
    let ids: Vec<String> = sqlx::query_scalar(&crate::db::parameters(&format!(
        "SELECT DISTINCT coalesce(source_id,''){SCOPE}"
    )))
    .bind(&field)
    .bind(kind)
    .fetch_all(&state.pool)
    .await
    .map_err(anyhow::Error::from)?;
    let sources: std::collections::BTreeSet<_> =
        ids.iter().map(|id| source_family(Some(id))).collect();
    let sensor_ids = q
        .source
        .as_deref()
        .map(|source| {
            serde_json::to_string(
                &ids.iter()
                    .filter(|id| source_family(Some(id)) == source)
                    .collect::<Vec<_>>(),
            )
        })
        .transpose()
        .map_err(anyhow::Error::from)?;
    let cursor = q
        .cursor
        .as_deref()
        .map(|token| {
            serde_json::from_str::<(String, String)>(token)
                .map_err(|_| AppError::BadRequest("Invalid observation cursor".into()))
        })
        .transpose()?;
    if cursor.is_some() && q.offset != 0 {
        return Err(AppError::BadRequest("Use cursor or offset".into()));
    }
    let after = cursor.as_ref().map(|c| c.0.as_str());
    let sql = format!(
        "SELECT product_id, temporal_start, scene_id, season_id, source_id,
        gsd_m_per_px, confidence, path {SCOPE}
        AND julianday(temporal_start) >= coalesce(julianday(?),0)
        AND julianday(temporal_start) < coalesce(julianday(?) + 1, julianday('9999-12-31') + 1)
        AND (? IS NULL OR coalesce(source_id,'') IN (SELECT value FROM json_each(?)))
        AND (? IS NULL OR julianday(temporal_start)<julianday(?)
             OR (julianday(temporal_start)=julianday(?) AND product_id>?))
        ORDER BY julianday(temporal_start) DESC, product_id LIMIT ? OFFSET ?"
    );
    let sql = crate::db::parameters(&sql);
    let rows = sqlx::query(&sql)
        .bind(&field)
        .bind(kind)
        .bind(q.start.map(|d| d.to_string()))
        .bind(q.end.map(|d| d.to_string()))
        .bind(q.source.as_deref())
        .bind(sensor_ids)
        .bind(after)
        .bind(after)
        .bind(after)
        .bind(cursor.as_ref().map(|c| &c.1))
        .bind(PAGE + 1)
        .bind(i64::from(q.offset))
        .fetch_all(&state.pool)
        .await
        .map_err(anyhow::Error::from)?;
    let more = rows.len() > PAGE as usize;
    let mut observations: Vec<_> = rows
        .into_iter()
        .take(PAGE as usize)
        .map(|row| {
            let source_id: Option<String> = row.get("source_id");
            Observation {
                product_id: row.get("product_id"),
                acquired_at: row.get("temporal_start"),
                source: source_family(source_id.as_deref()),
                source_id,
                scene_id: row.get("scene_id"),
                season_id: row.get("season_id"),
                confidence: row.get("confidence"),
                gsd_m_per_px: row.get("gsd_m_per_px"),
                path: PathBuf::from(row.get::<String, _>("path")),
                grid_id: None,
                status: "unsampled",
                value: None,
                zone: None,
            }
        })
        .collect();
    if point.is_some() || zone.is_some() {
        let permit = READERS.acquire().await.map_err(anyhow::Error::from)?;
        let root = state.config.data_root.clone();
        observations = tokio::task::spawn_blocking(move || {
            let _guard = permit;
            let root = root.canonicalize().ok();
            for obs in &mut observations {
                obs.status = "unavailable";
                let Some(path) = obs
                    .path
                    .canonicalize()
                    .ok()
                    .filter(|p| root.as_ref().is_some_and(|r| p.starts_with(r)))
                else {
                    continue;
                };
                let Ok(mut reader) = raster_io::GeoTiffReader::open(&path) else {
                    continue;
                };
                let info = reader.info();
                obs.grid_id = info
                    .epsg
                    .zip(info.geo_transform)
                    .and_then(|(epsg, t)| crate::pixel_history::grid_id(epsg, t));
                if let Some((lat, lon)) = point {
                    (obs.status, obs.value) =
                        sample(&mut reader, lat, lon).unwrap_or(("unavailable", None));
                } else if let Some(zone) = &zone {
                    match zone_history::summarize(&mut reader, zone) {
                        Ok(stats) => {
                            obs.status = stats.status();
                            obs.value = stats.mean;
                            obs.zone = Some(stats);
                        }
                        Err(zone_history::Failure::TooLarge) => obs.status = "zone_too_large",
                        Err(zone_history::Failure::Unavailable) => {}
                    }
                }
            }
            observations
        })
        .await
        .map_err(anyhow::Error::from)?;
    }
    let scale = crate::product_tiler::colormap_for_kind(kind);
    let next_cursor = observations
        .last()
        .filter(|_| more)
        .map(|r| serde_json::json!([r.acquired_at, r.product_id]).to_string());
    let fusion = fusion::estimate(&observations);
    // Never treat one page of a longer series as the entire baseline.
    let screening = if kind == "ndvi" && !more && cursor.is_none() && q.offset == 0 {
        screens(&observations)
    } else {
        Vec::new()
    };
    let change = crate::change_tile::change_scale(kind);
    Ok((
        [(header::CACHE_CONTROL, "private, no-store")],
        Json(serde_json::json!({
            "screening":screening,"next_cursor":next_cursor,"point":point.map(|(lat,lon)|[lon,lat]),"fusion":fusion,"area_ha":area_ha,"field_id":field,"kind":kind,"boundary":boundary,"observations":observations,
            "change":{"domain":change.domain,"colors":change.stops},"sources":sources,"more":more,"domain":scale.domain,"colors":scale.stops
        })),
    ))
}

fn screens(rows: &[Observation]) -> Vec<serde_json::Value> {
    let mut groups = std::collections::BTreeMap::new();
    let today = chrono::Utc::now().date_naive();
    for row in rows {
        let (Some(id), Some(grid), Some(value)) =
            (row.source_id.as_deref(), row.grid_id.as_deref(), row.value)
        else {
            continue;
        };
        if row.status != "valid"
            || row.source == "unknown"
            || row
                .zone
                .as_ref()
                .is_some_and(|z| z.valid_fraction.unwrap_or_default() < 0.8)
        {
            continue;
        }
        let Ok(t) = chrono::DateTime::parse_from_rfc3339(&row.acquired_at) else {
            continue;
        };
        groups
            .entry((id, grid))
            .or_insert_with(Vec::new)
            .push((t.with_timezone(&chrono::Utc).date_naive(), value));
    }
    groups.into_iter().map(|((source_id,grid_id),samples)|serde_json::json!({
        "source_id":source_id,"grid_id":grid_id,"signal":crate::ndvi_screen::assess(samples,today)
    })).collect()
}

fn supported(kind: &str) -> bool {
    matches!(
        kind,
        "ndvi" | "ndmi" | "ndwi" | "mndwi" | "ndre" | "evi" | "lst"
    )
}

// Bound concurrent comparison work
// separately from native window reads and avoid a quadratic pair cache.
static CHANGE_RENDER: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);

pub async fn change(
    identity: PortalIdentity,
    State(state): State<AppState>,
    Path((field, selected, reference, z, x, file)): Path<(String, String, String, u8, u32, String)>,
) -> AppResult<impl IntoResponse> {
    use crate::product_tiler::{encode_tile_png, tile_mercator_rect};
    let y = file
        .strip_suffix(".png")
        .and_then(|n| n.parse().ok())
        .ok_or_else(|| AppError::BadRequest("Invalid tile".into()))?;
    let rect = tile_mercator_rect(z, x, y)?;
    let (kind, a, b): (String, String, String) = sqlx::query_as(
        "SELECT a.kind,a.path,b.path FROM catalog_products a
 JOIN catalog_products b ON a.field_id=b.field_id AND a.kind=b.kind
 JOIN fields f ON f.field_id=a.field_id
 WHERE f.field_id=$1 AND f.owner=$2 AND a.product_id=$3 AND b.product_id=$4
 AND a.level='l2' AND b.level='l2'
 AND a.status IN ('registered','published') AND b.status IN ('registered','published')
 AND julianday(a.temporal_start) IS NOT NULL AND julianday(b.temporal_start) IS NOT NULL
 AND a.path IS NOT NULL AND b.path IS NOT NULL",
    )
    .bind(field)
    .bind(identity.org_id)
    .bind(selected)
    .bind(reference)
    .fetch_optional(&state.pool)
    .await
    .map_err(anyhow::Error::from)?
    .ok_or(AppError::NotFound)?;
    if !supported(&kind) {
        return Err(AppError::NotFound);
    }
    let permit = CHANGE_RENDER.acquire().await.map_err(anyhow::Error::from)?;
    let root = state.config.data_root.clone();
    let png = tokio::task::spawn_blocking(move || -> AppResult<Vec<u8>> {
        let _permit = permit;
        let root = root.canonicalize().map_err(|_| AppError::NotFound)?;
        let resolve = |path: String| {
            let path = PathBuf::from(path)
                .canonicalize()
                .map_err(|_| AppError::NotFound)?;
            if !path.starts_with(&root)
                || !matches!(
                    path.extension()
                        .and_then(|s| s.to_str())
                        .map(str::to_ascii_lowercase)
                        .as_deref(),
                    Some("tif" | "tiff")
                )
            {
                return Err(AppError::NotFound);
            }
            Ok(path)
        };
        let tile = crate::change_tile::render(&resolve(a)?, &resolve(b)?, &kind, rect)
            .map_err(|_| AppError::UnprocessableEntity("Cannot read comparison raster".into()))?;
        Ok(encode_tile_png(&tile)?)
    })
    .await
    .map_err(anyhow::Error::from)??;
    Ok((
        [
            (header::CACHE_CONTROL, "private, no-store"),
            (header::CONTENT_TYPE, "image/png"),
        ],
        png,
    ))
}
