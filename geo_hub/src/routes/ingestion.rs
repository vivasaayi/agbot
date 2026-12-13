//! Source-ingestion route handlers (Layer 1).
//!
//! Thin HTTP wrappers over the ingest health view (`crate::ingest`) and the
//! normalized drone-session ingest contract (`crate::ingest_contract`). Named
//! `ingestion` (not `ingest`) to avoid colliding with the `crate::ingest` import
//! used throughout the parent module.

use crate::error::{AppError, AppResult};
use crate::state::AppState;
use anyhow::Error;
use axum::extract::State;
use axum::Json;

/// Discover elevation source profiles accepted by
/// `POST /api/ingest/elevation`. The profiles expose provider, sensor,
/// resolution, vertical-datum, and licensing defaults to acquisition clients.
pub async fn list_elevation_sources(
) -> Json<&'static [crate::elevation_ingest::ElevationSourceProfile]> {
    Json(crate::elevation_ingest::supported_elevation_sources())
}

/// Ingest a server-local provider DEM/DSM GeoTIFF, retaining source evidence
/// and publishing it as a globally web-tileable catalog layer.
pub async fn ingest_elevation(
    State(state): State<AppState>,
    Json(request): Json<crate::elevation_ingest::ElevationIngestRequest>,
) -> AppResult<Json<crate::elevation_ingest::ElevationIngestOutcome>> {
    let outcome =
        crate::elevation_ingest::ingest_elevation(&state.pool, &state.config.data_root, &request)
            .await
            .map_err(|error| {
                if error.is_client_error() {
                    AppError::BadRequest(error.to_string())
                } else {
                    AppError::Anyhow(Error::new(error))
                }
            })?;
    Ok(Json(outcome))
}

/// Compile a registered L1 elevation product into the canonical C++ simulator
/// world format and register the resulting package as an L3 catalog product.
pub async fn derive_sim_terrain(
    State(state): State<AppState>,
    Json(request): Json<crate::terrain_derive::TerrainDeriveRequest>,
) -> AppResult<Json<crate::terrain_derive::TerrainDeriveOutcome>> {
    let compiler = std::sync::Arc::new(crate::terrain_derive::ProcessTerrainCompiler::new(
        state.config.terrain_compiler_path(),
    ));
    let outcome = crate::terrain_derive::derive_sim_terrain(
        &state.pool,
        &state.config.data_root,
        &request,
        compiler,
    )
    .await
    .map_err(|error| match error {
        crate::terrain_derive::TerrainDeriveError::ProductNotFound(_) => AppError::NotFound,
        error if error.is_client_error() => AppError::BadRequest(error.to_string()),
        error => AppError::Anyhow(Error::new(error)),
    })?;
    Ok(Json(outcome))
}

/// The scene-ingest health view (retry/backoff state of the ingest pipeline).
pub async fn get_ingest_health(
    State(state): State<AppState>,
) -> AppResult<Json<crate::ingest::SceneIngestHealth>> {
    let mut health = crate::ingest::load_ingest_health(&state.pool).await?;
    // This public probe must not identify a private scene or provider error.
    if state.config.requires_session() {
        health.last_error = None;
    }
    Ok(Json(health))
}

/// Ingest a completed drone capture session (Track A batch 6): validate the
/// manifest's integrity checksums, reject an already-ingested session, and
/// commit the scene + L0 capture products into the catalog with lineage.
pub async fn ingest_drone_session(
    State(state): State<AppState>,
    Json(manifest): Json<shared::drone_ingest::DroneIngestManifest>,
) -> AppResult<Json<crate::ingest_contract::IngestReceipt>> {
    use crate::ingest_contract::IngestError;
    let now = chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true);
    let actor = provenance::ActorIdentity::system("geo_hub:drone-ingest");
    let receipt = crate::ingest_contract::commit_drone_ingest(
        &state.pool,
        &state.config.data_root,
        manifest,
        &actor,
        &now,
    )
    .await
    .map_err(|err| match err {
        IngestError::InvalidManifest(_)
        | IngestError::InvalidCapture
        | IngestError::DuplicateSession(_)
        | IngestError::InvalidSourceKind(_) => AppError::BadRequest(err.to_string()),
        other => AppError::Anyhow(Error::new(other)),
    })?;
    Ok(Json(receipt))
}

/// HLS error mapping: registration failures are server-side (bad directory,
/// unreadable rasters) unless a specific granule grid mismatch, which is
/// the caller's data problem.
impl From<crate::hls::HlsError> for AppError {
    fn from(err: crate::hls::HlsError) -> Self {
        match &err {
            crate::hls::HlsError::GridMismatch { .. } | crate::hls::HlsError::Index(_) => {
                AppError::BadRequest(err.to_string())
            }
            _ => AppError::Anyhow(err.into()),
        }
    }
}

#[derive(Debug, serde::Deserialize)]
pub struct HlsRegisterRequest {
    /// Server-local directory holding downloaded HLS band GeoTIFFs.
    pub dir: String,
}

/// Register a directory of HLS v2.0 band GeoTIFFs as harmonized `ndvi` L2
/// products (batch 19): both HLSL30 and HLSS30 granules land on one grid and
/// feed a single densified NDVI time series.
pub async fn register_hls(
    State(state): State<AppState>,
    Json(request): Json<HlsRegisterRequest>,
) -> AppResult<Json<crate::hls::HlsRegisterOutcome>> {
    let outcome =
        crate::hls::register_hls_dir(&state.pool, std::path::Path::new(&request.dir)).await?;
    Ok(Json(outcome))
}

impl From<crate::landsat_derive::LandsatDeriveError> for AppError {
    fn from(err: crate::landsat_derive::LandsatDeriveError) -> Self {
        match &err {
            crate::landsat_derive::LandsatDeriveError::BandNotFound { .. } => AppError::NotFound,
            _ if err.is_client_error() => AppError::BadRequest(err.to_string()),
            _ => AppError::Anyhow(err.into()),
        }
    }
}

/// Derive NDVI or LST locally from a registered Landsat C2 scene's band
/// products (batch 35): C2L2 calibration, QA_PIXEL cloud masking, L2
/// registration with band + QA lineage.
pub async fn derive_landsat_product_route(
    State(state): State<AppState>,
    Json(request): Json<crate::landsat_derive::LandsatDeriveRequest>,
) -> AppResult<Json<crate::landsat_derive::LandsatDeriveOutcome>> {
    let outcome = crate::landsat_derive::derive_landsat_product(
        &state.pool,
        &state.config.data_root,
        &request,
    )
    .await?;

    if state.config.pipeline.qa_min_confidence > 0.0 {
        let confidence = crate::catalog::get_product(&state.pool, &outcome.product_id)
            .await
            .map_err(anyhow::Error::from)?
            .and_then(|product| product.confidence);
        let policy = crate::catalog::QaPolicy {
            min_confidence: state.config.pipeline.qa_min_confidence,
        };
        if let crate::catalog::QaVerdict::Quarantine { reason } =
            crate::catalog::qa_verdict(confidence, &policy)
        {
            crate::catalog::quarantine_product(&state.pool, &outcome.product_id)
                .await
                .map_err(anyhow::Error::from)?;
            return Err(AppError::UnprocessableEntity(format!(
                "product failed QA: {reason}"
            )));
        }
    }
    if let Some(field_id) = request.field_id.as_deref() {
        crate::field_timeseries::extract_and_append_field_stats(&state.pool, &outcome.product_id)
            .await?;
        crate::pipeline_worker::enqueue_accepted_product_jobs(
            &state.pool,
            &outcome.product_id,
            "landsat",
            &outcome.product,
            field_id,
        )
        .await
        .map_err(|message| AppError::Anyhow(anyhow::anyhow!(message)))?;
    }
    Ok(Json(outcome))
}

impl From<crate::sen2cor_derive::Sen2CorDeriveError> for AppError {
    fn from(err: crate::sen2cor_derive::Sen2CorDeriveError) -> Self {
        match &err {
            crate::sen2cor_derive::Sen2CorDeriveError::BandNotFound { .. } => AppError::NotFound,
            _ if err.is_client_error() => AppError::BadRequest(err.to_string()),
            _ => AppError::Anyhow(err.into()),
        }
    }
}

/// Derive a spectral index locally from a registered Sen2Cor scene's JP2
/// bands (batch 24 NDVI; batch 29 generalized to MNDWI/NDMI with 20 m band
/// replication): decode via `raster_io`'s JP2 reader, calibrate to
/// reflectance, SCL-mask when available, register an L2 with band lineage.
/// Served at both `/api/ingest/sen2cor/index/derive` and the original
/// `/api/ingest/sen2cor/ndvi/derive` path (index defaults to `ndvi`).
pub async fn derive_sen2cor_index_route(
    State(state): State<AppState>,
    Json(request): Json<crate::sen2cor_derive::Sen2CorIndexRequest>,
) -> AppResult<Json<crate::sen2cor_derive::Sen2CorIndexOutcome>> {
    let outcome =
        crate::sen2cor_derive::derive_sen2cor_index(&state.pool, &state.config.data_root, &request)
            .await?;
    Ok(Json(outcome))
}
