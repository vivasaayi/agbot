//! Read the PostGIS spatial projection with tenant-local RLS. The projection
//! is refreshed separately, so check current ownership again before disclosure.
use super::portal::PortalIdentity;
use crate::{
    catalog::VISIBLE_PRODUCT,
    error::{AppError, AppResult},
    state::AppState,
};
use axum::{
    extract::{Query, State},
    http::{header, StatusCode},
    response::{IntoResponse, Response},
    Extension, Json,
};
use serde::Deserialize;
use sqlx::{postgres::PgPoolOptions, PgPool};
use std::{path::Path, time::Duration};

#[derive(Clone)]
pub(crate) struct Projection(Option<PgPool>);
impl Projection {
    pub fn load(file: Option<&Path>) -> Self {
        let pool = file.and_then(|path| {
            let url = std::fs::read_to_string(path).ok()?;
            PgPoolOptions::new()
                .max_connections(6)
                .acquire_timeout(Duration::from_secs(4))
                .connect_lazy(url.trim())
                .ok()
        });
        if file.is_some() && pool.is_none() {
            tracing::error!("PostGIS connection file unreadable or invalid");
        }
        Self(pool)
    }
}

#[derive(Deserialize)]
pub(crate) struct Search {
    bbox: String,
    after: Option<String>,
    limit: Option<i64>,
    layer: Option<String>,
    field_id: Option<String>,
}

async fn reader<'a>(
    pool: &'a PgPool,
    org: &str,
) -> Result<sqlx::Transaction<'a, sqlx::Postgres>, sqlx::Error> {
    let mut tx = pool.begin().await?;
    // The version and IDs must come from one snapshot during concurrent refreshes.
    sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        .execute(&mut *tx)
        .await?;
    sqlx::query("SET LOCAL ROLE agbot_reader")
        .execute(&mut *tx)
        .await?;
    sqlx::query("SET LOCAL statement_timeout='5s'")
        .execute(&mut *tx)
        .await?;
    sqlx::query("SELECT set_config('agbot.org',$1,true)")
        .bind(org)
        .execute(&mut *tx)
        .await?;
    Ok(tx)
}

// This namespace is published directly in PostGIS. Projection generation
// checks apply only to the snapshot-backed fields and products below.
async fn rasters(
    pool: &PgPool,
    org: &str,
    field: &str,
    bounds: [f64; 4],
    after: Option<&str>,
    limit: i64,
) -> Result<Response, sqlx::Error> {
    let mut tx = reader(pool, org).await?;
    let [w, s, e, n] = bounds;
    let mut items=sqlx::query_scalar::<_,sqlx::types::Json<serde_json::Value>>(
        "SELECT json_build_object('product_id',product_id,'kind','ndvi','acquired_at',acquired_at,
            'raster_mean',mean,'valid_fraction',valid_fraction,'footprint',ST_AsGeoJSON(footprint)::json)
         FROM raster.assets WHERE org_id=$1 AND field_id=$2 AND state='ready'
           AND ST_Intersects(footprint,ST_MakeEnvelope($3,$4,$5,$6,4326))
           AND ($7::text IS NULL OR product_id>$7) ORDER BY product_id LIMIT $8")
        .bind(org).bind(field).bind(w).bind(s).bind(e).bind(n).bind(after).bind(limit+1)
        .fetch_all(&mut *tx).await?;
    tx.commit().await?;
    let more = items.len() > limit as usize;
    items.truncate(limit as usize);
    let ids: Vec<_> = items.iter().map(|item| &item.0["product_id"]).collect();
    let next = ids.last().filter(|_| more);
    Ok((
        [(header::CACHE_CONTROL, "private, no-store")],
        Json(serde_json::json!({"ids":ids,"items":items,"next_after":next})),
    )
        .into_response())
}

async fn intersect(
    pool: &PgPool,
    org: &str,
    products: bool,
    bounds: [f64; 4],
    after: Option<&str>,
    limit: i64,
) -> Result<(Option<String>, Vec<String>), sqlx::Error> {
    let mut tx = reader(pool, org).await?;
    let (table, id, geom) = if products {
        ("products", "product_id", "footprint")
    } else {
        ("fields", "field_id", "boundary")
    };
    let schema = if cfg!(feature = "hosted") {
        "hosted"
    } else {
        "agbot"
    };
    let revision_sql =
        format!("SELECT revision FROM {schema}.spatial_revisions WHERE org_id=$1 AND layer=$2");
    let revision = sqlx::query_scalar::<_, String>(&revision_sql)
        .bind(org)
        .bind(table)
        .fetch_optional(&mut *tx)
        .await?;
    let sql=format!("SELECT {id} FROM {schema}.{table} WHERE org_id=$1 AND ST_Intersects({geom},ST_MakeEnvelope($2,$3,$4,$5,4326)) AND ($6::text IS NULL OR {id}>$6) ORDER BY {id} LIMIT $7");
    let ids = sqlx::query_scalar(&sql)
        .bind(org)
        .bind(bounds[0])
        .bind(bounds[1])
        .bind(bounds[2])
        .bind(bounds[3])
        .bind(after)
        .bind(limit)
        .fetch_all(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok((revision, ids))
}

pub(crate) async fn search(
    identity: PortalIdentity,
    State(state): State<AppState>,
    Extension(Projection(pool)): Extension<Projection>,
    Query(q): Query<Search>,
) -> AppResult<Response> {
    let invalid = || AppError::BadRequest("Expected a WGS84 west,south,east,north bbox".into());
    let bounds: [f64; 4] = q
        .bbox
        .split(',')
        .map(|v| v.trim().parse())
        .collect::<Result<Vec<_>, _>>()
        .map_err(|_| invalid())?
        .try_into()
        .map_err(|_| invalid())?;
    let [w, s, e, n] = bounds;
    if !(-180. <= w && w < e && e <= 180. && -90. <= s && s < n && n <= 90.) {
        return Err(invalid());
    }
    let products = match q.layer.as_deref().unwrap_or("fields") {
        "fields" | "rasters" => false,
        "products" => true,
        _ => {
            return Err(AppError::BadRequest(
                "layer must be fields, products or rasters".into(),
            ))
        }
    };
    let limit = q.limit.unwrap_or(100);
    if !(1..=500).contains(&limit) {
        return Err(AppError::BadRequest("limit must be 1 to 500".into()));
    }
    let unavailable = || {
        (
            StatusCode::SERVICE_UNAVAILABLE,
            "Spatial projection unavailable",
        )
            .into_response()
    };
    let Some(pool) = pool else {
        return Ok(unavailable());
    };
    let org = &identity.org_id;
    if q.layer.as_deref() == Some("rasters") {
        let field = q
            .field_id
            .as_deref()
            .filter(|v| !v.is_empty())
            .ok_or_else(|| AppError::BadRequest("field_id required for rasters".into()))?;
        sqlx::query("SELECT 1 FROM fields WHERE field_id=$1 AND owner=$2")
            .bind(field)
            .bind(org)
            .fetch_optional(&state.pool)
            .await
            .map_err(anyhow::Error::from)?
            .ok_or(AppError::NotFound)?;
        return Ok(
            rasters(&pool, org, field, bounds, q.after.as_deref(), limit)
                .await
                .unwrap_or_else(|_| unavailable()),
        );
    }
    let Ok((revision, mut ids)) =
        intersect(&pool, org, products, bounds, q.after.as_deref(), limit + 1).await
    else {
        return Ok(unavailable());
    };
    // Check even an empty page: an older index can miss an entire field.
    let stale = || {
        (
            StatusCode::CONFLICT,
            [(header::CACHE_CONTROL, "private, no-store")],
            "Spatial projection needs a refresh",
        )
            .into_response()
    };
    let mut local = state.pool.begin().await.map_err(anyhow::Error::from)?;
    let current = sqlx::query_scalar::<_, String>(
        "SELECT revision FROM spatial_revisions WHERE org_id=$1 AND layer=$2",
    )
    .bind(org)
    .bind(if products { "products" } else { "fields" })
    .fetch_optional(&mut *local)
    .await
    .map_err(anyhow::Error::from)?;
    if revision != current || (revision.is_none() && !ids.is_empty()) {
        return Ok(stale());
    }
    let more = ids.len() > limit as usize;
    ids.truncate(limit as usize);
    let sql = if products {
        format!("SELECT p.product_id FROM json_each(?) j JOIN catalog_products p ON p.product_id=j.value WHERE {VISIBLE_PRODUCT} AND p.status IN ('registered','published') ORDER BY j.key")
    } else {
        "SELECT f.field_id FROM json_each(?) j JOIN fields f ON f.field_id=j.value WHERE f.owner=? ORDER BY j.key".into()
    };
    let sql = crate::db::parameters(&sql);
    let mut query = sqlx::query_scalar::<_, String>(&sql)
        .bind(serde_json::to_string(&ids).map_err(anyhow::Error::from)?)
        .bind(org);
    if products {
        query = query.bind(org).bind(org);
    }
    let visible = query
        .fetch_all(&mut *local)
        .await
        .map_err(anyhow::Error::from)?;
    local.commit().await.map_err(anyhow::Error::from)?;
    // Never return a hidden ID as the pagination token. Ask for a refresh.
    if visible.len() != ids.len() {
        return Ok(stale());
    }
    let after = visible.last().filter(|_| more);
    Ok((
        [(header::CACHE_CONTROL, "private, no-store")],
        Json(serde_json::json!({"ids":visible,"next_after":after})),
    )
        .into_response())
}
